from __future__ import annotations

import asyncio
import math
import shutil
import struct
import time
from collections.abc import AsyncIterator


class AlsaPcmInput:
    def __init__(
        self,
        device: str = "default",
        sample_rate: int = 16000,
        frame_duration_ms: int = 20,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.frame_duration_ms = frame_duration_ms
        self.frame_bytes = sample_rate * frame_duration_ms // 1000 * 2
        self._process: asyncio.subprocess.Process | None = None

    async def frames(self) -> AsyncIterator[bytes]:
        if shutil.which("arecord") is None:
            raise RuntimeError("`arecord` is required for AlsaPcmInput.")

        self._process = await asyncio.create_subprocess_exec(
            "arecord",
            "-q",
            "-D",
            self.device,
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            str(self.sample_rate),
            "-t",
            "raw",
            stdout=asyncio.subprocess.PIPE,
        )
        assert self._process.stdout is not None

        try:
            while True:
                frame = await self._process.stdout.readexactly(self.frame_bytes)
                yield frame
        except asyncio.IncompleteReadError:
            return
        finally:
            await self.close()

    async def close(self) -> None:
        if self._process and self._process.returncode is None:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                self._process.kill()
                await self._process.wait()
        self._process = None


class AlsaPcmOutput:
    def __init__(
        self,
        device: str = "default",
        sample_rate: int = 16000,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate

    async def play_pcm(self, pcm_audio: bytes) -> None:
        if shutil.which("aplay") is None:
            raise RuntimeError("`aplay` is required for AlsaPcmOutput.")

        process = await asyncio.create_subprocess_exec(
            "aplay",
            "-q",
            "-D",
            self.device,
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            str(self.sample_rate),
            "-t",
            "raw",
            stdin=asyncio.subprocess.PIPE,
        )
        assert process.stdin is not None
        process.stdin.write(pcm_audio)
        await process.stdin.drain()
        process.stdin.close()
        await process.wait()

    async def play_test_tone(
        self,
        frequency_hz: float = 880.0,
        duration_seconds: float = 0.5,
        volume: float = 0.2,
    ) -> None:
        await self.play_pcm(
            generate_sine_wave(
                sample_rate=self.sample_rate,
                frequency_hz=frequency_hz,
                duration_seconds=duration_seconds,
                volume=volume,
            )
        )


class StreamingAlsaPcmOutput:
    def __init__(
        self,
        device: str = "default",
        sample_rate: int = 24000,
        close_timeout_seconds: float = 15.0,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.close_timeout_seconds = close_timeout_seconds
        self._process: asyncio.subprocess.Process | None = None
        self._bytes_written = 0
        self._started_at: float | None = None

    async def start(self) -> None:
        if self._process and self._process.returncode is None:
            return

        if shutil.which("aplay") is None:
            raise RuntimeError("`aplay` is required for StreamingAlsaPcmOutput.")

        self._process = await asyncio.create_subprocess_exec(
            "aplay",
            "-q",
            "-D",
            self.device,
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            str(self.sample_rate),
            "-t",
            "raw",
            stdin=asyncio.subprocess.PIPE,
        )
        self._started_at = time.monotonic()

    async def write(self, pcm_audio: bytes) -> None:
        await self.start()
        assert self._process is not None
        assert self._process.stdin is not None
        self._process.stdin.write(pcm_audio)
        self._bytes_written += len(pcm_audio)
        await self._process.stdin.drain()

    async def close(self) -> None:
        if not self._process:
            return

        await self.wait_until_drained(timeout_seconds=self._close_timeout_seconds())
        if self._process.stdin and not self._process.stdin.is_closing():
            self._process.stdin.close()
        try:
            await asyncio.wait_for(self._process.wait(), timeout=self._close_timeout_seconds())
        except asyncio.TimeoutError:
            self._process.kill()
            await self._process.wait()
        self._process = None
        self._bytes_written = 0
        self._started_at = None

    async def abort(self) -> None:
        """Stop playback immediately, discarding buffered audio (for barge-in)."""
        if not self._process:
            return
        if self._process.returncode is None:
            self._process.kill()
            await self._process.wait()
        self._process = None
        self._bytes_written = 0
        self._started_at = None

    def _close_timeout_seconds(self) -> float:
        bytes_per_second = max(1, self.sample_rate * 2)
        audio_seconds = self._bytes_written / bytes_per_second
        return max(self.close_timeout_seconds, audio_seconds + 1.0)

    @property
    def buffered_seconds(self) -> float:
        if self._bytes_written <= 0 or self._started_at is None:
            return 0.0
        bytes_per_second = max(1, self.sample_rate * 2)
        written_seconds = self._bytes_written / bytes_per_second
        elapsed_seconds = time.monotonic() - self._started_at
        return max(0.0, written_seconds - elapsed_seconds)

    async def wait_until_drained(
        self,
        poll_seconds: float = 0.05,
        safety_seconds: float = 0.2,
        timeout_seconds: float | None = None,
    ) -> None:
        started_at = time.monotonic()
        while self.buffered_seconds > safety_seconds:
            if timeout_seconds is not None and time.monotonic() - started_at >= timeout_seconds:
                return
            await asyncio.sleep(poll_seconds)


def generate_sine_wave(
    sample_rate: int,
    frequency_hz: float,
    duration_seconds: float,
    volume: float,
) -> bytes:
    amplitude = int(max(0.0, min(volume, 1.0)) * 32767)
    sample_count = int(sample_rate * duration_seconds)
    return b"".join(
        struct.pack(
            "<h",
            int(amplitude * math.sin(2 * math.pi * frequency_hz * index / sample_rate)),
        )
        for index in range(sample_count)
    )


def pcm_rms(pcm_frame: bytes) -> int:
    sample_count = len(pcm_frame) // 2
    if sample_count == 0:
        return 0

    total_square = 0
    for index in range(0, len(pcm_frame) - 1, 2):
        sample = int.from_bytes(pcm_frame[index : index + 2], "little", signed=True)
        total_square += sample * sample

    return int((total_square / sample_count) ** 0.5)
