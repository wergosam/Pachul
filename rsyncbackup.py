#!/usr/bin/env python3
"""
Pachul — rsyncbackup.py
rsync-basiertes Backup-Werkzeug. Bewusst ohne GTK: dieselbe Datei ist
Bibliothek (für den Dialog in Pachul) und eigenständiges Kommandozeilen-
programm (für Terminal, systemd-Timer und pkexec).

Zwei Betriebsarten pro Profil:

* snapshot — jedes Backup landet in einem eigenen, datierten Ordner
  (``2026-12-19_143000``). Unveränderte Dateien werden per ``--link-dest``
  als Hardlinks vom vorigen Backup übernommen: jeder Ordner sieht aus wie
  ein volles Backup, braucht aber nur den Platz der Änderungen. Die ältesten
  Backups werden nach der eingestellten Anzahl automatisch entfernt.
* mirror — ein einziger, laufend aktualisierter Spiegel (rsync --delete).

Sicherheitsnetze (ein Backup-Werkzeug darf nie Daten vernichten):

* Das Ziel muss leer sein oder eine ``.pachul-backup``-Markierung tragen —
  ein versehentlich falsch gewählter Ordner wird nie angefasst. Ein
  bestehendes Fremd-Backup lässt sich nur bewusst übernehmen (``--adopt``;
  der Dialog fragt vorher nach).
* Ein nicht eingehängtes USB-Laufwerk unter /run/media oder /media wird
  erkannt (sonst würde das Backup still auf die Systemplatte geschrieben).
* Das Ziel darf nicht innerhalb einer Quelle liegen und umgekehrt.
* Ein Snapshot entsteht zuerst als ``*.partial`` und wird erst nach Erfolg
  umbenannt; ältere Backups werden nur nach einem erfolgreichen Lauf gelöscht.
* Profile enthalten keine frei wählbaren rsync-Optionen (wichtig, weil ein
  Profil mit Root-Rechten ausgeführt werden kann).

Exit-Codes: 0 = ok, 1 = Fehler, 2 = Profil/Aufruf ungültig,
3 = fertig, aber mit Warnungen (z. B. unlesbare Dateien).
"""

import argparse
import fcntl
import json
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

try:                                    # Übersetzungen nur, wenn Pachul da ist
    from i18n import tr
except Exception:                       # eigenständig / ohne GTK: Englisch
    def tr(text):
        return text

VERSION = "1.0.0"

MARKER = ".pachul-backup"
TS_FORMAT = "%Y-%m-%d_%H%M%S"
SNAP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")

MODES = ("snapshot", "mirror")
SCHEDULES = ("", "hourly", "daily", "weekly", "monthly")

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_WARN = 0, 1, 2, 3

PRESET_HOME_EXCLUDES = [
    ".cache/", ".local/share/Trash/", ".thumbnails/",
    ".var/app/*/cache/", "node_modules/", "__pycache__/",
]
# Alle versteckten Dateien und Ordner (Name beginnt mit einem Punkt), auf jeder Ebene.
PRESET_HIDDEN_EXCLUDES = [".*"]
PRESET_SYSTEM_EXCLUDES = [
    "/dev/*", "/proc/*", "/sys/*", "/run/*", "/tmp/*", "/var/tmp/*",
    "/mnt/*", "/media/*", "/lost+found", "/var/cache/*", "/var/lib/pacman/sync/*",
]


def _real_home():
    """Home des echten Benutzers — auch wenn per pkexec/sudo als root gelaufen."""
    uid = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID")
    if os.geteuid() == 0 and uid and uid.isdigit():
        try:
            return Path(pwd.getpwuid(int(uid)).pw_dir)
        except KeyError:
            pass
    return Path.home()


def _xdg(var, default):
    value = os.environ.get(var)
    if value and os.geteuid() != 0:
        return Path(value)
    return _real_home() / default


# Modulweite Pfade (Tests biegen sie um)
CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / "pachul"
STATE_DIR = _xdg("XDG_STATE_HOME", ".local/state") / "pachul" / "backup"
PROFILES_FILE = CONFIG_DIR / "backup-profiles.json"
SYSTEMD_USER_DIR = _xdg("XDG_CONFIG_HOME", ".config") / "systemd" / "user"
SCRIPT_PATH = os.path.abspath(__file__)


# ─── Profil ──────────────────────────────────────────────────────────────────

@dataclass
class Profile:
    name: str
    sources: list = field(default_factory=list)
    dest: str = ""
    mode: str = "snapshot"
    keep: int = 7                       # nur snapshot: so viele Backups behalten
    excludes: list = field(default_factory=list)
    one_file_system: bool = True        # rsync -x: keine anderen Laufwerke betreten
    acls_xattrs: bool = False           # rsync -AX
    bwlimit_kbps: int = 0               # 0 = unbegrenzt
    as_root: bool = False               # per pkexec als root (System-Backups)
    schedule: str = ""                  # "" | hourly | daily | weekly | monthly
    delete_excluded: bool = False       # nur mirror: übersprungene Elemente auch aus dem Backup löschen

    short_paths: bool = False           # Quelle direkt ins Ziel (…/manjaro statt …/home/manjaro)
    safe_links: bool = False            # rsync --safe-links
    skip_owner: bool = False            # rsync --no-owner --no-group (wie -rlptD)
    list_files: bool = False            # rsync -v
    write_log: bool = False             # rsync --log-file

    @classmethod
    def from_dict(cls, name, data):
        known = {k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__ and k != "name"}
        return cls(name=name, **known)

    def to_dict(self):
        data = asdict(self)
        data.pop("name")
        return data


def valid_name(name):
    return bool(NAME_RE.match(name or ""))


