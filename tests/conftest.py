import pytest

from pachul_snap import state


@pytest.fixture(autouse=True)
def _tmp_state(tmp_path, monkeypatch):
    for attr in ("STATE_DIR", "RUN_DIR"):
        monkeypatch.setattr(state, attr, tmp_path / attr)
    monkeypatch.setattr(state, "LOG_FILE", tmp_path / "log")
