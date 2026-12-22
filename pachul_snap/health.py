"""Kurzer Systemcheck vor und nach dem Update."""

from pathlib import Path
import platform
import subprocess
import time

from . import state

PACMAN_LOCK = Path("/var/lib/pacman/db.lck")


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def collect() -> list[str]:
    problems: list[str] = []

    res = _run(["systemctl", "--failed", "--no-legend", "--plain"])
    if res and res.returncode == 0:
        for line in res.stdout.splitlines():
            if line.split():
                problems.append(f"Fehlgeschlagener Dienst: {line.split()[0]}")

    res = _run(["pacman", "-Dk"])
    if res and res.returncode != 0:
        for line in (res.stdout + res.stderr).splitlines():
            if line.startswith(("error:", "Fehler:")):
                problems.append(f"Paketdatenbank: {line.split(':', 1)[1].strip()}")

    res = _run(["pgrep", "-x", "pacman"])
    if PACMAN_LOCK.exists() and res is not None and res.returncode == 1:
        problems.append(f"Verwaiste Sperrdatei {PACMAN_LOCK} (kein pacman läuft)")
    return problems


def save_baseline() -> None:
    state.write_json("baseline.json", {"time": time.time(), "problems": collect()})


def compare() -> dict:
    """Nur Probleme, die vor dem Update noch nicht da waren."""
    baseline = state.read_json("baseline.json", None)
    current = collect()
    before = set(baseline["problems"]) if baseline else set()
    return {
        "has_baseline": baseline is not None,
        "age_seconds": time.time() - baseline.get("time", 0) if baseline else None,
        "new_problems": [p for p in current if p not in before],
        "problems": current,
        "reboot_needed": not Path(f"/usr/lib/modules/{platform.release()}").exists(),
    }
