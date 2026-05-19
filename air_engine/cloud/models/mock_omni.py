from __future__ import annotations

from air_engine.cloud.models.mock_backend import MockStreamingBackend, generate_mock_audio_chunk


class MockOmniModel(MockStreamingBackend):
    """Backward-compatible alias for the old Omni mock name."""
