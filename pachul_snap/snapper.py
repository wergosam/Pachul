"""Snapper-Backend (Konfiguration für '/')."""

from datetime import datetime
import json
from pathlib import Path
import subprocess

SNAP_PAC_HOOK = Path("/usr/share/libalpm/hooks/05-snap-pac-pre.hook")
PREFIX = "snapper:"


def _run(config: str, *args: str) -> str:
    """Führt snapper aus; wirft OSError/SubprocessError mit dessen Meldung."""
    res = subprocess.run(
        ["snapper", "--iso", "--jsonout", "-c", config, *args],
        capture_output=True, text=True, check=False, timeout=600,
    )
    if res.returncode != 0:
        raise subprocess.SubprocessError(res.stderr.strip() or f"snapper: Code {res.returncode}")
    return res.stdout


def list_snapshots(config: str, own_prefix: str) -> list[dict]:
    """Neueste zuerst. Eintrag 0 ist das laufende System und fehlt."""
    try:
        data = json.loads(_run(config, "list", "--columns", "number,date,description"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    entries = []
    for item in data.get(config, []):
        number = int(item.get("number", 0))
        if number <= 0:
            continue
        description = item.get("description") or ""
        entries.append({
            "id": f"{PREFIX}{number}", "backend": "snapper", "date": item.get("date") or "",
            "reason": description, "own": description.startswith(own_prefix),
        })
    return sorted(entries, key=lambda e: int(e["id"].removeprefix(PREFIX)), reverse=True)


def timestamp(date: str) -> float | None:
    try:
        return datetime.fromisoformat(date).timestamp()  # Ortszeit, wie bei Timeshift
    except ValueError:
        return None


def create(config: str, description: str) -> str:
    out = _run(config, "create", "--description", description, "--print-number")
    return f"{PREFIX}{int(out.strip())}"


def delete(config: str, identifier: str) -> None:
    _run(config, "delete", str(number_of(identifier)))


def rollback(config: str, identifier: str) -> None:
    _run(config, "rollback", str(number_of(identifier)))


def number_of(identifier: str) -> int:
    number = int(identifier.removeprefix(PREFIX))
    if number <= 0:
        raise ValueError(identifier)
    return number
