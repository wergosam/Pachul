from datetime import datetime
import json
import os
import re
from pathlib import Path
import shutil
import subprocess

from .models import DistroInfo, ExternalSnapshotInfo


def detect_distro() -> DistroInfo:
    os_release = Path("/etc/os-release")
    data: dict[str, str] = {}
    if os_release.exists():
        try:
            for line in os_release.read_text(encoding="utf-8").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    data[k.strip()] = v.strip().strip('"').strip("'")
        except OSError:
            pass

    distro_id = data.get("ID", "unknown").lower()
    id_like = data.get("ID_LIKE", "").lower()
    pretty_name = data.get("PRETTY_NAME", distro_id or "Linux")
    combined = f"{distro_id} {id_like}"

    if any(tok in combined for tok in ("arch", "manjaro", "endeavouros", "garuda")):
        return DistroInfo(
            distro_id=distro_id,
            pretty_name=pretty_name,
            family="arch",
            package_manager="pacman",
            install_pipx_cmd="sudo pacman -S python-pipx",
        )
    if any(tok in combined for tok in ("debian", "ubuntu", "mint", "pop")):
        return DistroInfo(
            distro_id=distro_id,
            pretty_name=pretty_name,
            family="debian",
            package_manager="apt",
            install_pipx_cmd="sudo apt update && sudo apt install -y pipx",
        )
    if any(tok in combined for tok in ("fedora", "rhel", "centos", "rocky", "alma")):
        return DistroInfo(
            distro_id=distro_id,
            pretty_name=pretty_name,
            family="fedora",
            package_manager="dnf",
            install_pipx_cmd="sudo dnf install -y pipx",
        )
    if any(tok in combined for tok in ("suse", "opensuse")):
        return DistroInfo(
            distro_id=distro_id,
            pretty_name=pretty_name,
            family="suse",
            package_manager="zypper",
            install_pipx_cmd="sudo zypper install -y pipx",
        )

    return DistroInfo(
        distro_id=distro_id,
        pretty_name=pretty_name,
        family="unknown",
        package_manager="unknown",
        install_pipx_cmd="pipx über den Paketmanager deiner Distribution installieren",
    )


