from __future__ import annotations

# Sentence-ending punctuation we break on so the first chunk can start playing
# before the whole reply is synthesized (lower time-to-first-audio).
_SENTENCE_END = "。！？!?；;…\n"


def split_speech_chunks(text: str, max_chars: int = 40) -> list[str]:
    """Split text into speakable chunks for streaming TTS.

    Breaks on sentence-ending punctuation, and also caps very long run-on
    segments at ``max_chars`` so the first chunk is emitted quickly.
    """
    text = text.strip()
    if not text:
        return []

    chunks: list[str] = []
    buffer = ""
    for char in text:
        buffer += char
        if char in _SENTENCE_END or len(buffer) >= max_chars:
            chunk = buffer.strip()
            if chunk:
                chunks.append(chunk)
            buffer = ""

    tail = buffer.strip()
    if tail:
        chunks.append(tail)
    return chunks
