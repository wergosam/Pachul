import json
import subprocess
from unittest.mock import patch

from pachul_snap import snapper
from pachul_snap.backend import SnapshotBackend

LIST = {"root": [
    {"number": 0, "date": "", "description": "current"},
    {"number": 1, "date": "2026-12-01 08:00:00", "description": "timeline"},
    {"number": 2, "date": "2026-12-15 08:00:00", "description": "pachul-snap: a"},
    {"number": 3, "date": "2026-12-16 08:00:00", "description": "pachul-snap: b"},
]}


def _fake(calls):
    def run(cmd, **_k):
        calls.append(cmd)
        out = json.dumps(LIST) if "list" in cmd else "4\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")
    return run


def test_list_and_prune_only_own():
    calls = []
    with patch.object(snapper.subprocess, "run", side_effect=_fake(calls)), \
            patch("pachul_snap.backend.snapper_root_config", return_value="root"), \
            patch("pachul_snap.backend.is_root_user", return_value=True):
        entries = snapper.list_snapshots("root", "pachul-snap:")
        result = SnapshotBackend()._prune_snapper(keep=1)
    assert [e["id"] for e in entries] == ["snapper:3", "snapper:2", "snapper:1"]
    assert result.deleted == ["snapper:2"]


def test_create_and_invalid_number():
    calls = []
    with patch.object(snapper.subprocess, "run", side_effect=_fake(calls)):
        assert snapper.create("root", "x") == "snapper:4"
    with patch("pachul_snap.backend.snapper_root_config", return_value="root"):
        assert not SnapshotBackend().restore_snapshot("snapper:0", dry_run=True).ok


def test_points_merge_registry_and_cache(capsys):
    from pachul_snap import cli, state
    state.add_point({"name": "snapper:9", "created_at": "2026-12-16T08:00:00", "reason": "r", "packages": []})
    state.write_json("all.json", {"time": 1, "entries": [
        {"id": "snapper:9", "backend": "snapper", "date": "2026-12-16 08:00:00", "reason": "dup", "own": True},
        {"id": "2026-12-01_08-00-00", "backend": "timeshift", "date": "2026-12-01 08:00:00", "reason": "D", "own": False},
    ]})
    assert cli.main(["--json", "points"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [p["name"] for p in out] == ["snapper:9", "2026-12-01_08-00-00"]
    assert out[1]["cached"] and "cached" not in out[0]
    state.forget_point("2026-12-01_08-00-00")
    assert state.cached_points()[0]["id"] == "snapper:9"
