"""Einstellungen von pachul-snap, Timeshift und Snapper lesen und schreiben.

Geschrieben wird als root mit Werten aus der Oberfläche, darum wird jeder
Wert gegen eine feste Liste geprüft."""

import json
import os
from pathlib import Path
import shutil
import subprocess

from . import config
from .detector import snapper_root_config

TIMESHIFT_JSON = Path("/etc/timeshift/timeshift.json")
CRON_DIR = Path("/etc/cron.d")
PERIODS = ("monthly", "weekly", "daily", "hourly", "boot")
SNAPPER_PERIODS = ("HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY")
RULE_RANGES = {"threshold": (0, 1000), "dedupe_minutes": (0, 1440), "reuse_minutes": (0, 10080),
               "keep": (0, 100), "min_free_gb": (0, 1000)}
RULE_CHOICES = {"mode": ("always", "critical", "never"), "on_error": ("abort", "continue")}

CRON_HEAD = ('SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n'
             'MAILTO=""\n\n')
CRON_JOBS = {
    "timeshift-hourly": "0 * * * * root timeshift --check --scripted\n",
    "timeshift-boot": "@reboot root sleep 10m && timeshift --create --scripted --tags B\n",
}


def _count(value) -> int:
    number = int(value)
    if not 0 <= number <= 999:
        raise ValueError(f"Anzahl ausserhalb 0–999: {value}")
    return number


def _snapper(config_name: str, *args: str) -> str:
    res = subprocess.run(["snapper", "-c", config_name, *args], capture_output=True,
                         text=True, check=False, timeout=60)
    if res.returncode != 0:
        raise ValueError(res.stderr.strip() or "snapper fehlgeschlagen")
    return res.stdout


def _partitions() -> list[dict]:
    try:
        out = subprocess.run(["lsblk", "-J", "-o", "NAME,UUID,FSTYPE,SIZE,LABEL"],
                             capture_output=True, text=True, check=False, timeout=30).stdout
        todo = json.loads(out)["blockdevices"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return []
    found = []
    while todo:
        dev = todo.pop(0)
        todo += dev.get("children", [])
        if dev.get("uuid") and dev.get("fstype") in ("ext4", "btrfs", "xfs"):
            label = f" {dev['label']}" if dev.get("label") else ""
            found.append({"uuid": dev["uuid"],
                          "name": f"/dev/{dev['name']}{label} ({dev['fstype']}, {dev.get('size', '?')})"})
    return found


def get() -> dict:
    cfg = config.load_config()
    result: dict = {"rules": {k: getattr(cfg, k) for k in (*RULE_RANGES, *RULE_CHOICES)}}

    if shutil.which("timeshift"):
        try:
            data = json.loads(TIMESHIFT_JSON.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        result["timeshift"] = {
            "device": data.get("backup_device_uuid", ""),
            "devices": _partitions(),
            "schedule": {p: str(data.get(f"schedule_{p}", "false")) == "true" for p in PERIODS},
            "count": {p: int(data.get(f"count_{p}") or 0) for p in PERIODS},
        }

    name = snapper_root_config()
    if name:
        values = {}
        try:
            data = json.loads(_snapper(name, "--jsonout", "get-config") if os.geteuid() == 0 else "{}")
            values = {k: str(v) for k, v in data.items()}
        except (ValueError, AttributeError, OSError, subprocess.SubprocessError):
            pass
        if values:
            result["snapper"] = {
                "timeline": values.get("TIMELINE_CREATE") == "yes",
                "limit": {p: int(values.get(f"TIMELINE_LIMIT_{p}", "0").split("-")[-1] or 0)
                          for p in SNAPPER_PERIODS},
            }
    return result


def _save_rules(rules: dict) -> None:
    cfg = config.load_config()
    for key, value in rules.items():
        if key in RULE_CHOICES and value in RULE_CHOICES[key]:
            setattr(cfg, key, value)
        elif key in RULE_RANGES and RULE_RANGES[key][0] <= int(value) <= RULE_RANGES[key][1]:
            setattr(cfg, key, int(value))
        else:
            raise ValueError(f"Ungültige Einstellung: {key}={value!r}")
    lines = ["# /etc/pachul-snap.conf"]
    for key in ("mode", "critical", "threshold", "dedupe_minutes", "reuse_minutes",
                "keep", "min_free_gb", "on_error"):
        lines.append(f"{key} = {json.dumps(getattr(cfg, key))}")
    config.CONFIG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _save_timeshift(values: dict) -> None:
    try:
        data = json.loads(TIMESHIFT_JSON.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {"btrfs_mode": "false"}
    # eine unlesbare Datei wird nicht überschrieben (JSONDecodeError geht nach oben)
    device = values.get("device")
    if device:
        if device not in {d["uuid"] for d in _partitions()}:
            raise ValueError("Unbekanntes Ziellaufwerk.")
        data["backup_device_uuid"] = device
        data["do_first_run"] = "false"
    for period in PERIODS:
        if period in values.get("schedule", {}):
            data[f"schedule_{period}"] = "true" if values["schedule"][period] else "false"
        if period in values.get("count", {}):
            data[f"count_{period}"] = str(_count(values["count"][period]))
    TIMESHIFT_JSON.parent.mkdir(parents=True, exist_ok=True)
    TIMESHIFT_JSON.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    active = {p for p in PERIODS if data.get(f"schedule_{p}") == "true"}
    wanted = {"timeshift-hourly": bool(active - {"boot"}), "timeshift-boot": "boot" in active}
    for name, needed in wanted.items():
        path = CRON_DIR / name
        if needed:
            path.write_text(CRON_HEAD + CRON_JOBS[name], encoding="utf-8")
        else:
            path.unlink(missing_ok=True)


def _save_snapper(values: dict) -> None:
    name = snapper_root_config()
    if not name:
        raise ValueError("Snapper ist nicht eingerichtet.")
    pairs = []
    if "timeline" in values:
        pairs.append(f"TIMELINE_CREATE={'yes' if values['timeline'] else 'no'}")
    for period, number in values.get("limit", {}).items():
        if period not in SNAPPER_PERIODS:
            raise ValueError(f"Unbekannter Zeitraum: {period}")
        pairs.append(f"TIMELINE_LIMIT_{period}={_count(number)}")
    if pairs:
        _snapper(name, "set-config", *pairs)


def _enable(units: list[str]) -> str:
    res = subprocess.run(["systemctl", "enable", "--now", *units], capture_output=True,
                         text=True, check=False, timeout=60)
    return "" if res.returncode == 0 else f" Hinweis: {' '.join(units)} liess sich nicht aktivieren."


def save(values: dict) -> str:
    note = ""
    if "rules" in values:
        _save_rules(values["rules"])
    if "timeshift" in values:
        _save_timeshift(values["timeshift"])
        if any(values["timeshift"].get("schedule", {}).values()):
            note += _enable(["cronie.service"])  # Zeitpläne von Timeshift laufen über cron
    if "snapper" in values:
        _save_snapper(values["snapper"])
        if values["snapper"].get("timeline"):
            note += _enable(["snapper-timeline.timer", "snapper-cleanup.timer"])
    return "Einstellungen gespeichert." + note