def _norm(path):
    """Absoluten, normalisierten Pfad ohne Symlink-Auflösung des letzten Teils."""
    return os.path.normpath(os.path.expanduser(path.strip()))


def _inside(child, parent):
    child, parent = os.path.realpath(child), os.path.realpath(parent)
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def validate_profile(p):
    """Strukturfehler (blockieren das Speichern). Liste lesbarer Meldungen."""
    errors = []
    if not valid_name(p.name):
        errors.append(tr("The profile name may only contain letters, digits, - _ . (max. 32 characters)."))
    if p.mode not in MODES:
        errors.append(tr("Unknown backup mode."))
    if not p.sources:
        errors.append(tr("Choose at least one folder or file to back up."))
    for src in p.sources:
        if not src.startswith("/"):
            errors.append(tr("Source paths must be absolute: {path}").format(path=src))
        elif PRESET_HIDDEN_EXCLUDES[0] in p.excludes and os.path.basename(os.path.normpath(src)).startswith("."):
            errors.append(tr("The source {path} is hidden itself, but hidden files and folders are set to be skipped. Turn that option off or remove this source.").format(path=src))
    if not p.dest:
        errors.append(tr("Choose a destination folder."))
    elif not p.dest.startswith("/"):
        errors.append(tr("The destination must be an absolute path."))
    elif os.path.normpath(p.dest) == "/":
        errors.append(tr("The root directory cannot be the destination."))
    if p.dest.startswith("/") and p.sources:
        for src in p.sources:
            if not src.startswith("/"):
                continue
            if _inside(p.dest, src):
                errors.append(tr("The destination lies inside a source ({path}); the backup would copy itself.").format(path=src))
            elif _inside(src, p.dest):
                errors.append(tr("A source lies inside the destination ({path}).").format(path=src))
    if not isinstance(p.keep, int) or p.keep < 1 or p.keep > 999:
        errors.append(tr("The number of backups to keep must be between 1 and 999."))
    if not isinstance(p.bwlimit_kbps, int) or p.bwlimit_kbps < 0:
        errors.append(tr("The speed limit must be 0 (unlimited) or higher."))
    if p.short_paths:
        names = [os.path.basename(os.path.normpath(s)) for s in p.sources]
        if "" in names or len(set(names)) != len(names):
            errors.append(tr("Without the full path, every source needs its own folder or file name."))
    if p.schedule not in SCHEDULES:
        errors.append(tr("Unknown schedule."))
    if p.schedule and p.as_root:
        errors.append(tr("Scheduled backups cannot use administrator rights (nobody could enter the password). Back up only files you own, or start this profile manually."))
    return errors


def folder_exclude(path):
    """Ausschluss-Muster für einen ganzen Ordner: absolut verankert, nur Ordner (``/…/``).
    Platzhalter-Zeichen im Pfad werden maskiert, damit der Ordner wörtlich gemeint ist."""
    clean = os.path.normpath(path)
    return re.sub(r"([\\*?\[])", r"\\\1", clean) + "/"


def folder_from_exclude(pattern):
    """Gegenstück zu folder_exclude(): Ordnerpfad oder None, wenn das Muster kein Ordner ist."""
    if not (pattern.startswith("/") and pattern.endswith("/") and len(pattern) > 1):
        return None
    if re.search(r"(?<!\\)[*?\[]", pattern):
        return None                      # echtes Platzhalter-Muster, kein einzelner Ordner
    return re.sub(r"\\([\\*?\[])", r"\1", pattern[:-1])


def _mount_missing(dest):
    """True, wenn dest unter /run/media oder /media liegt, aber kein Laufwerk
    eingehängt ist (Ordner würde sonst auf der Systemplatte landen)."""
    real = os.path.realpath(dest)
    for prefix in ("/run/media", "/media"):
        if real.startswith(prefix + "/"):
            cur = real
            while cur not in (prefix, "/", ""):
                if os.path.ismount(cur):
                    return False
                cur = os.path.dirname(cur)
            return True
    return False


def foreign_dest_entries(dest):
    """Einträge im Zielordner, wenn er nicht leer ist und keine Pachul-Markierung
    trägt (z. B. ein altes Backup aus einem anderen Programm); sonst []. Der
    Dialog fragt in diesem Fall nach, ob der Ordner übernommen werden soll."""
    d = Path(dest or "")
    if not str(dest).startswith("/") or _mount_missing(dest) or not d.is_dir():
        return []
    if read_marker(d) is not None:
        return []
    try:
        return sorted(e for e in os.listdir(d) if e != "lost+found")
    except OSError:
        return []


NO_UNIX_FS = {"vfat": "FAT32", "msdos": "FAT", "exfat": "exFAT", "ntfs": "NTFS", "ntfs3": "NTFS",
              "fuseblk": "NTFS/exFAT", "fuse.ntfs-3g": "NTFS", "fuse.exfat": "exFAT"}
LOW_SPACE_BYTES = 1 << 30                 # unter 1 GiB frei: warnen


def _human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def dest_fs_info(path):
    """(Dateisystem-Typ, freie Bytes) des Ziels; (None, None) wenn nicht ermittelbar."""
    cur = os.path.realpath(path)
    while cur and not os.path.exists(cur) and cur != "/":
        cur = os.path.dirname(cur)
    fstype, best = None, -1
    try:
        for line in Path("/proc/self/mounts").read_text().splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mp = parts[1].replace("\\040", " ")
            if (cur == mp or cur.startswith(mp.rstrip("/") + "/")) and len(mp) > best:
                fstype, best = parts[2], len(mp)
    except OSError:
        pass
    try:
        st = os.statvfs(cur)
        free = st.f_bavail * st.f_frsize
    except OSError:
        free = None
    return fstype, free


