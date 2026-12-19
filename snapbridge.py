"""
Pachul — snapbridge.py
Optionale Anbindung an pachul-snap (ausschliesslich über dessen CLI, da
pachul-snap eine Qt- und Pachul eine GTK-Oberfläche hat). Ohne pachul-snap
liefert jede Funktion einen neutralen Wert.
"""

import json
import os
import re
import shlex
import shutil
import subprocess

MIN_VERSION = (0, 11, 0)
HOOK_PATHS = (
    "/usr/share/libalpm/hooks/05-pachul-snap.hook",
    "/etc/pacman.d/hooks/05-pachul-snap.hook",
)
_path_cache = False


def executable():
    """Pfad zu einem passenden, systemweit installierten pachul-snap, sonst None."""
    global _path_cache
    if _path_cache is False:
        _path_cache = None
        # Bewusst nur Systempfade: das Programm wird per pkexec als root gestartet
        path = shutil.which("pachul-snap", path="/usr/bin:/usr/local/bin")
        if path:
            try:
                out = subprocess.run([path, "--version"], capture_output=True,
                                     text=True, timeout=10).stdout
                match = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
                if match and tuple(map(int, match.groups())) >= MIN_VERSION:
                    _path_cache = path
            except (OSError, subprocess.SubprocessError):
                pass
    return _path_cache


def _version_of(path):
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10).stdout
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
        return tuple(map(int, match.groups())) if match else None
    except (OSError, subprocess.SubprocessError):
        return None


def installed_version():
    """Version des systemweit installierten pachul-snap (egal wie alt), sonst None."""
    for path in ("/usr/bin/pachul-snap", "/usr/local/bin/pachul-snap"):
        if os.path.exists(path):
            return _version_of(path)
    return None


def bundled_version():
    """Version der mit diesem Pachul ausgelieferten Module."""
    try:
        from pachul_snap import __version__
        return tuple(int(x) for x in __version__.split("."))
    except (ImportError, ValueError):
        return None


def setup_script():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pachul-snap-setup")
    return path if os.access(path, os.X_OK) else None


def _package_owned():
    try:
        return subprocess.run(["pacman", "-Qo", "/usr/bin/pachul-snap"],
                              capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def setup_needed():
    """None, wenn alles stimmt, sonst (Aktion, Grund). Nur unter Arch sinnvoll."""
    return _setup_core()


def _setup_core():
    if not setup_script() or not shutil.which("pacman") or not os.path.isdir("/etc/pacman.d"):
        return None
    local_hook = os.path.exists("/etc/pacman.d/hooks/05-pachul-snap.hook")
    if _package_owned():
        # Reste einer früheren Einzelinstallation würden das Paket übersteuern
        if local_hook or os.path.exists("/usr/local/bin/pachul-snap"):
            return ("legacy-clean", "old")
        return None
    have, want = installed_version(), bundled_version()
    if have is None:
        return ("install", "missing")
    if want and have < want:
        return ("install", "outdated")
    if not hook_installed():
        return ("install", "no-hook")
    return None


def setup_cmd(action):
    return shlex.join(["pkexec", setup_script(), action])


def hook_installed():
    return any(os.path.exists(p) for p in HOOK_PATHS)


def _root_cmd(*args):
    return shlex.join(["pkexec", executable(), *args])


def pre_update_cmd(force=False):
    """Befehl vor dem Upgrade. None, wenn der pacman-Hook das ohnehin erledigt."""
    if force:
        return _root_cmd("pre-update", "--force", "--source", "pachul")
    if hook_installed():
        return None
    return _root_cmd("pre-update", "--source", "pachul")


def skip_cmd():
    """Befehl, der den Hook für diesen Lauf aussetzt (None ohne Hook)."""
    return _root_cmd("skip-once") if hook_installed() else None


def restore_cmd(name):
    return _root_cmd("restore", name, "--apply")


def delete_cmd(name):
    return _root_cmd("delete", name)


def _query(*args, default):
    path = executable()
    if not path:
        return default
    try:
        out = subprocess.run([path, "--json", *args], capture_output=True,
                             text=True, timeout=120).stdout
        return json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return default


def points():
    return _query("points", default=[])


def prune_cmd(keep=5):
    return _root_cmd("prune", "--keep", str(keep))


def configure_timeshift_cmd(mode):
    return _root_cmd("configure-timeshift", "--type", mode)


def status():
    """Zustand des Backends (ohne Root). Leeres dict, wenn nicht abfragbar."""
    return _query("status", default={})


def setup_check():
    return _query("setup-check", default={})


def timeshift_open_cmd():
    """Timeshift braucht Root: 'timeshift-launcher' fragt selbst, 'timeshift-gtk' nur per pkexec."""
    if shutil.which("timeshift-launcher"):
        return ["timeshift-launcher"]
    if shutil.which("timeshift-gtk") and shutil.which("pkexec"):
        return ["pkexec", "env", f"DISPLAY={os.environ.get('DISPLAY', ':0')}",
                f"XAUTHORITY={os.environ.get('XAUTHORITY', '')}", "timeshift-gtk"]
    return None


def all_points():
    """Alle Stände aus Snapper, Timeshift und Btrfs (fragt nach dem Passwort). None bei Abbruch."""
    path = executable()
    if not path:
        return None
    try:
        res = subprocess.run(["pkexec", path, "--json", "all"], capture_output=True,
                             text=True, timeout=600)
        return json.loads(res.stdout) if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def create_cmd():
    return _root_cmd("create", "--reason", "pachul")


def settings_cmd(values):
    return _root_cmd("settings", "set", json.dumps(values))


def settings():
    """Aktuelle Einstellungen (fragt nach dem Passwort). None bei Abbruch."""
    path = executable()
    if not path:
        return None
    try:
        res = subprocess.run(["pkexec", path, "settings", "get"], capture_output=True,
                             text=True, timeout=600)
        return json.loads(res.stdout) if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def new_problems():
    """Neue Probleme seit dem Snapshot-Lauf der letzten 6 Stunden."""
    report = _query("health", default={})
    age = report.get("age_seconds")
    if age is None or age > 6 * 3600:
        return []
    return report.get("new_problems", [])
