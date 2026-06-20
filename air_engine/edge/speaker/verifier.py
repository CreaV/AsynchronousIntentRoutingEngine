from __future__ import annotations

import json
import os
from pathlib import Path


class SpeakerVerifier:
    """Speaker verification via sherpa-onnx speaker embeddings.

    Compares an utterance's embedding against an enrolled owner profile using
    cosine similarity. Used to ignore other people / overlapping speech: only
    utterances matching the enrolled speaker are accepted. If no profile is
    configured, verification is disabled (everything is accepted).
    """

    def __init__(
        self,
        model: str | None = None,
        profile_path: str | None = None,
        threshold: float = 0.5,
        num_threads: int = 1,
        provider: str = "cpu",
        sample_rate: int = 16000,
        dynamic: bool = False,
    ) -> None:
        self.model = model
        self.profile_path = profile_path
        self.threshold = threshold
        self.num_threads = num_threads
        self.provider = provider
        self.sample_rate = sample_rate
        # Dynamic "primary speaker lock": no enrollment. The first speaker of a
        # session becomes the primary; later utterances must match. Reset
        # between sessions via reset_dynamic().
        self.dynamic = dynamic
        self._dynamic_profile: list[float] | None = None
        self._extractor = None
        self._profile: list[float] | None = None
        self._profile_loaded = False

    @classmethod
    def from_env(cls, sample_rate: int = 16000) -> "SpeakerVerifier":
        return cls(
            model=os.getenv("SHERPA_ONNX_SPEAKER_MODEL"),
            profile_path=os.getenv("SHERPA_ONNX_SPEAKER_PROFILE"),
            threshold=float(os.getenv("SHERPA_ONNX_SPEAKER_THRESHOLD", "0.5")),
            num_threads=int(os.getenv("SHERPA_ONNX_SPEAKER_NUM_THREADS", "1")),
            provider=os.getenv("SHERPA_ONNX_SPEAKER_PROVIDER", "cpu"),
            sample_rate=sample_rate,
        )

    def verify(self, audio_chunks: list[bytes], sample_rate: int) -> bool:
        profile = self._get_profile()
        if profile is not None:
            # Enrolled (static) profile mode.
            embedding = self.embed(audio_chunks, sample_rate)
            if not embedding:
                return False
            return cosine_similarity(embedding, profile) >= self.threshold

        if not self.dynamic:
            # No profile and not dynamic -> verification disabled, accept all.
            return True

        # Dynamic primary-speaker lock: the first utterance of the session locks
        # the primary speaker; later utterances must match it.
        embedding = self.embed(audio_chunks, sample_rate)
        if not embedding:
            return False
        if self._dynamic_profile is None:
            self._dynamic_profile = embedding
            return True
        return cosine_similarity(embedding, self._dynamic_profile) >= self.threshold

    def reset_dynamic(self) -> None:
        """Forget the locked primary speaker (call between sessions)."""
        self._dynamic_profile = None

    def similarity(self, audio_chunks: list[bytes], sample_rate: int) -> float | None:
        profile = self._get_profile()
        if profile is None:
            return None
        embedding = self.embed(audio_chunks, sample_rate)
        if not embedding:
            return None
        return cosine_similarity(embedding, profile)

    def embed(self, audio_chunks: list[bytes], sample_rate: int) -> list[float]:
        if not audio_chunks:
            return []

        import numpy as np

        extractor = self._get_extractor()
        pcm_audio = b"".join(audio_chunks)
        samples = np.frombuffer(pcm_audio, dtype=np.int16).astype(np.float32) / 32768.0
        stream = extractor.create_stream()
        stream.accept_waveform(sample_rate, samples)
        stream.input_finished()
        if not extractor.is_ready(stream):
            return []
        return list(extractor.compute(stream))

    def _get_extractor(self):
        if self._extractor is not None:
            return self._extractor
        if not self.model:
            raise RuntimeError("SHERPA_ONNX_SPEAKER_MODEL is required for SpeakerVerifier.")

        import sherpa_onnx

        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=self.model,
            num_threads=self.num_threads,
            provider=self.provider,
        )
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        return self._extractor

    def _get_profile(self) -> list[float] | None:
        if self._profile_loaded:
            return self._profile
        self._profile_loaded = True
        if self.profile_path and Path(self.profile_path).exists():
            self._profile = load_profile(self.profile_path)
        return self._profile


def cosine_similarity(a: list[float], b: list[float]) -> float:
    import numpy as np

    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def save_profile(path: str, embedding: list[float]) -> None:
    Path(path).write_text(json.dumps({"dim": len(embedding), "embedding": list(embedding)}))


def load_profile(path: str) -> list[float] | None:
    data = json.loads(Path(path).read_text())
    embedding = data.get("embedding")
    if isinstance(embedding, list) and embedding:
        return [float(x) for x in embedding]
    return None