def runtime_problems(p, adopt=False):
    """(errors, warnings) für einen tatsächlichen Lauf — prüft das Dateisystem."""
    errors, warnings = [], []
    for src in p.sources:
        if not os.path.lexists(src):
            errors.append(tr("Source not found: {path}").format(path=src))
    if _mount_missing(p.dest):
        errors.append(tr("The destination drive is not mounted: {path}").format(path=p.dest))
        return errors, warnings
    dest = Path(p.dest)
    if not dest.exists():
        # Nur ein einzelner fehlender Ordner wird angelegt — nie ein ganzer Pfad
        # (sonst entstünde ein „/mnt/backup“ auf der Systemplatte).
        if not dest.parent.is_dir():
            errors.append(tr("The destination does not exist: {path}").format(path=p.dest))
    elif not dest.is_dir():
        errors.append(tr("The destination is not a folder: {path}").format(path=p.dest))
    else:
        marker = read_marker(dest)
        entries = [e for e in os.listdir(dest) if e not in ("lost+found",)]
        if marker is None and entries and adopt:
            warnings.append(tr("The folder {path} was not created by Pachul. It is taken over as the backup folder of this profile.").format(path=p.dest))
        elif marker is None and entries:
            errors.append(tr("The folder {path} is not empty and was not created by Pachul. Choose an empty folder as the destination.").format(path=p.dest))
            errors.append(tr("To use this folder anyway, start the backup from the Pachul window and confirm, or add --adopt to the command."))
        elif marker is not None and marker.get("profile") not in (p.name, None) and not adopt:
            errors.append(tr("This folder belongs to the backup profile \"{other}\". Use --adopt to take it over.").format(other=marker.get("profile")))
        if not os.access(dest, os.W_OK) and os.geteuid() != 0 and not p.as_root:
            errors.append(tr("No write permission for the destination: {path}").format(path=p.dest))
    if not errors:
        fstype, free = dest_fs_info(p.dest)
        if fstype in NO_UNIX_FS:
            warnings.append(tr("The destination uses the {fs} file system. It cannot store Linux permissions, symbolic links and hardlinks, and files over 4 GB fail on FAT32. For a reliable backup use a drive formatted with ext4 or btrfs.").format(fs=NO_UNIX_FS[fstype]))
        if free is not None and free < LOW_SPACE_BYTES:
            warnings.append(tr("Only {free} are free on the destination drive.").format(free=_human(free)))
        try:
            dest_dev = os.stat(dest if dest.exists() else dest.parent).st_dev
            if all(os.path.exists(s) and os.stat(s).st_dev == dest_dev for s in p.sources):
                warnings.append(tr("The backup is on the same drive as the original data. It does not protect against a drive failure."))
        except OSError:
            pass
    return errors, warnings


# ─── Profile speichern / laden ───────────────────────────────────────────────

def _write_json_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)


