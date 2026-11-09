"""Shared test settings."""

import pytest


@pytest.fixture(autouse=True)
def _no_speech_to_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Analysis runs in tests, but without Whisper: its model is a 480 MB download.

    Transcription is checked by hand on real footage (see docs/benchmarks.md).
    """
    monkeypatch.setenv("CUTROOM_TRANSCRIBE", "off")
