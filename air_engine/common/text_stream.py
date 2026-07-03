from __future__ import annotations

# Sentence-ending punctuation we break on so a chunk can be spoken before the
# whole reply is generated (lower time-to-first-audio).
SENTENCE_END = "。！？!?；;…\n"


class SentenceStreamSplitter:
    """Incrementally split streamed text deltas into speakable sentences.

    Feed model output deltas with ``push``; it returns the sentences completed
    so far. Call ``flush`` at end-of-stream for the unterminated tail. Long
    run-on segments are capped at ``max_chars`` so the first chunk is emitted
    quickly even without punctuation.
    """

    def __init__(self, max_chars: int = 40) -> None:
        self.max_chars = max_chars
        self._buffer = ""

    def push(self, delta: str) -> list[str]:
        sentences: list[str] = []
        for char in delta:
            self._buffer += char
            if char in SENTENCE_END or len(self._buffer) >= self.max_chars:
                sentence = self._buffer.strip()
                if sentence:
                    sentences.append(sentence)
                self._buffer = ""
        return sentences

    def flush(self) -> str | None:
        tail = self._buffer.strip()
        self._buffer = ""
        return tail or None