def load_profiles(path=None):
    """{name: Profile}; fehlende/defekte Datei ergibt ein leeres Dict."""
    try:
        raw = json.loads(Path(path or PROFILES_FILE).read_text())
        return {n: Profile.from_dict(n, d) for n, d in raw.get("profiles", {}).items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def save_profile(p, path=None):
    errors = validate_profile(p)
    if errors:
        raise ValueError("\n".join(errors))
    target = Path(path or PROFILES_FILE)
    profiles = load_profiles(target)
    profiles[p.name] = p
    _write_json_atomic(target, {"version": 1, "profiles": {n: q.to_dict() for n, q in sorted(profiles.items())}})


def delete_profile(name, path=None):
    target = Path(path or PROFILES_FILE)
    profiles = load_profiles(target)
    if profiles.pop(name, None) is None:
        return False
    _write_json_atomic(target, {"version": 1, "profiles": {n: q.to_dict() for n, q in sorted(profiles.items())}})
    return True


# ─── Marker, Status, Schnappschüsse ──────────────────────────────────────────

def read_marker(dest):
    try:
        return json.loads((Path(dest) / MARKER).read_text())
    except OSError:
        return None
    except ValueError:
        return {}


def write_marker(dest, profile):
    (Path(dest) / MARKER).write_text(json.dumps(
        {"tool": "pachul-rsyncbackup", "profile": profile.name, "mode": profile.mode,
         "created": datetime.now().isoformat(timespec="seconds")}, indent=2))


@dataclass
class Snapshot:
    name: str
    path: str
    time: datetime


def list_snapshots(dest):
    """Vollständige Snapshots, neueste zuerst (``*.partial`` zählt nicht)."""
    out = []
    try:
        for entry in os.scandir(dest):
            if SNAP_RE.match(entry.name) and entry.is_dir(follow_symlinks=False):
                try:
                    out.append(Snapshot(entry.name, entry.path, datetime.strptime(entry.name, TS_FORMAT)))
                except ValueError:
                    pass
    except OSError:
        return []
    return sorted(out, key=lambda s: s.name, reverse=True)


def resolve_snapshot(dest, ref):
    """„latest“ oder ein Snapshot-Name → Snapshot, sonst None."""
    snaps = list_snapshots(dest)
    if ref in ("latest", "", None):
        return snaps[0] if snaps else None
    return next((s for s in snaps if s.name == ref), None)


def _status_file(name):
    return STATE_DIR / f"{name}.json"


def last_status(name):
    """{'time': iso, 'code': int, 'seconds': float} des letzten Laufs oder None."""
    try:
        return json.loads(_status_file(name).read_text())
    except (OSError, ValueError):
        return None


def _record_status(name, code, seconds):
    try:
        _write_json_atomic(_status_file(name), {"time": datetime.now().isoformat(timespec="seconds"),
                                                "code": code, "seconds": round(seconds, 1)})
        _give_to_user(_status_file(name))
    except OSError:
        pass


def _give_to_user(path):
    """Von root angelegte Dateien/Ordner dem echten Benutzer zurückgeben.

    Es werden nur Einträge *unterhalb seines Home* angefasst, die root gehören
    — nie ein Systemordner."""
    uid = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID")
    if os.geteuid() != 0 or not (uid and uid.isdigit()):
        return
    try:
        pw = pwd.getpwuid(int(uid))
    except KeyError:
        return
    home = os.path.realpath(pw.pw_dir)
    cur = os.path.abspath(str(path))
    while cur != home and cur.startswith(home + "/"):
        try:
            if os.lstat(cur).st_uid == 0:
                os.lchown(cur, pw.pw_uid, pw.pw_gid)
        except OSError:
            break
        cur = os.path.dirname(cur)


# ─── rsync-Kommandos ─────────────────────────────────────────────────────────

def rsync_available():
    return shutil.which("rsync") is not None


def _rel(p, path):
    """Wo ein Quellpfad innerhalb des Backups liegt."""
    path = os.path.normpath(path)
    if p.short_paths:
        for src in map(os.path.normpath, p.sources):
            if path == src or path.startswith(src.rstrip("/") + "/"):
                return os.path.relpath(path, os.path.dirname(src))
    return path.lstrip("/")


def _source_arg(p, src):
    """Mit -R zählt nur der Pfad nach „/./“."""
    if not p.short_paths:
        return src
    head, tail = os.path.split(os.path.normpath(src))
    return f"{head.rstrip('/')}/./{tail}"


def _exclude_for(p, pattern):
    """Verankerte Muster an die verkürzte Ordnerstruktur anpassen."""
    if p.short_paths and pattern.startswith("/"):
        for src in p.sources:
            parent = folder_exclude(os.path.dirname(os.path.normpath(src))).rstrip("/")
            if parent and pattern.startswith(parent + "/"):
                return pattern[len(parent):]
    return pattern


def log_file(name):
    return STATE_DIR / f"{name}.log"


def _common_args(p, tty):
    args = ["rsync", "-aR", "--human-readable", "--info=stats2" + (",progress2" if tty else "")]
    if p.one_file_system:
        args.append("-x")
    if p.acls_xattrs:
        args += ["-A", "-X"]
    if p.bwlimit_kbps:
        args.append(f"--bwlimit={int(p.bwlimit_kbps)}")
    if p.mode == "mirror" and p.delete_excluded:
        # Die Markierung des Zielordners darf nie gelöscht werden (sie ist „versteckt“).
        # Schutzregeln müssen vor den Ausschlüssen stehen: die erste passende Regel gilt.
        args.append(f"--filter=P /{MARKER}")
    if p.safe_links:
        args.append("--safe-links")
    if p.skip_owner:
        args += ["--no-owner", "--no-group"]
    args += [f"--exclude={_exclude_for(p, pat)}" for pat in p.excludes if pat.strip()]
    return args


def build_backup_cmd(p, target, link_dest=None, dry_run=False, tty=False):
    """rsync-Aufruf als Argumentliste (kein Shell-String → keine Injektion).

    ``--`` trennt Optionen von Pfaden; alle Quellen sind absolut (also nie
    „host:pfad“) und -R legt ihre volle Ordnerstruktur im Ziel an.
    """
    args = _common_args(p, tty)
    if p.mode == "mirror":
        args.append("--delete-after")
        if p.delete_excluded:
            args.append("--delete-excluded")
    else:
        args.append("--delete")                    # nur im frischen/partial-Snapshot
        if link_dest:
            args.append(f"--link-dest={link_dest}")
    if dry_run:
        args += ["-n", "--itemize-changes"]
    else:
        if p.list_files:
            args.append("-v")
        if p.write_log:
            args.append(f"--log-file={log_file(p.name)}")
    return args + ["--"] + [_source_arg(p, s) for s in p.sources] + [str(target).rstrip("/") + "/"]


def build_restore_cmds(p, snapshot_path, only=None, to=None, dry_run=False, undo_dir=None, tty=False):
    """Liste von rsync-Aufrufen, die ein Backup zurückspielen.

    only  — einzelner absoluter Pfad (Datei oder Ordner) statt alles
    to    — in diesen Ordner wiederherstellen statt an den Originalort
    Es wird nie gelöscht; ersetzte Dateien wandern nach undo_dir.
    """
    base = ["rsync", "-a", "--human-readable", "--info=stats2" + (",progress2" if tty else "")]
    if p.acls_xattrs:
        base += ["-A", "-X"]
    if dry_run:
        base += ["-n", "--itemize-changes"]
    snap = snapshot_path.rstrip("/")
    cmds = []

    if only:
        only = os.path.normpath(only)
        if not any(only == s or only.startswith(s.rstrip("/") + "/") for s in p.sources):
            raise ValueError(tr("{path} is not part of this backup profile.").format(path=only))
        rel = _rel(p, only)
        in_snap = os.path.join(snap, rel)
        is_dir = os.path.isdir(in_snap) and not os.path.islink(in_snap)
        if to:
            cmds.append(base + ["-R", "--", f"{snap}/./{rel}", str(to).rstrip("/") + "/"])
        else:
            args = list(base)
            if undo_dir:
                args += ["--backup", f"--backup-dir={undo_dir}"]
            suffix = "/" if is_dir else ""
            cmds.append(args + ["--", in_snap + suffix, only + suffix])
        return cmds

    for src in p.sources:
        rel = _rel(p, src)
        in_snap = os.path.join(snap, rel)
        is_dir = os.path.isdir(in_snap) and not os.path.islink(in_snap)
        suffix = "/" if is_dir else ""
        if to:
            cmds.append(base + ["-R", "--", f"{snap}/./{rel}", str(to).rstrip("/") + "/"])
        else:
            args = list(base)
            if undo_dir:
                args += ["--backup", f"--backup-dir={undo_dir}"]
            cmds.append(args + ["--", in_snap + suffix, os.path.normpath(src) + suffix])
    return cmds


# ─── Ausführung ──────────────────────────────────────────────────────────────

class BackupError(Exception):
    pass


class _Lock:
    """Verhindert zwei gleichzeitige Läufe desselben Profils."""
    def __init__(self, name):
        self.path = STATE_DIR / f"{name}.lock"
        self.fh = None

    def __enter__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _give_to_user(STATE_DIR)
        self.fh = open(self.path, "w")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.close()
            raise BackupError(tr("This backup is already running."))
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
        finally:
            self.fh.close()


def _say(text, quiet=False):
    if not quiet:
        print(text, flush=True)


def _run(args):
    """rsync starten und den Exit-Code zurückgeben (Ausgabe geht direkt ans Terminal)."""
    return subprocess.call(args)


def _rmtree_force(path):
    """Löschen auch bei schreibgeschützten Ordnern (typisch in Backups)."""
    def _fix(func, target, _exc):
        try:
            os.chmod(os.path.dirname(target), stat.S_IRWXU)
            os.chmod(target, stat.S_IRWXU)
            func(target)
        except OSError:
            pass
    shutil.rmtree(path, onerror=_fix)
    if os.path.lexists(path):
        raise OSError(f"could not remove {path}")


def prune(p, keep=None, quiet=False):
    """Alte Snapshots entfernen; gibt die Namen der gelöschten zurück."""
    keep = max(1, keep if keep is not None else p.keep)
    removed = []
    for snap in list_snapshots(p.dest)[keep:]:
        _say(tr("Removing old backup: {name}").format(name=snap.name), quiet)
        try:
            _rmtree_force(snap.path)
            removed.append(snap.name)
        except OSError as exc:
            _say(tr("Could not remove {name}: {err}").format(name=snap.name, err=exc), quiet)
    _update_latest_link(p.dest)
    return removed


def _update_latest_link(dest):
    link = Path(dest) / "latest"
    snaps = list_snapshots(dest)
    try:
        if link.is_symlink() or link.exists():
            link.unlink()
        if snaps:
            link.symlink_to(snaps[0].name)
    except OSError:
        pass


def _stat_bytes(output, label):
    m = re.search(re.escape(label) + r":\s*([\d.,]+)\s*bytes", output)
    return int(re.sub(r"[.,]", "", m.group(1))) if m else None


def estimate_transfer(p, target, link_dest=None):
    """Probelauf mit Statistik: (neu/geändert in Bytes, Gesamtgrösse der Quelle) oder None.

    Das ist derselbe rsync-Aufruf wie der echte Lauf (gleiche Ausschlüsse, gleicher
    Vergleich mit dem letzten Snapshot), nur mit -n — es wird nichts geschrieben."""
    cmd = build_backup_cmd(p, target, link_dest=link_dest, dry_run=True, tty=False)
    cmd = [a for a in cmd if a not in ("--human-readable", "--itemize-changes")]
    cmd.insert(1, "--no-human-readable")
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                             env={**os.environ, "LC_ALL": "C"})
    except OSError:
        return None
    if res.returncode not in (0, 23, 24):
        return None
    new = _stat_bytes(res.stdout, "Total transferred file size")
    total = _stat_bytes(res.stdout, "Total file size")
    return (new, total) if new is not None and total is not None else None


