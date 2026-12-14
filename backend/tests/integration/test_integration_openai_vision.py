"""Integration tests for OpenAIVisionTagger — real server calls.

These tests require a running OpenAI-compatible server (e.g. OMLX) and use
the actual vision model to produce real visual tags. Skip if the server is
unavailable or credentials are missing.

Run with:
    pytest tests/integration/test_integration_openai_vision.py -v --run-integration

Pattern matches test_integration_openai_summarizer.py.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from cutfinder.adapters.openai_vision import OpenAIVisionTagger
from cutfinder.config import resolve_env


def _real_frame(index: int = 0) -> Path:
    """Return a real extracted frame from ``testVideo/``.

    A 1x1 synthetic pixel is not describable by a vision model — the tagger
    correctly rejects empty output — so integration tests use real frames.
    Skips if the sample is missing.
    """
    root = Path(__file__).resolve().parents[3]
    frame = root / "testVideo" / f"_frame_{index:04d}.png"
    if not frame.is_file():
        pytest.skip(f"Sample frame missing: {frame}")
    return frame


def _has_openai_config() -> bool:
    """Check if server credentials are configured (global store or OS env)."""
    try:
        settings = resolve_env()
        return bool(settings.OPENAI_BASE_URL and settings.OPENAI_API_KEY)
    except Exception:
        return False


@pytest.fixture(scope="module")
def vision_tagger(tmp_path_factory):
    """Create a real OpenAIVisionTagger for integration tests."""
    if not _has_openai_config():
        pytest.skip("OpenAI-compatible server credentials not configured (skip integration test)")

    # Use a temp library dir for config
    tmp_path_factory.mktemp("openai_vision_test")
    # We'll load config from env vars directly since we don't need a real library

    from cutfinder.config import AppConfig, Prefs
    config = AppConfig(
        env=resolve_env(),
        prefs=Prefs(vision_model="Qwen4-35B-A3B"),
    )

    return OpenAIVisionTagger(config)


@pytest.mark.integration
class TestOpenAIVisionTaggerIntegration:
    """Real integration tests — require a running inference server."""

    def test_single_frame_tagging(self, vision_tagger):
        """Send one frame to the server and verify structured JSON response."""
        frame = _real_frame(0)

        result = vision_tagger.describe([frame])
        assert isinstance(result.description, str)
        assert len(result.description) > 0
        assert isinstance(result.tags, list)
        assert len(result.tags) > 0
        for tag in result.tags:
            assert isinstance(tag, str)

    def test_multi_frame_tagging(self, vision_tagger):
        """Send multiple frames in one request — the server should handle multi-frame input."""
        frame1 = _real_frame(0)
        frame2 = _real_frame(1)
        result = vision_tagger.describe([frame1, frame2])
        assert isinstance(result.description, str)
        assert len(result.description) > 0
        assert isinstance(result.tags, list)

    def test_base64_encoding_correct(self):
        """Verify base64 encoding of PNG produces valid data URI format."""
        png_bytes = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03"
            b"\x01\x01\x00\x18\xdd\xe5\xd7"
            b"\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        b64 = base64.b64encode(png_bytes).decode("ascii")
        uri = f"data:image/png;base64,{b64}"

        assert uri.startswith("data:image/png;base64,")
        # Verify round-trip: decode back to original bytes
        assert base64.b64decode(uri.split(",", 1)[1]) == png_bytes
