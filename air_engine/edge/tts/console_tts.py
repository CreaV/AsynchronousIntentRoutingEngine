from __future__ import annotations


class ConsoleTts:
    async def speak(self, text: str) -> None:
        print(f"[TTS] {text}")

