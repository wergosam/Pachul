"""Entscheidet vor einem Update, ob ein Wiederherstellungspunkt nötig ist, und legt ihn an."""

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
import time

from . import health, snapper, state
from .backend import OWN_PREFIX, SnapshotBackend
from .config import Config, load_config
from .detector import list_timeshift_snapshots, snapper_root_config, timeshift_configured
from .models import OperationResult

PACMAN_LOCAL_DB = Path("/var/lib/pacman/local")


def _pacman(args: list[str]) -> str:
    try:
        return subprocess.run(
            ["pacman", *args], capture_output=True, text=True, timeout=60,
            check=False, env={**os.environ, "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def pending_packages() -> list[str]:
    return [line.split()[0] for line in _pacman(["-Qu"]).splitlines() if line.split()]


def package_changes(names: list[str]) -> list[dict]:
    if not names:
        return []
    old = dict(line.split()[:2] for line in _pacman(["-Q", *names]).splitlines() if len(line.split()) >= 2)
    new: dict[str, str] = {}
    current = ""
    for line in _pacman(["-Si", *names]).splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Name":
            current = value.strip()
        elif key.strip() == "Version" and current:
            new.setdefault(current, value.strip())
    # Bei AUR-Paketen (pacman -U) ist die neue Version hier unbekannt
    return [
        {"name": n, "old": old.get(n, ""), "new": new.get(n, "") if new.get(n) != old.get(n) else ""}
        for n in names
    ]


def decide(cfg: Config, packages: list[str]) -> tuple[bool, str]:
    if cfg.mode == "never":
        return False, "Modus 'never'"
    if cfg.mode == "always":
        return True, "Modus 'always'"
    if not packages:
        return True, "Paketliste unbekannt"
    hits = cfg.matches(packages)
    if hits:
        return True, "kritische Pakete: " + ", ".join(hits[:5])
    if cfg.threshold and len(packages) >= cfg.threshold:
        return True, f"{len(packages)} Pakete"
    return False, f"keine kritischen Pakete ({len(packages)} gesamt)"


def _timestamp(name: str) -> float | None:
    try:  # Timeshift-Namen sind Ortszeit
        return datetime.strptime(name, "%Y-%m-%d_%H-%M-%S").timestamp()
    except ValueError:
        return None


def find_reusable(cfg: Config, mode: str, now: float | None = None) -> str | None:
    now = now or time.time()
    candidates: list[tuple[float, str]] = []
    if mode == "snapper":
        for entry in snapper.list_snapshots(snapper_root_config(), OWN_PREFIX):
            stamp = snapper.timestamp(entry["date"])
            if stamp:
                candidates.append((stamp, entry["id"]))
    elif mode == "timeshift":
        for snap in list_timeshift_snapshots():
            stamp = _timestamp(snap.name)
            if stamp:
                candidates.append((stamp, snap.name))
    else:
        for snap in SnapshotBackend().list_snapshots():
            try:
                candidates.append((datetime.fromisoformat(snap.created_at).timestamp(), snap.name))
            except ValueError:
                continue
    if not candidates:
        return None
    stamp, name = max(candidates)
    age = now - stamp
    if age < 0:
        return None
    if age <= cfg.dedupe_minutes * 60:
        return name
    if mode == "timeshift" and age <= cfg.reuse_minutes * 60:
        try:
            if PACMAN_LOCAL_DB.stat().st_mtime < stamp:
                return name
        except OSError:
            return None
    return None


def _enough_space(cfg: Config) -> bool:
    paths = ["/"] + [p for p in ["/timeshift"] if Path(p).is_dir()]
    return all(shutil.disk_usage(p).free >= cfg.min_free_gb * 1024**3 for p in paths)


def _register(name: str, mode: str, reason: str, changes: list[dict], reused: bool) -> None:
    existing = next((p for p in state.list_points() if p.get("name") == name), None)
    if existing and reused:
        known = {c["name"] for c in existing.get("packages", [])}
        existing["packages"] = existing.get("packages", []) + [c for c in changes if c["name"] not in known]
        state.add_point(existing)
        return
    state.add_point({
        "name": name,
        "backend": mode,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "reason": reason,
        "own": not reused,
        "packages": changes,
    })


def run_pre_update(packages: list[str] | None = None, source: str = "manual",
                   backend: SnapshotBackend | None = None, cfg: Config | None = None) -> OperationResult:
    cfg = cfg or load_config()
    backend = backend or SnapshotBackend()
    packages = packages if packages is not None else pending_packages()

    def done(ok: bool, message: str) -> OperationResult:
        state.log(f"pre-update ({source}): {message}")
        return OperationResult(ok=ok, action="pre-update", message=message)

    health.save_baseline()
    if snapper_root_config() and snapper.SNAP_PAC_HOOK.exists():
        return done(True, "snap-pac sichert dieses Update bereits mit Snapper.")
    needed, why = decide(cfg, packages)
    if not needed:
        return done(True, f"Kein Snapshot nötig: {why}.")

    status = backend.get_status()
    if not status.supported:
        # Ohne eingerichtetes Backend darf kein System am Aktualisieren gehindert werden
        return done(True, f"Warnung: kein Snapshot möglich, Update läuft ohne. {status.message}")

    if status.backend_mode == "timeshift" and not timeshift_configured():
        return done(True, "Warnung: Timeshift ist noch nicht eingerichtet, Update läuft ohne Snapshot.")

    changes = package_changes(packages)
    reusable = find_reusable(cfg, status.backend_mode)
    if reusable:
        _register(reusable, status.backend_mode, why, changes, reused=True)
        return done(True, f"Vorhandener Snapshot '{reusable}' wird wiederverwendet.")

    if not _enough_space(cfg):
        return done(False, f"Weniger als {cfg.min_free_gb} GB frei, Snapshot nicht angelegt.")

    result = backend.create_snapshot(reason=f"pre-update ({why})"[:120])
    if not result.ok:
        return done(False, result.message)

    name = result.snapshot.name if result.snapshot else result.snapshot_name
    if name:
        _register(name, status.backend_mode, why, changes, reused=False)
    if cfg.keep > 0:
        pruned = backend.prune_snapshots(keep=cfg.keep)
        if not pruned.ok:
            state.log(f"Aufräumen: {pruned.message}")
    return done(True, result.message)


__all__ = ["OWN_PREFIX", "decide", "find_reusable", "run_pre_update"]
