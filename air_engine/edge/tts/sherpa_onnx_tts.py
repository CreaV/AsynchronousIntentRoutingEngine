from __future__ import annotations

import asyncio
import os

from air_engine.edge.audio.alsa_io import AlsaPcmOutput, StreamingAlsaPcmOutput
from air_engine.edge.tts.chunker import split_speech_chunks


class SherpaOnnxTts:
    def __init__(
        self,
        output: AlsaPcmOutput,
        vits_model: str | None = None,
        vits_tokens: str | None = None,
        vits_lexicon: str | None = None,
        vits_data_dir: str | None = None,
        vits_dict_dir: str | None = None,
        tts_rule_fsts: str | None = None,
        sid: int = 0,
        speed: float = 1.0,
        provider: str = "cpu",
        num_threads: int = 2,
        output_sample_rate: int | None = None,
    ) -> None:
        self.output = output
        self.vits_model = vits_model
        self.vits_tokens = vits_tokens
        self.vits_lexicon = vits_lexicon
        self.vits_data_dir = vits_data_dir
        self.vits_dict_dir = vits_dict_dir
        self.tts_rule_fsts = tts_rule_fsts
        self.sid = sid
        self.speed = speed
        self.provider = provider
        self.num_threads = num_threads
        # Some USB speakers (e.g. Jabra Speak 410) accept a 16k rate in ALSA
        # hw_params but physically clock at 48k, so plughw plays the audio too
        # fast. Resampling TTS output to the device's native rate fixes it.
        self.output_sample_rate = output_sample_rate
        self._tts = None
        self._device = getattr(output, "device", "default")
        self._stream: StreamingAlsaPcmOutput | None = None
        self._stream_sample_rate: int | None = None
        self._interrupt = asyncio.Event()

    @classmethod
    def from_env(
        cls,
        output_device: str = "default",
        output_sample_rate: int | None = None,
    ) -> "SherpaOnnxTts":
        if output_sample_rate is None:
            env_rate = os.getenv("SHERPA_ONNX_TTS_OUTPUT_SAMPLE_RATE")
            output_sample_rate = int(env_rate) if env_rate else None
        return cls(
            output=AlsaPcmOutput(device=output_device),
            vits_model=os.getenv("SHERPA_ONNX_TTS_VITS_MODEL"),
            vits_tokens=os.getenv("SHERPA_ONNX_TTS_VITS_TOKENS"),
            vits_lexicon=os.getenv("SHERPA_ONNX_TTS_VITS_LEXICON"),
            vits_data_dir=os.getenv("SHERPA_ONNX_TTS_VITS_DATA_DIR"),
            vits_dict_dir=os.getenv("SHERPA_ONNX_TTS_VITS_DICT_DIR"),
            tts_rule_fsts=os.getenv("SHERPA_ONNX_TTS_RULE_FSTS"),
            sid=int(os.getenv("SHERPA_ONNX_TTS_SID", "0")),
            speed=float(os.getenv("SHERPA_ONNX_TTS_SPEED", "1.0")),
            provider=os.getenv("SHERPA_ONNX_TTS_PROVIDER", "cpu"),
            num_threads=int(os.getenv("SHERPA_ONNX_TTS_NUM_THREADS", "2")),
            output_sample_rate=output_sample_rate,
        )

    async def speak(self, text: str) -> None:
        text = text.strip()
        if not text:
            return

        self._interrupt.clear()
        chunks = split_speech_chunks(text)
        for chunk in chunks:
            if self._interrupt.is_set():
                break
            pcm_audio, sample_rate = await self.synthesize_pcm(chunk)
            if self._interrupt.is_set():
                break
            stream = self._ensure_stream(sample_rate)
            try:
                await stream.write(pcm_audio)
            except (BrokenPipeError, ConnectionResetError):
                break

        if not self._interrupt.is_set() and self._stream is not None:
            await self._stream.wait_until_drained()

    async def interrupt(self) -> None:
        """Stop the current utterance immediately for barge-in."""
        self._interrupt.set()
        if self._stream is not None:
            await self._stream.abort()

    def _ensure_stream(self, sample_rate: int) -> StreamingAlsaPcmOutput:
        if self._stream is None or self._stream_sample_rate != sample_rate:
            self._stream = StreamingAlsaPcmOutput(device=self._device, sample_rate=sample_rate)
            self._stream_sample_rate = sample_rate
        return self._stream

    async def close(self) -> None:
        if self._stream is not None:
            await self._stream.close()
            self._stream = None

    async def synthesize_pcm(self, text: str) -> tuple[bytes, int]:
        generated = await asyncio.to_thread(self._generate, text)
        samples = getattr(generated, "samples")
        sample_rate = int(getattr(generated, "sample_rate"))
        if self.output_sample_rate and self.output_sample_rate != sample_rate:
            samples = _resample(samples, sample_rate, self.output_sample_rate)
            sample_rate = self.output_sample_rate
        return _float32_samples_to_pcm16(samples), sample_rate

    def _generate(self, text: str):
        return self._get_tts().generate(text, sid=self.sid, speed=self.speed)

    def _get_tts(self):
        if self._tts is not None:
            return self._tts
        if not self.vits_model or not self.vits_tokens:
            raise RuntimeError("SHERPA_ONNX_TTS_VITS_MODEL and SHERPA_ONNX_TTS_VITS_TOKENS are required.")

        import sherpa_onnx

        vits = sherpa_onnx.OfflineTtsVitsModelConfig(
            model=self.vits_model,
            lexicon=self.vits_lexicon or "",
            tokens=self.vits_tokens,
            data_dir=self.vits_data_dir or "",
            dict_dir=self.vits_dict_dir or "",
        )
        model = sherpa_onnx.OfflineTtsModelConfig(
            vits=vits,
            num_threads=self.num_threads,
            provider=self.provider,
        )
        config = sherpa_onnx.OfflineTtsConfig(
            model=model,
            rule_fsts=self.tts_rule_fsts or "",
        )
        if not config.validate():
            raise RuntimeError(f"Invalid Sherpa-ONNX TTS config: {config}")

        self._tts = sherpa_onnx.OfflineTts(config)
        return self._tts


def _resample(samples, src_sample_rate: int, dst_sample_rate: int):
    import numpy as np

    values = np.asarray(samples, dtype=np.float32)
    if src_sample_rate == dst_sample_rate or values.size == 0:
        return values

    # Prefer band-limited resamplers: linear interpolation creates imaging
    # distortion on 16k->48k upsampling that makes the voice sound dull/raspy.
    try:
        import soxr

        return soxr.resample(values, src_sample_rate, dst_sample_rate).astype(np.float32)
    except ImportError:
        pass

    try:
        from math import gcd

        from scipy.signal import resample_poly

        divisor = gcd(src_sample_rate, dst_sample_rate)
        up = dst_sample_rate // divisor
        down = src_sample_rate // divisor
        return resample_poly(values, up, down).astype(np.float32)
    except ImportError:
        pass

    dst_count = int(round(values.size * dst_sample_rate / src_sample_rate))
    if dst_count <= 0:
        return values
    src_x = np.linspace(0.0, 1.0, values.size, endpoint=False)
    dst_x = np.linspace(0.0, 1.0, dst_count, endpoint=False)
    return np.interp(dst_x, src_x, values).astype(np.float32)


def _float32_samples_to_pcm16(samples) -> bytes:
    import numpy as np

    values = np.asarray(samples, dtype=np.float32)
    values = np.clip(values, -1.0, 1.0)
    return (values * 32767.0).astype(np.int16).tobytes()