def _space_check(p, target, link_dest, quiet):
    """True, wenn das Backup auf das Ziel passt (oder sich das nicht ermitteln lässt)."""
    fstype, free = dest_fs_info(p.dest)
    if free is None:
        return True
    _say(tr("Calculating the space needed (reading the source folders)…"), quiet)
    est = estimate_transfer(p, target, link_dest)
    if est is None:
        _say("⚠ " + tr("The space needed could not be calculated. The backup continues without this check."), quiet)
        return True
    new_bytes, total_bytes = est
    # Ohne Hardlinks (FAT/exFAT/NTFS) belegt jeder Snapshot die volle Grösse.
    needed = total_bytes if (p.mode == "snapshot" and fstype in NO_UNIX_FS) else new_bytes
    needed += int(needed * 0.03) + (64 << 20)          # Sicherheitszuschlag: Verwaltungsdaten, Rundung
    _say(tr("Space needed: about {need} (including a safety margin), free on the destination: {free}.").format(
        need=_human(needed), free=_human(free)), quiet)
    if needed > free:
        _say("✗ " + tr("Not enough space on the destination: about {need} are needed, but only {free} are free. Free up space, choose a larger drive or skip more folders. To start anyway, run the backup on the command line with --skip-space-check.").format(
            need=_human(needed), free=_human(free)))
        return False
    _say("✓ " + tr("There is enough space on the destination."), quiet)
    return True


def run_backup(p, dry_run=False, adopt=False, quiet=False, tty=None, space_check=True, check_only=False):
    """Ein Backup ausführen. Gibt den Exit-Code (0/1/2/3) zurück.

    space_check — vor dem echten Lauf prüfen, ob das Ziel genug freien Platz hat
    check_only  — nur diese Prüfung ausführen, nichts schreiben"""
    tty = sys.stdout.isatty() if tty is None else tty
    errors = validate_profile(p)
    if errors:
        for e in errors:
            _say("✗ " + e)
        return EXIT_USAGE
    if not rsync_available():
        _say("✗ " + tr("rsync is not installed."))
        return EXIT_ERROR
    problems, warnings = runtime_problems(p, adopt=adopt)
    for w in warnings:
        _say("⚠ " + w, quiet)
    if problems:
        for e in problems:
            _say("✗ " + e)
        return EXIT_ERROR

    started = time.time()
    try:
        with _Lock(p.name):
            code = _run_locked(p, dry_run or check_only, adopt, quiet, tty, space_check, check_only)
    except BackupError as exc:
        _say("✗ " + str(exc))
        code = EXIT_ERROR
    if not dry_run and not check_only:
        _record_status(p.name, code, time.time() - started)
    return code


