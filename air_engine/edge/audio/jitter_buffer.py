from __future__ import annotations

import asyncio


class JitterBuffer:
    def __init__(self, max_chunks: int = 50) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=max_chunks)

    async def push(self, chunk: bytes) -> None:
        await self._queue.put(chunk)

    async def pop(self) -> bytes:
        return await self._queue.get()

    def clear(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break

