import json
from pathlib import Path
import subprocess
from unittest.mock import patch

from pachul_snap import detector
from pachul_snap.detector import list_timeshift_snapshots, timeshift_tag_label


def test_tag_labels() -> None:
    assert timeshift_tag_label("ondemand") == "Manuell"
    assert timeshift_tag_label("D, W") == "Täglich, Wöchentlich"
    assert timeshift_tag_label("") == ""
    assert timeshift_tag_label("custom") == "custom"


def test_fallback_reads_info_json(tmp_path: Path) -> None:
    snap = tmp_path / "2026-12-14_10-00-00"
    snap.mkdir()
    (snap / "info.json").write_text(
        json.dumps({"created": "1797015600", "tags": "daily", "comments": "vor Update", "type": "rsync"}),
        encoding="utf-8",
    )
    (tmp_path / "2026-12-01_08-00-00").mkdir()  # ohne info.json

    failed = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
    with (
        patch("pachul_snap.detector.shutil.which", return_value="/usr/bin/timeshift"),
        patch("pachul_snap.detector.subprocess.run", return_value=failed),
        patch.object(detector, "TIMESHIFT_SNAPSHOT_ROOTS", [tmp_path]),
    ):
        snaps = list_timeshift_snapshots()

    by_name = {s.name: s for s in snaps}
    assert by_name["2026-12-14_10-00-00"].tags == "daily"
    assert by_name["2026-12-14_10-00-00"].comments == "vor Update"
    assert len(by_name["2026-12-14_10-00-00"].date) == 19  # aus "created" (Epoch) formatiert
    assert by_name["2026-12-01_08-00-00"].tags == ""


def test_fallback_accepts_tag_list(tmp_path: Path) -> None:
    snap = tmp_path / "2026-12-14_10-00-00"
    snap.mkdir()
    (snap / "info.json").write_text(json.dumps({"tags": ["ondemand", "boot"]}), encoding="utf-8")

    failed = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
    with (
        patch("pachul_snap.detector.shutil.which", return_value="/usr/bin/timeshift"),
        patch("pachul_snap.detector.subprocess.run", return_value=failed),
        patch.object(detector, "TIMESHIFT_SNAPSHOT_ROOTS", [tmp_path]),
    ):
        snaps = list_timeshift_snapshots()

    assert snaps[0].tags == "ondemand, boot"
    assert snaps[0].date == "2026-12-14_10-00-00"  # kein "created" -> Ordnername
