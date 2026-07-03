from __future__ import annotations

from air_engine.common.text_stream import SentenceStreamSplitter


def split_speech_chunks(text: str, max_chars: int = 40) -> list[str]:
    """Split text into speakable chunks for streaming TTS.

    Breaks on sentence-ending punctuation, and also caps very long run-on
    segments at ``max_chars`` so the first chunk is emitted quickly.
    """
    splitter = SentenceStreamSplitter(max_chars=max_chars)
    chunks = splitter.push(text.strip())
    tail = splitter.flush()
    if tail:
        chunks.append(tail)
    return chunks
