"""Edge-side speaker verification."""

from air_engine.edge.speaker.verifier import (
    SpeakerVerifier,
    cosine_similarity,
    load_profile,
    save_profile,
)

__all__ = [
    "SpeakerVerifier",
    "cosine_similarity",
    "load_profile",
    "save_profile",
]
