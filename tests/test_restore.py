import subprocess
from unittest.mock import patch

from pachul_snap.backend import SnapshotBackend
from pachul_snap.models import DistroInfo, SystemStatus


def _status():
    return SystemStatus(True, "btrfs-native", "btrfs", "/@", "", 1, None, [], False, None, DistroInfo())


def test_btrfs_restore_renames_root_and_rolls_back_on_error(tmp_path):
    top = tmp_path / "top"
    (top / "@").mkdir(parents=True)
    (top / "@" / "marker").touch()
    snap = tmp_path / "snap"
    snap.mkdir()
    backend = SnapshotBackend(snapshot_dir=tmp_path, toplevel_mount_point=top)
    with patch.object(backend, "get_status", return_value=_status()), \
            patch.object(backend, "_resolve_snapshot_by_id_or_name", return_value=(snap, snap)), \
            patch.object(backend, "_btrfs_restore_blocker", return_value=""), \
            patch("pachul_snap.backend.is_root_user", return_value=True), \
            patch("pachul_snap.backend.subprocess.run", side_effect=subprocess.CalledProcessError(1, "btrfs")):
        result = backend.restore_snapshot("x", dry_run=False)
    assert not result.ok
    assert (top / "@" / "marker").exists()