def get_root_filesystem() -> str:
    try:
        res = subprocess.run(
            ["findmnt", "-n", "-o", "FSTYPE", "/"],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        return "unknown"


def get_root_subvolume() -> str | None:
    try:
        res = subprocess.run(
            ["findmnt", "-n", "-o", "OPTIONS", "/"],
            capture_output=True,
            text=True,
            check=True,
        )
        for opt in res.stdout.strip().split(","):
            if opt.startswith("subvol="):
                return opt.split("=", 1)[1]
    except (subprocess.SubprocessError, FileNotFoundError):
        pass
    return None


def snapper_root_config() -> str | None:
    """Name der Snapper-Konfiguration für '/', falls eingerichtet (ohne Root prüfbar)."""
    if shutil.which("snapper") is None:
        return None
    if Path("/etc/snapper/configs/root").exists():
        return "root"
    for conf in ("/etc/conf.d/snapper", "/etc/sysconfig/snapper", "/etc/default/snapper"):
        try:
            match = re.search(r'^SNAPPER_CONFIGS="([^"]*)"', Path(conf).read_text(encoding="utf-8"), re.M)
        except OSError:
            continue
        if match and "root" in match.group(1).split():
            return "root"
    return None


def timeshift_configured() -> bool:
    """Hat Timeshift ein Ziellaufwerk? Sonst darf es kein Update blockieren."""
    for path in ("/etc/timeshift/timeshift.json", "/etc/timeshift.json"):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        return bool(data.get("backup_device_uuid")) and str(data.get("do_first_run")).lower() != "true"
    return False


def detect_helpers() -> list[str]:
    candidates = [
        "btrfs",
        "snapper",
        "timeshift",
        "grub-mkconfig",
        "update-grub",
        "pkexec",
        "pacman",
        "apt",
        "dnf",
        "zypper",
    ]
    return [cmd for cmd in candidates if shutil.which(cmd) is not None]


def is_grub_btrfs_ready() -> bool:
    return (
        Path("/etc/grub.d/41_snapshots-btrfs").exists()
        or Path("/etc/grub.d/80_grub-btrfs").exists()
        or Path("/usr/bin/grub-btrfsd").exists()
    )


def is_root_user() -> bool:
    return os.geteuid() == 0


TIMESHIFT_SNAPSHOT_ROOTS = [
    Path("/run/timeshift/backup/timeshift/snapshots"),
    Path("/run/timeshift/backup/snapshots"),
    Path("/timeshift/snapshots"),
]

# Timeshift nennt Tags je nach Quelle ausgeschrieben (info.json) oder als Kürzel (--list)
TIMESHIFT_TAG_LABELS = {
    "o": "Manuell",
    "ondemand": "Manuell",
    "b": "Boot",
    "boot": "Boot",
    "h": "Stündlich",
    "hourly": "Stündlich",
    "d": "Täglich",
    "daily": "Täglich",
    "w": "Wöchentlich",
    "weekly": "Wöchentlich",
    "m": "Monatlich",
    "monthly": "Monatlich",
}


def timeshift_tag_label(tags: str) -> str:
    """Wandelt Timeshift-Tags (z. B. 'ondemand' oder 'D, W') in lesbaren Klartext um."""
    labels: list[str] = []
    for tag in tags.replace(",", " ").split():
        label = TIMESHIFT_TAG_LABELS.get(tag.lower(), tag)
        if label not in labels:
            labels.append(label)
    return ", ".join(labels)


TIMESHIFT_LIST_RE = re.compile(
    r"^\s*\d+\s+>?\s*(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})((?:\s+[OBHDWM](?=\s|$))*)\s*(.*)$"
)


def parse_timeshift_list(text: str) -> list[ExternalSnapshotInfo]:
    """Liest die Tabelle von 'timeshift --list'."""
    result = []
    for line in text.splitlines():
        match = TIMESHIFT_LIST_RE.match(line)
        if match:
            name, tags, comment = match.groups()
            day, clock = name.split("_")
            result.append(ExternalSnapshotInfo(
                provider="timeshift", name=name, date=f"{day} {clock.replace('-', ':')}",
                tags=", ".join(tags.split()), comments=comment.strip(),
            ))
    return result


def list_timeshift_snapshots() -> list[ExternalSnapshotInfo]:
    if shutil.which("timeshift") is None:
        return []

    try:
        res = subprocess.run(
            ["timeshift", "--list", "--scripted"],
            capture_output=True, text=True, check=False, timeout=120,
        )
        if res.returncode == 0:
            parsed = parse_timeshift_list(res.stdout)
            if parsed:
                return parsed
    except (OSError, subprocess.SubprocessError):
        pass

    snapshots: list[ExternalSnapshotInfo] = []
    for root in TIMESHIFT_SNAPSHOT_ROOTS:
        if root.exists() and root.is_dir():
            for entry in sorted(root.iterdir(), reverse=True):
                if entry.is_dir():
                    info_file = entry / "info.json"
                    date_str = entry.name
                    comments_str = ""
                    tags_str = ""
                    if info_file.exists():
                        try:
                            info_data = json.loads(info_file.read_text(encoding="utf-8"))
                            created = info_data.get("created_date")
                            if created:
                                date_str = str(created)
                            else:
                                # Timeshift schreibt "created" als Text, z. B. "1797015600"
                                try:
                                    date_str = datetime.fromtimestamp(float(info_data["created"])).strftime(
                                        "%Y-%m-%d %H:%M:%S"
                                    )
                                except (KeyError, TypeError, ValueError, OSError, OverflowError):
                                    pass
                            comments_str = str(info_data.get("comments", ""))
                            tags_raw = info_data.get("tags", "")
                            if isinstance(tags_raw, list):
                                tags_str = ", ".join(str(t) for t in tags_raw)
                            elif isinstance(tags_raw, str):
                                tags_str = tags_raw
                        except (OSError, json.JSONDecodeError):
                            pass
                    snapshots.append(
                        ExternalSnapshotInfo(
                            provider="timeshift",
                            name=entry.name,
                            date=date_str,
                            tags=tags_str,
                            comments=comments_str,
                        )
                    )
            if snapshots:
                break

    return snapshots
