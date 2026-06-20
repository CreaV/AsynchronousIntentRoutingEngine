from __future__ import annotations

from air_engine.edge.speaker import (
    SpeakerVerifier,
    cosine_similarity,
    load_profile,
    save_profile,
)


def test_cosine_similarity_basic():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0


def test_profile_roundtrip(tmp_path):
    path = tmp_path / "profile.json"
    save_profile(str(path), [0.1, 0.2, 0.3])
    loaded = load_profile(str(path))
    assert loaded == [0.1, 0.2, 0.3]


def test_verify_accepts_matching_speaker(monkeypatch):
    verifier = SpeakerVerifier(model="m", threshold=0.5)
    verifier._profile = [1.0, 0.0, 0.0]
    verifier._profile_loaded = True
    monkeypatch.setattr(verifier, "embed", lambda chunks, sr: [0.9, 0.1, 0.0])
    assert verifier.verify([b"x"], 16000) is True


def test_verify_rejects_other_speaker(monkeypatch):
    verifier = SpeakerVerifier(model="m", threshold=0.5)
    verifier._profile = [1.0, 0.0, 0.0]
    verifier._profile_loaded = True
    monkeypatch.setattr(verifier, "embed", lambda chunks, sr: [0.0, 1.0, 0.0])
    assert verifier.verify([b"x"], 16000) is False


def test_verify_disabled_without_profile():
    verifier = SpeakerVerifier(model="m")
    verifier._profile = None
    verifier._profile_loaded = True
    # No enrolled profile -> accept everything.
    assert verifier.verify([b"x"], 16000) is True
