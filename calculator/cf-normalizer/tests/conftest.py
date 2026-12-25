"""Keep financial regression tests independent of the live CBR website."""

import pytest


@pytest.fixture(autouse=True)
def offline_cbr(monkeypatch):
    def offline(*args, **kwargs):
        raise OSError("offline test")

    monkeypatch.setattr("normalizer.forwards.urlopen", offline)
