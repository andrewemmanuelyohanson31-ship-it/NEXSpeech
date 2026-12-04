import os
import sys

import pytest

os.environ["NEX_DRY_RUN"] = "1"  # never press real keys during tests
os.environ["NEX_DB"] = ":memory:"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture(autouse=True)
def fake_sd(monkeypatch):
    """Every test gets a fake sounddevice: session and check starts re-scan PortAudio, and tests must
    never re-initialise the real one. Tests that need a particular device list patch their own."""
    from test_audio import FakeSD

    fake = FakeSD()
    monkeypatch.setattr("nex.audio._sd", lambda: fake)
    return fake
