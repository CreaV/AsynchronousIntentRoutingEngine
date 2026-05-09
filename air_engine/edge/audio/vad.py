from __future__ import annotations

from enum import Enum


class VadState(str, Enum):
    SILENCE = "silence"
    SPEAKING = "speaking"
    MAYBE_END = "maybe_end"


class VadStateMachine:
    def __init__(self) -> None:
        self.state = VadState.SILENCE

    def update(self, is_speech: bool) -> VadState:
        if is_speech:
            self.state = VadState.SPEAKING
        elif self.state == VadState.SPEAKING:
            self.state = VadState.MAYBE_END
        else:
            self.state = VadState.SILENCE
        return self.state
