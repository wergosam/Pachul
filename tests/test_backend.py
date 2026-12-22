from pathlib import Path
import subprocess
from unittest.mock import patch

from pachul_snap.backend import SnapshotBackend
from pachul_snap.cli import build_parser
from pachul_snap.models import DistroInfo, ExternalSnapshotInfo

DISTRO = DistroInfo(
    distro_id="manjaro",
    pretty_name="Manjaro Linux",
    family="arch",
    package_manager="pacman",
    install_pipx_cmd="sudo pacman -S python-pipx",
)
SNAP_NEW = "2026-12-14_10-00-00"
SNAP_OLD = "2026-12-01_08-00-00"


def _ext(name: str) -> ExternalSnapshotInfo:
    return ExternalSnapshotInfo(provider="timeshift", name=name, date=name, tags="O", comments="")


def _ext4_timeshift(snaps: list[ExternalSnapshotInfo], root: bool = True):
    return (
        patch("pachul_snap.backend.detect_distro", return_value=DISTRO),
        patch("pachul_snap.backend.get_root_filesystem", return_value="ext4"),
        patch("pachul_snap.backend.get_root_subvolume", return_value=None),
        patch("pachul_snap.backend.detect_helpers", return_value=["btrfs", "timeshift", "pkexec"]),
        patch("pachul_snap.backend.is_grub_btrfs_ready", return_value=False),
        patch("pachul_snap.backend.list_timeshift_snapshots", return_value=snaps),
        patch("pachul_snap.backend.is_root_user", return_value=root),
        patch("pachul_snap.backend.shutil.which", return_value="/usr/bin/timeshift"),
    )


def _enter(patches):
    from contextlib import ExitStack

    stack = ExitStack()
    for p in patches:
        stack.enter_context(p)
    return stack


def _backend(tmp_path: Path) -> SnapshotBackend:
    return SnapshotBackend(snapshot_dir=tmp_path / "snapshots")


def _ok(*_a, **_k):
    return subprocess.CompletedProcess(args=[], returncode=0, stdout="ok", stderr="")


def test_setup_check_on_ext4_with_timeshift(tmp_path: Path) -> None:
    with _enter(_ext4_timeshift([])):
        plan = _backend(tmp_path).run_setup_check()

    assert plan.ready is True
    assert plan.filesystem == "ext4"
    assert any("Timeshift" in step for step in plan.recommended_steps)


def test_status_uses_timeshift_backend_on_ext4(tmp_path: Path) -> None:
    with _enter(_ext4_timeshift([_ext(SNAP_OLD), _ext(SNAP_NEW)])):
        status = _backend(tmp_path).get_status()

    assert status.supported is True
    assert status.backend_mode == "timeshift"
    assert status.snapshot_count == 2
    assert [s.name for s in status.external_snapshots] == [SNAP_NEW, SNAP_OLD]


def test_create_calls_timeshift(tmp_path: Path) -> None:
    with _enter(_ext4_timeshift([])), patch("pachul_snap.backend.subprocess.run", side_effect=_ok) as run:
        res = _backend(tmp_path).create_snapshot("pre-update")

    assert res.ok
    cmd = run.call_args.args[0]
    assert cmd[:2] == ["timeshift", "--create"]
    assert "pachul-snap: pre-update" in cmd


def test_create_needs_root(tmp_path: Path) -> None:
    with _enter(_ext4_timeshift([], root=False)):
        res = _backend(tmp_path).create_snapshot()

    assert not res.ok
    assert "Root" in res.message


def test_delete_rejects_invalid_and_unknown_names(tmp_path: Path) -> None:
    backend = _backend(tmp_path)
    with _enter(_ext4_timeshift([_ext(SNAP_NEW)])):
        assert not backend.delete_timeshift_snapshot("--all").ok
        assert not backend.delete_timeshift_snapshot("2020-01-01_00-00-00").ok


def test_delete_routes_timeshift_name(tmp_path: Path) -> None:
    with _enter(_ext4_timeshift([_ext(SNAP_NEW)])), patch(
        "pachul_snap.backend.subprocess.run", side_effect=_ok
    ) as run:
        res = _backend(tmp_path).delete_snapshot(SNAP_NEW)

    assert res.ok
    assert run.call_args.args[0][:4] == ["timeshift", "--delete", "--snapshot", SNAP_NEW]


def test_prune_only_touches_own_snapshots(tmp_path: Path) -> None:
    foreign = ExternalSnapshotInfo("timeshift", "2026-11-01_08-00-00", "", "D", "")
    snaps = [_ext(SNAP_OLD), _ext(SNAP_NEW), foreign]
    for snap in snaps[:2]:
        snap.comments = "pachul-snap: test"
    with _enter(_ext4_timeshift(snaps)), patch("pachul_snap.backend.subprocess.run", side_effect=_ok):
        res = _backend(tmp_path).prune_snapshots(keep=1)

    assert res.ok
    assert res.deleted == [SNAP_OLD]
    assert res.kept_count == 1


def test_restore_dry_run_does_not_call_timeshift(tmp_path: Path) -> None:
    with _enter(_ext4_timeshift([_ext(SNAP_NEW)])), patch("pachul_snap.backend.subprocess.run") as run:
        res = _backend(tmp_path).restore_snapshot(SNAP_NEW, dry_run=True)

    assert res.ok and res.steps
    run.assert_not_called()


def test_restore_apply_calls_timeshift(tmp_path: Path) -> None:
    with _enter(_ext4_timeshift([_ext(SNAP_NEW)])), patch(
        "pachul_snap.backend.subprocess.run", side_effect=_ok
    ) as run:
        res = _backend(tmp_path).restore_snapshot(SNAP_NEW, dry_run=False)

    assert res.ok
    cmd = run.call_args.args[0]
    assert cmd[:4] == ["timeshift", "--restore", "--snapshot", SNAP_NEW]
    assert "--skip-grub" in cmd


def test_cli_parser_builds() -> None:
    args = build_parser().parse_args(["--json", "configure-timeshift", "--type", "rsync"])
    assert args.command == "configure-timeshift"
