"""Gemeinsamer Zustand: Register der Wiederherstellungspunkte, Sperre, Log."""

from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path

STATE_DIR = Path("/var/lib/pachul-snap")     # für alle lesbar, nur root schreibt
RUN_DIR = Path("/run/pachul-snap")
LOG_FILE = Path("/var/log/pachul-snap.log")


class Busy(RuntimeError):
    pass


@contextmanager
def lock():
    """Verhindert parallele Läufe. Ohne Root gibt es nichts zu sperren."""
    if os.geteuid() != 0:
        yield
        return
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    with open(RUN_DIR / "lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy("Ein anderer pachul-snap-Vorgang läuft bereits.") from exc
        yield


def log(message: str) -> None:
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    except OSError:
        pass


def read_json(name: str, default):
    try:
        return json.loads((STATE_DIR / name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(name: str, data) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(STATE_DIR, 0o755)
        tmp = STATE_DIR / f".{name}.tmp"
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o644)
        tmp.replace(STATE_DIR / name)
    except OSError as exc:
        log(f"Zustand '{name}' nicht geschrieben: {exc}")


def list_points() -> list[dict]:
    """Eigene Wiederherstellungspunkte, neueste zuerst. Ohne Root lesbar."""
    return read_json("points.json", [])


def add_point(point: dict) -> None:
    write_json("points.json", [point, *[p for p in list_points() if p.get("name") != point["name"]]])


def cached_points() -> list[dict]:
    """Stand der letzten vollständigen Abfrage ('all'), ohne Root lesbar."""
    return read_json("all.json", {}).get("entries", [])


def forget_point(identifier: str) -> None:
    cache = read_json("all.json", None)
    if cache:
        cache["entries"] = [e for e in cache.get("entries", []) if e.get("id") != identifier]
        write_json("all.json", cache)
    write_json(
        "points.json",
        [p for p in list_points() if identifier not in (p.get("name"), p.get("id"))],
    )