def _run_locked(p, dry_run, adopt, quiet, tty, space_check=True, check_only=False):
    dest = Path(p.dest)
    if not dest.exists():
        if dry_run:
            pass
        else:
            dest.mkdir()
    if not dry_run and (read_marker(dest) is None or adopt):
        write_marker(dest, p)

    link_dest = None
    if p.mode == "snapshot":
        previous = list_snapshots(dest)
        link_dest = previous[0].path if previous else None
        partials = sorted(d for d in (os.listdir(dest) if dest.exists() else []) if d.endswith(".partial"))
        target = dest / (partials[-1] if partials else datetime.now().strftime(TS_FORMAT) + ".partial")
        if partials:
            _say(tr("Continuing an interrupted backup…"), quiet)
    else:
        target = dest

    _say(tr("Backup \"{name}\" — {n} source(s) → {dest}").format(name=p.name, n=len(p.sources), dest=p.dest), quiet)
    if p.as_root and os.geteuid() != 0:
        _say("⚠ " + tr("This profile needs administrator rights."))
    fstype, free = dest_fs_info(p.dest)
    if fstype and free is not None:
        _say(tr("Destination: {fs} file system, {free} free.").format(fs=fstype, free=_human(free)), quiet)
    if check_only or (space_check and not dry_run):
        fits = _space_check(p, target, link_dest, quiet)
        if check_only:
            return EXIT_OK if fits else EXIT_ERROR
        if not fits:
            return EXIT_ERROR
    cmd = build_backup_cmd(p, target, link_dest=link_dest, dry_run=dry_run, tty=tty)
    if p.write_log and not dry_run:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _say(tr("Log file: {path}").format(path=log_file(p.name)), quiet)
    rc = _run(cmd)
    if p.write_log and not dry_run and log_file(p.name).exists():
        _give_to_user(log_file(p.name))

    if dry_run:
        _say(tr("Test run finished — nothing was changed."), quiet)
        return EXIT_OK if rc in (0, 23, 24) else EXIT_ERROR
    if rc not in (0, 23, 24):
        _say("✗ " + tr("rsync failed (exit {code}).").format(code=rc))
        if rc in (10, 11, 12, 14, 19, 20, 30):
            _say("ℹ " + tr("This error usually comes from the destination side: drive full, drive disconnected or asleep, or a file system that cannot store the files. Check the free space and the file system with:  df -hT {dest}").format(dest=shlex.quote(p.dest)))
        if p.mode == "snapshot":
            _say(tr("The unfinished backup is kept and will be continued next time."))
        return EXIT_ERROR

    if p.mode == "snapshot":
        final = dest / datetime.now().strftime(TS_FORMAT)
        for _ in range(5):                     # zwei Läufe in derselben Sekunde
            if not final.exists():
                break
            time.sleep(1)
            final = dest / datetime.now().strftime(TS_FORMAT)
        else:
            raise BackupError(tr("Could not name the new backup."))
        target.rename(final)
        _update_latest_link(dest)
        _say("✓ " + tr("Backup created: {name}").format(name=final.name), quiet)
        prune(p, quiet=quiet)
    else:
        _say("✓ " + tr("Mirror updated: {dest}").format(dest=p.dest), quiet)

    if rc == 23:
        _say("⚠ " + tr("Some files could not be read (permissions?). The backup is incomplete."))
        return EXIT_WARN
    return EXIT_OK


def run_restore(p, snapshot_ref="latest", only=None, to=None, dry_run=False, undo=True, tty=None):
    tty = sys.stdout.isatty() if tty is None else tty
    if p.mode != "snapshot":
        # Mirror: der Spiegel selbst ist der Datenstand; als „Snapshot“ behandeln
        snap_path = p.dest
    else:
        snap = resolve_snapshot(p.dest, snapshot_ref)
        if snap is None:
            _say("✗ " + tr("Backup not found: {name}").format(name=snapshot_ref))
            return EXIT_ERROR
        snap_path = snap.path
    if not rsync_available():
        _say("✗ " + tr("rsync is not installed."))
        return EXIT_ERROR
    undo_dir = None
    if undo and not to and not dry_run:
        undo_dir = str(_real_home() / ".local" / "share" / "pachul" / "restore-undo" / datetime.now().strftime(TS_FORMAT))
        os.makedirs(undo_dir, exist_ok=True)
        _give_to_user(Path(undo_dir))
    try:
        cmds = build_restore_cmds(p, snap_path, only=only, to=to, dry_run=dry_run, undo_dir=undo_dir, tty=tty)
    except ValueError as exc:
        _say("✗ " + str(exc))
        return EXIT_USAGE
    worst = EXIT_OK
    for cmd in cmds:
        rc = _run(cmd)
        if rc == 23:
            worst = max(worst, EXIT_WARN)
        elif rc not in (0, 24):
            _say("✗ " + tr("rsync failed (exit {code}).").format(code=rc))
            return EXIT_ERROR
    if dry_run:
        _say(tr("Test run finished — nothing was changed."))
    else:
        _say("✓ " + tr("Restore finished."))
        if undo_dir and os.path.isdir(undo_dir) and os.listdir(undo_dir):
            _say(tr("Replaced files were saved to: {path}").format(path=undo_dir))
        elif undo_dir:
            try:
                os.rmdir(undo_dir)
            except OSError:
                pass
    return worst


