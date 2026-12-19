import io
from datetime import datetime
from unittest.mock import patch

import pytest

from pachul_snap import cli, preupdate
from pachul_snap.config import Config, load_config
from pachul_snap.detector import parse_timeshift_list
from pachul_snap.models import ExternalSnapshotInfo, OperationResult


def test_rules():
    cfg = Config()
    assert preupdate.decide(cfg, ["mesa", "nano"])[0]
    assert preupdate.decide(cfg, ["linux612"])[0]
    assert not preupdate.decide(cfg, ["nano", "linux-api-headers"])[0]
    assert preupdate.decide(cfg, [f"p{i}" for i in range(30)])[0]
    assert preupdate.decide(cfg, [])[0]
    assert not preupdate.decide(Config(mode="never"), ["linux"])[0]


def test_config_ignores_wrong_types(tmp_path):
    path = tmp_path / "c.conf"
    path.write_text('mode = "always"\nkeep = "viele"\n')
    cfg = load_config(path)
    assert (cfg.mode, cfg.keep) == ("always", 5)


def test_parse_timeshift_list():
    text = (
        "Num     Name                 Tags  Description\n"
        "0    >  2026-12-14_10-00-00  O     pachul-snap: pre-update\n"
        "1    >  2026-12-15_08-00-00  D W\n"
    )
    a, b = parse_timeshift_list(text)
    assert (a.tags, a.comments) == ("O", "pachul-snap: pre-update")
    assert (b.tags, b.comments) == ("D, W", "")


def test_reuse_only_if_packages_unchanged(tmp_path, monkeypatch):
    name = "2026-12-16_08-00-00"
    now = datetime(2026, 12, 16, 11).timestamp()
    db = tmp_path / "local"
    db.mkdir()
    monkeypatch.setattr(preupdate, "PACMAN_LOCAL_DB", db)
    snaps = [ExternalSnapshotInfo("timeshift", name, name, "D", "")]
    with patch.object(preupdate, "list_timeshift_snapshots", return_value=snaps):
        import os
        os.utime(db, (now - 86400, now - 86400))
        assert preupdate.find_reusable(Config(), "timeshift", now) == name
        os.utime(db, (now - 60, now - 60))
        assert preupdate.find_reusable(Config(), "timeshift", now) is None


@pytest.mark.parametrize("policy,code", [("abort", 1), ("continue", 0)])
def test_hook_error_policy(monkeypatch, policy, code):
    monkeypatch.setattr("sys.stdin", io.StringIO("linux\n"))
    monkeypatch.setattr(cli, "_in_chroot", lambda: False)
    monkeypatch.setattr(cli, "load_config", lambda: Config(on_error=policy))
    monkeypatch.setattr(cli, "run_pre_update",
                        lambda *a, **k: OperationResult(ok=False, action="pre-update", message="kaputt"))
    assert cli.main(["hook"]) == code


def test_unconfigured_timeshift_never_blocks(monkeypatch):
    from unittest.mock import MagicMock
    monkeypatch.setattr(preupdate, "snapper_root_config", lambda: None)
    monkeypatch.setattr(preupdate, "timeshift_configured", lambda: False)
    monkeypatch.setattr(preupdate.health, "save_baseline", lambda: None)
    backend = MagicMock()
    backend.get_status.return_value.backend_mode = "timeshift"
    result = preupdate.run_pre_update(["linux"], backend=backend, cfg=Config())
    assert result.ok and "nicht eingerichtet" in result.message
    backend.create_snapshot.assert_not_called()