# ─── Zeitplan (systemd --user) ───────────────────────────────────────────────

def _unit_quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def unit_names(name):
    return f"pachul-backup-{name}.service", f"pachul-backup-{name}.timer"


def unit_files(p, python=None, script=None, profiles_file=None):
    """(service_text, timer_text) für systemd --user."""
    python = python or sys.executable or "/usr/bin/python3"
    script = script or SCRIPT_PATH
    exec_args = [python, script]
    if profiles_file:
        exec_args += ["--profiles", str(profiles_file)]
    exec_args += ["run", p.name, "--quiet"]
    service = (
        "[Unit]\n"
        f"Description=Pachul backup: {p.name}\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "Nice=19\n"
        "IOSchedulingClass=idle\n"
        "SuccessExitStatus=3\n"
        "ExecStart=" + " ".join(_unit_quote(a) for a in exec_args) + "\n"
    )
    timer = (
        "[Unit]\n"
        f"Description=Pachul backup schedule: {p.name}\n\n"
        "[Timer]\n"
        f"OnCalendar={p.schedule}\n"
        "Persistent=true\n"
        "RandomizedDelaySec=10min\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return service, timer


def _systemctl(*args):
    return subprocess.call(["systemctl", "--user", *args])


def apply_schedule(p, profiles_file=None):
    """Timer anlegen/aktualisieren bzw. entfernen, passend zu p.schedule."""
    service_name, timer_name = unit_names(p.name)
    service_path = SYSTEMD_USER_DIR / service_name
    timer_path = SYSTEMD_USER_DIR / timer_name
    if not p.schedule:
        _systemctl("disable", "--now", timer_name)
        for path in (service_path, timer_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        _systemctl("daemon-reload")
        return True
    service, timer = unit_files(p, profiles_file=profiles_file)
    SYSTEMD_USER_DIR.mkdir(parents=True, exist_ok=True)
    service_path.write_text(service)
    timer_path.write_text(timer)
    _systemctl("daemon-reload")
    return _systemctl("enable", "--now", timer_name) == 0


# ─── Kommandozeile ───────────────────────────────────────────────────────────

def _elevate(argv_tail, profiles_file):
    """Sich selbst per pkexec als root neu starten (kehrt nicht zurück)."""
    lang = ""
    try:
        import i18n
        lang = i18n.get_language()
    except Exception:
        pass
    cmd = ["pkexec", sys.executable or "/usr/bin/python3", SCRIPT_PATH,
           "--profiles", str(profiles_file)]
    if lang:
        cmd += ["--lang", lang]
    os.execvp("pkexec", cmd + argv_tail)


def _build_parser():
    ap = argparse.ArgumentParser(prog="rsyncbackup", description="rsync-basiertes Backup für Pachul")
    ap.add_argument("--version", action="version", version=f"rsyncbackup {VERSION}")
    ap.add_argument("--profiles", default=str(PROFILES_FILE), help="Profildatei")
    ap.add_argument("--lang", default="", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list-profiles", help="Profile auflisten").add_argument("--json", action="store_true")

    add = sub.add_parser("add", help="Profil anlegen (oder mit --force ersetzen)")
    add.add_argument("name")
    add.add_argument("--source", action="append", default=[], required=True)
    add.add_argument("--dest", required=True)
    add.add_argument("--mode", choices=MODES, default="snapshot")
    add.add_argument("--keep", type=int, default=7)
    add.add_argument("--exclude", action="append", default=[])
    add.add_argument("--preset", action="append", choices=["home", "system", "hidden"], default=[])
    add.add_argument("--delete-excluded", action="store_true", help="nur Spiegel: übersprungene Elemente auch aus dem vorhandenen Backup löschen")
    add.add_argument("--cross-fs", action="store_true", help="auch andere Laufwerke sichern")
    add.add_argument("--acls", action="store_true", help="ACLs und erweiterte Attribute")
    add.add_argument("--bwlimit", type=int, default=0, metavar="KB/S")
    add.add_argument("--root", action="store_true", help="mit Administratorrechten ausführen")
    add.add_argument("--schedule", choices=[s for s in SCHEDULES if s], default="")
    add.add_argument("--force", action="store_true")

    rm = sub.add_parser("remove", help="Profil löschen (Backups bleiben erhalten)")
    rm.add_argument("name")

    show = sub.add_parser("show", help="Profil und Status anzeigen")
    show.add_argument("name")
    show.add_argument("--json", action="store_true")

    check = sub.add_parser("check", help="Profil und Ziel prüfen")
    check.add_argument("name")

    run = sub.add_parser("run", help="Backup ausführen")
    run.add_argument("name")
    run.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts schreiben")
    run.add_argument("--adopt", action="store_true", help="Zielordner eines anderen Profils oder ein nicht leeres Fremd-Backup übernehmen")
    run.add_argument("--quiet", action="store_true")
    run.add_argument("--space-check", action="store_true", help="nur prüfen, ob der Platz auf dem Ziel reicht (nichts wird kopiert)")
    run.add_argument("--skip-space-check", action="store_true", help="die Platzprüfung vor dem Backup überspringen")

    snaps = sub.add_parser("snapshots", help="Vorhandene Backups auflisten")
    snaps.add_argument("name")
    snaps.add_argument("--json", action="store_true")

    rs = sub.add_parser("restore", help="Backup zurückspielen")
    rs.add_argument("name")
    rs.add_argument("snapshot", nargs="?", default="latest")
    rs.add_argument("--path", help="nur diese Datei/diesen Ordner (absoluter Originalpfad)")
    rs.add_argument("--to", help="in diesen Ordner statt an den Originalort")
    rs.add_argument("--dry-run", action="store_true")
    rs.add_argument("--no-undo", action="store_true", help="ersetzte Dateien nicht aufheben")

    pr = sub.add_parser("prune", help="Alte Backups löschen")
    pr.add_argument("name")
    pr.add_argument("--keep", type=int)

    sc = sub.add_parser("schedule", help="Zeitplan setzen")
    sc.add_argument("name")
    sc.add_argument("every", choices=["off", "hourly", "daily", "weekly", "monthly"])
    return ap


def _load_or_die(name, profiles_file):
    profiles = load_profiles(profiles_file)
    if name not in profiles:
        print("✗ " + tr("Unknown backup profile: {name}").format(name=name))
        sys.exit(EXIT_USAGE)
    return profiles[name]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = _build_parser().parse_args(argv)
    if args.lang:
        try:
            import i18n
            i18n._LANG = args.lang
        except Exception:
            pass
    pf = Path(args.profiles)

    if args.cmd == "list-profiles":
        profiles = load_profiles(pf)
        if args.json:
            print(json.dumps({n: p.to_dict() for n, p in profiles.items()}, indent=2, ensure_ascii=False))
        elif not profiles:
            print(tr("No backup profiles yet."))
        for n, p in profiles.items():
            if not args.json:
                print(f"{n:20} {p.mode:9} {', '.join(p.sources)} → {p.dest}")
        return EXIT_OK

    if args.cmd == "add":
        if args.name in load_profiles(pf) and not args.force:
            print("✗ " + tr("A profile named \"{name}\" already exists (use --force to replace it).").format(name=args.name))
            return EXIT_USAGE
        excludes = list(args.exclude)
        for preset in args.preset:
            excludes += {"home": PRESET_HOME_EXCLUDES, "hidden": PRESET_HIDDEN_EXCLUDES}.get(preset, PRESET_SYSTEM_EXCLUDES)
        p = Profile(args.name, [_norm(s) for s in args.source], _norm(args.dest), args.mode, args.keep,
                    list(dict.fromkeys(excludes)), not args.cross_fs, args.acls, args.bwlimit,
                    args.root, args.schedule, delete_excluded=args.delete_excluded)
        try:
            save_profile(p, pf)
        except ValueError as exc:
            print("✗ " + str(exc))
            return EXIT_USAGE
        if p.schedule:
            apply_schedule(p, pf)
        print("✓ " + tr("Profile saved: {name}").format(name=p.name))
        return EXIT_OK

    if args.cmd == "remove":
        p = load_profiles(pf).get(args.name)
        if p is None:
            print("✗ " + tr("Unknown backup profile: {name}").format(name=args.name))
            return EXIT_USAGE
        if p.schedule:
            p.schedule = ""
            apply_schedule(p, pf)
        delete_profile(args.name, pf)
        print("✓ " + tr("Profile removed: {name}").format(name=args.name))
        return EXIT_OK

    p = _load_or_die(args.name, pf)

    if args.cmd == "show":
        status = last_status(p.name)
        if args.json:
            print(json.dumps({"profile": p.to_dict(), "status": status,
                              "snapshots": [s.name for s in list_snapshots(p.dest)]}, indent=2, ensure_ascii=False))
        else:
            for key, value in p.to_dict().items():
                print(f"{key:16} {value}")
            if status:
                print(f"{'last run':16} {status['time']} (exit {status['code']})")
        return EXIT_OK

    if args.cmd == "check":
        errors = validate_profile(p)
        if not errors:
            e2, warnings = runtime_problems(p)
            errors += e2
        else:
            warnings = []
        if not rsync_available():
            errors.append(tr("rsync is not installed."))
        for e in errors:
            print("✗ " + e)
        for w in warnings:
            print("⚠ " + w)
        if not errors:
            print("✓ " + tr("Profile and destination are ready."))
        return EXIT_ERROR if errors else EXIT_OK

    if args.cmd == "snapshots":
        snaps = list_snapshots(p.dest)
        if args.json:
            print(json.dumps([{"name": s.name, "path": s.path, "time": s.time.isoformat()} for s in snaps], indent=2))
        elif not snaps:
            print(tr("No backups yet."))
        else:
            for s in snaps:
                print(s.name)
        return EXIT_OK

    if args.cmd == "schedule":
        p.schedule = "" if args.every == "off" else args.every
        try:
            save_profile(p, pf)
        except ValueError as exc:
            print("✗ " + str(exc))
            return EXIT_USAGE
        ok = apply_schedule(p, pf)
        print(("✓ " if ok else "⚠ ") + (tr("Schedule: {when}").format(when=args.every)))
        return EXIT_OK if ok else EXIT_WARN

    # Ab hier ggf. mit Root-Rechten
    if p.as_root and os.geteuid() != 0 and args.cmd in ("run", "restore", "prune"):
        tail = argv[argv.index(args.cmd):]      # nur der Befehlsteil, ohne --profiles/--lang
        _elevate(tail, pf)

    if args.cmd == "run":
        return run_backup(p, dry_run=args.dry_run, adopt=args.adopt, quiet=args.quiet,
                          space_check=not args.skip_space_check, check_only=args.space_check)

    if args.cmd == "restore":
        return run_restore(p, args.snapshot, only=args.path, to=args.to,
                           dry_run=args.dry_run, undo=not args.no_undo)

    if args.cmd == "prune":
        with _Lock(p.name):
            removed = prune(p, keep=args.keep)
        print("✓ " + tr("{n} old backup(s) removed.").format(n=len(removed)))
        return EXIT_OK

    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
