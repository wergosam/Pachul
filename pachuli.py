#!/usr/bin/env python3
"""pachuli - Basic AUR Package Helper (Python-Neuimplementierung)

Ein einfacher AUR-Helper zum Suchen, Installieren und Aktualisieren von
AUR-Paketen unter Arch/Manjaro. Kein vollwertiger Paketmanager - für
alles jenseits einfacher AUR-Operationen bitte weiterhin pacman nutzen.

Original: pachuli (Bash-Skript)
Diese Version: vollständige Python-Neuimplementierung mit pacman/yay-artiger
CLI (Operation -S/-R/-Q + stapelbare Modifikatoren, z.B. -Ss, -Syu, -Rns).
"""

from __future__ import annotations

import array
import atexit
import configparser
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

VERSION = "2.2.0"
AUR_ADDR = "https://aur.archlinux.org"
DEFAULT_BUILD_DIR = Path(
    os.environ.get("PACHULI_BUILDDIR", Path.home() / ".cache" / "pachuli" / "builds")
)
CONFIG_PATH = Path(
    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
) / "pachuli" / "config"
HTTP_TIMEOUT = 30


# --------------------------------------------------------------------------
# Terminalfarben / Ausgabe
# --------------------------------------------------------------------------

class Colors:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    RED = "\033[1;31m"
    GREEN = "\033[1;32m"
    YELLOW = "\033[1;33m"
    BLUE = "\033[34m"
    BRIGHT_BLUE = "\033[1;94m"
    WHITE = "\033[1;37m"
    DIM = "\033[2m"

    # feste Zuordnung für die gängigsten Arch-Repos
    REPO_COLORS = {
        "core": "\033[1;36m",      # Cyan
        "extra": "\033[1;35m",     # Magenta
        "multilib": "\033[1;33m",  # Gelb
        "aur": "\033[1;32m",       # Grün
    }
    # Rotation für unbekannte/Drittanbieter-Repos (z.B. chaotic-aur)
    REPO_FALLBACK_COLORS = [
        "\033[1;31m",  # Rot
        "\033[1;34m",  # Blau
        "\033[1;96m",  # Hellcyan
        "\033[1;95m",  # Hellmagenta
        "\033[1;93m",  # Hellgelb
        "\033[1;91m",  # Hellrot
    ]

    @classmethod
    def for_repo(cls, repo: str) -> str:
        """Liefert eine feste, konsistente Farbe für ein Repository.
        Bekannte Repos (core/extra/multilib/aur) haben feste Farben,
        alle anderen erhalten deterministisch eine Farbe aus der
        Rotation (per Hash des Namens, damit sie über mehrere Aufrufe
        hinweg gleich bleibt)."""
        color = cls.REPO_COLORS.get(repo.lower())
        if color:
            return color
        idx = sum(ord(c) for c in repo) % len(cls.REPO_FALLBACK_COLORS)
        return cls.REPO_FALLBACK_COLORS[idx]


class PachuliError(Exception):
    """Wird geworfen, wenn ein Vorgang abgebrochen werden muss."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def msg(text: str, color: str | None = None, quiet: bool = False) -> None:
    if quiet:
        return
    if color:
        print(f"{Colors.BOLD}{color}::{Colors.RESET} {Colors.BOLD}{text}{Colors.RESET}")
    else:
        print(text)


def die(text: str, code: int = 1) -> None:
    print(f"{Colors.RED}error:{Colors.RESET} {text}", file=sys.stderr)
    raise PachuliError(text, code)


def yesno(question: str, noconf: bool) -> bool:
    if noconf:
        return True
    try:
        answer = input(f"{Colors.BLUE}::{Colors.RESET} {Colors.BOLD}{question}? [Y/n]{Colors.RESET} ")
    except EOFError:
        return False
    answer = answer.strip()
    return answer == "" or answer.lower() == "y"


def find_editor() -> str | None:
    """Ermittelt einen tatsächlich verfügbaren Editor.

    Prüft zunächst $EDITOR bzw. $VISUAL, verwendet diese aber nur, wenn
    das darin genannte Programm auch wirklich installiert ist (per
    shutil.which). Andernfalls wird eine Liste gängiger Editoren
    durchprobiert. Gibt None zurück, wenn nichts gefunden wurde."""
    for var in ("EDITOR", "VISUAL"):
        candidate = os.environ.get(var)
        if candidate and shutil.which(candidate.split()[0]):
            return candidate
    for candidate in ("nano", "vim", "vi", "nvim", "micro"):
        if shutil.which(candidate):
            return candidate
    return None


def validate_pkg_name(pkg: str) -> str:
    """Stellt sicher, dass ein Paketname keine Pfad-Traversal oder
    Shell-Sonderzeichen enthält, bevor er zum Bauen eines Pfades
    (builddir / pkg) oder eines Subprocess-Arguments verwendet wird.
    Pacman-Paketnamen bestehen laut Namenskonvention nur aus
    Kleinbuchstaben, Ziffern und @.,_+- ; wir sind hier etwas
    grosszügiger (auch Grossbuchstaben erlaubt), aber blocken klar
    gefährliche Zeichen wie '/', '..', Leerzeichen, Shell-Metazeichen."""
    if not pkg or not re.match(r"^[\w.+-]+$", pkg) or ".." in pkg:
        die(f"ungültiger Paketname: '{pkg}'")
    return pkg


def parse_selection(text: str, count: int) -> set[int]:
    """Parst eine yay-artige Nummernauswahl aus einem Suchergebnis-Prompt.

    Unterstützt (jeweils durch Leerzeichen oder Kommas getrennt):
      - einzelne Nummern:        "1 3 5"
      - Bereiche:                "1-3"
      - Ausschlüsse (^):         "^4"          -> alles ausser 4
      - Kombinationen:           "1-6 ^3"      -> 1-6 ohne 3
      - "all"                    -> alle Treffer
      - leere Eingabe            -> keine Auswahl (Abbruch für diese Suche)
    """
    text = text.strip()
    if not text:
        return set()
    if text.lower() == "all":
        return set(range(1, count + 1))

    include: set[int] = set()
    exclude: set[int] = set()
    for tok in re.split(r"[\s,]+", text):
        if not tok:
            continue
        negate = tok.startswith("^")
        if negate:
            tok = tok[1:]
        target = exclude if negate else include
        if "-" in tok:
            a, _, b = tok.partition("-")
            try:
                a_i, b_i = int(a), int(b)
            except ValueError:
                continue
            lo, hi = min(a_i, b_i), max(a_i, b_i)
            target.update(range(lo, hi + 1))
        else:
            try:
                target.add(int(tok))
            except ValueError:
                continue

    if not include and exclude:
        # Nur Ausschlüsse angegeben (z.B. nur "^3") -> Basis ist "alle"
        include = set(range(1, count + 1))

    return {n for n in (include - exclude) if 1 <= n <= count}


# --------------------------------------------------------------------------
# Konfiguration
# --------------------------------------------------------------------------

def load_config() -> dict:
    """Lädt optionale Standardwerte aus ~/.config/pachuli/config
    (bzw. $XDG_CONFIG_HOME/pachuli/config), INI-Format, Abschnitt
    [pachuli]. CLI-Argumente haben immer Vorrang vor der Konfigdatei,
    die Konfigdatei wiederum vor den eingebauten Standardwerten.

    Beispiel-Inhalt:

        [pachuli]
        noconfirm = false
        quiet = false
        builddir = ~/.cache/pachuli/builds
    """
    cfg: dict = {}
    if not CONFIG_PATH.is_file():
        return cfg
    parser = configparser.ConfigParser()
    try:
        parser.read(CONFIG_PATH)
    except configparser.Error as exc:
        print(f"{Colors.YELLOW}warning:{Colors.RESET} Konfigurationsdatei "
              f"{CONFIG_PATH} fehlerhaft, wird ignoriert: {exc}", file=sys.stderr)
        return cfg
    if "pachuli" not in parser:
        return cfg
    section = parser["pachuli"]
    for key in ("auronly", "noconfirm", "noview", "gui", "debug", "quiet", "devel", "cleanbuild", "session"):
        if key in section:
            try:
                cfg[key] = section.getboolean(key)
            except ValueError:
                print(f"{Colors.YELLOW}warning:{Colors.RESET} ungültiger Wert für "
                      f"'{key}' in {CONFIG_PATH}, wird ignoriert", file=sys.stderr)
    if "builddir" in section:
        cfg["builddir"] = Path(section["builddir"]).expanduser()
    return cfg


@dataclass
class Options:
    auronly: bool = False
    noconfirm: bool = False
    noview: bool = True
    gui: bool = False
    debug: bool = False
    quiet: bool = False
    devel: bool = False
    cleanbuild: bool = False
    # Mit -g/--gui: EINE Authentifizierung pro Lauf (Rechte-Sitzung, siehe
    # unten). --no-session schaltet das ab (dann pkexec pro Befehl).
    session: bool = True
    builddir: Path = field(default_factory=lambda: DEFAULT_BUILD_DIR)
    refresh: int = 0  # 0 = kein Sync (-Su), 1 = -Sy, 2+ = -Syy (erzwungen)

    def sync_flags(self, upgrade: bool) -> str | None:
        """Baut die pacman-Sync/Upgrade-Flags passend zum angegebenen
        y-Level (siehe `refresh`), pacman-treu:
          refresh=0            -> kein automatischer Datenbank-Sync
          refresh=1 (-Sy)      -> normaler Sync (nur falls veraltet)
          refresh>=2 (-Syy)    -> erzwungener Sync, auch wenn aktuell
        `upgrade=True` hängt zusätzlich 'u' an. Gibt None zurück, wenn
        weder Sync noch Upgrade nötig ist (nichts zu tun)."""
        flags = "-S"
        if self.refresh >= 2:
            flags += "yy"
        elif self.refresh == 1:
            flags += "y"
        if upgrade:
            flags += "u"
        return None if flags == "-S" else flags


# --------------------------------------------------------------------------
# Privilegien-Eskalation
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Rechte-Sitzung: EINE Authentifizierung pro Lauf (nur mit -g/--gui)
# --------------------------------------------------------------------------
#
# Problem: Bei einem AUR-Update gab es viele Passwortabfragen. Jeder
# `pkexec`-Aufruf ist ein eigener Polkit-Vorgang, und Polkits "Merken"
# (auth_admin_keep) gilt nur pro aufrufendem PROZESS und nur ein paar
# Minuten. pachuli selbst, jeder einzelne makepkg-Lauf (installiert fehlende
# Abhängigkeiten über PACMAN_AUTH und räumt sie mit -r wieder weg) und jeder
# `pacman -U` waren dadurch jeweils eigene Prozesse - und lange Builds
# lassen die paar Minuten ohnehin verstreichen.
#
# Lösung: pachuli startet beim ersten Bedarf EINEN kleinen Root-Helfer
# (`pkexec python3 pachuli --session-helper ...`, also genau eine Abfrage).
# Alle weiteren Root-Befehle dieses Laufs - die eigenen von pachuli UND die
# von makepkg (über ein temporäres makepkg.conf mit PACMAN_AUTH) - gehen über
# einen Unix-Socket an diesen Helfer. Terminal (stdin/stdout/stderr) wird
# per SCM_RIGHTS durchgereicht, Rückfragen und Fortschrittsanzeige von
# pacman funktionieren also unverändert.
#
# Sicherheit (der Helfer läuft als root, daher bewusst eng):
#   - Der lauschende Socket wird vom Nutzer in einem 0700-Verzeichnis
#     angelegt und dem Helfer als stdin vererbt; der Helfer legt selbst
#     nichts im Dateisystem an.
#   - Verbindungen werden nur akzeptiert, wenn UID und Prozess-Abstammung
#     (SO_PEERCRED + /proc) stimmen: pachuli selbst bzw. dessen direkte
#     Kinder dürfen `pacman` (beliebige Argumente) und `rm -rf` auf
#     verwaiste download-*-Verzeichnisse im pacman-Cache. Ein Aufruf aus
#     makepkg heraus darf NUR Abhängigkeiten installieren/entfernen
#     (`pacman -S/-R` mit gültigen Paketnamen) - nie `pacman -U` auf
#     beliebige Dateien. Damit kann ein PKGBUILD (build() & Co. laufen als
#     Nachfahre von makepkg) die Sitzung nicht für Root-Rechte missbrauchen.
#   - Abgelehnte Anfragen fallen auf den klassischen, sichtbaren
#     pkexec-Dialog zurück - nie still auf "erlaubt".
#   - Der Helfer beendet sich, sobald pachuli endet (Prozess-Startzeit wird
#     geprüft) und läuft nur, wenn pachuli root gehört und nicht
#     schreibbar ist (sonst würde pkexec Nutzercode als root starten).

SESSION_ENV = "PACHULI_SESSION_SOCK"
_SESSION_BIN_DIR = "/usr/bin"
_SESSION_PATH = "/usr/local/sbin:/usr/local/bin:/usr/bin"
_SESSION_ENV_PASSTHROUGH = (
    "LANG", "LANGUAGE", "LC_ALL", "LC_MESSAGES", "LC_CTYPE", "LC_TIME",
    "LC_NUMERIC", "LC_COLLATE", "TERM", "COLORTERM", "NO_COLOR",
    "http_proxy", "https_proxy", "ftp_proxy", "no_proxy", "all_proxy",
    "HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY",
)
_SESSION_PKG_RE = re.compile(
    r"^(?:[A-Za-z0-9._+-]+/)?[A-Za-z0-9@._+-]+(?:(?:<=|>=|=|<|>)[A-Za-z0-9:._+~-]+)?$"
)
_SESSION_OP_RE = re.compile(r"^-(?:S|R[ns]{0,2})$")
_SESSION_LONG_OPTS = {"--asdeps", "--asexplicit", "--needed", "--noconfirm", "--noprogressbar"}
_SESSION_COLOR = {"auto", "always", "never"}


class _SessionDenied(Exception):
    """Die Rechte-Sitzung hat den Befehl nicht ausgeführt (abgelehnt oder
    nicht erreichbar) - der Aufrufer nimmt den klassischen pkexec-Weg."""


# -- /proc-Helfer ----------------------------------------------------------

def _proc_stat_fields(pid: int) -> list[str] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = raw.rpartition(")")[2].split()   # ab Feld 3 (state)
    return fields if len(fields) > 19 else None


def _proc_ppid(pid: int) -> int | None:
    f = _proc_stat_fields(pid)
    return int(f[1]) if f else None


def _proc_starttime(pid: int) -> int | None:
    f = _proc_stat_fields(pid)
    return int(f[19]) if f else None


def _proc_cmdline(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode(errors="replace") for a in raw.split(b"\0") if a]


# -- Helfer-Seite (läuft als root) --------------------------------------

def _session_peer_kind(pid: int, owner_pid: int) -> str | None:
    """'owner' = pachuli selbst, 'direct' = direktes Kind von pachuli,
    'makepkg' = Kind des makepkg-Hauptprozesses (der wiederum direkt von
    pachuli gestartet wurde), sonst None. Prozesse in build()/package()
    eines PKGBUILD sind Enkel von makepkg und werden hier nicht erkannt;
    Befehle aus dem Top-Level-Code eines PKGBUILD sind 'makepkg' und
    damit auf Abhängigkeits-Befehle beschränkt."""
    if pid == owner_pid:
        return "owner"
    parent = _proc_ppid(pid)
    if parent is None:
        return None
    if parent == owner_pid:
        return "direct"
    if _proc_ppid(parent) == owner_pid:
        if any(os.path.basename(a) == "makepkg" for a in _proc_cmdline(parent)[:3]):
            return "makepkg"
    return None


def _session_cache_dirs() -> list[str]:
    try:
        out = subprocess.run(
            [f"{_SESSION_BIN_DIR}/pacman-conf", "CacheDir"],
            capture_output=True, text=True, timeout=5,
        ).stdout
        dirs = [os.path.realpath(l.strip()) for l in out.splitlines() if l.strip()]
        if dirs:
            return dirs
    except (OSError, subprocess.SubprocessError):
        pass
    return ["/var/cache/pacman/pkg"]


def _session_validate_dep_cmd(args: list[str]) -> str | None:
    """Erlaubt aus makepkg heraus nur Abhängigkeits-Installation/-Entfernung."""
    ops = 0
    names: list[str] = []
    after_sep = False
    i = 0
    while i < len(args):
        a = args[i]
        if after_sep or not a.startswith("-"):
            names.append(a)
        elif a == "--":
            after_sep = True
        elif _SESSION_OP_RE.match(a):
            ops += 1
        elif a in _SESSION_LONG_OPTS:
            pass
        elif a == "--color":
            i += 1
            if i >= len(args) or args[i] not in _SESSION_COLOR:
                return "ungültiger Wert für --color"
        elif a.startswith("--color=") and a[len("--color="):] in _SESSION_COLOR:
            pass
        else:
            return f"Option '{a}' ist für Aufrufe aus makepkg nicht erlaubt"
        i += 1
    if ops != 1:
        return "aus makepkg nur genau eine Operation (-S/-R) erlaubt"
    if not names:
        return "keine Paketnamen angegeben"
    for n in names:
        if not _SESSION_PKG_RE.match(n):
            return f"Paketname '{n}' ist für Aufrufe aus makepkg nicht erlaubt"
    return None


def _session_validate(argv, kind: str) -> str | None:
    """None = erlaubt, sonst der Ablehnungsgrund."""
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(a, str) and "\0" not in a for a in argv)):
        return "leere oder ungültige Anfrage"
    tool = os.path.basename(argv[0])
    args = argv[1:]
    trusted = kind in ("owner", "direct")
    if tool == "pacman":
        return None if trusted else _session_validate_dep_cmd(args)
    if tool == "rm" and trusted:
        if len(args) < 2 or args[0] != "-rf":
            return "rm nur als 'rm -rf <Pfade>' erlaubt"
        dirs = _session_cache_dirs()
        for p in args[1:]:
            ap = os.path.abspath(p)
            if (os.path.islink(ap) or os.path.dirname(ap) not in dirs
                    or not os.path.basename(ap).startswith("download-")):
                return "rm nur für download-*-Reste im pacman-Cache erlaubt"
        return None
    return f"'{tool}' ist in der Rechte-Sitzung nicht erlaubt"


def _session_send(conn: socket.socket, obj: dict) -> None:
    try:
        conn.sendall(json.dumps(obj).encode() + b"\n")
    except OSError:
        pass


def _session_recv_request(conn: socket.socket) -> tuple[dict, list[int]]:
    """Liest eine Anfrage (4-Byte-Länge + JSON) samt mitgeschickter
    Datei-Deskriptoren (stdin/stdout/stderr des Aufrufers)."""
    fds: list[int] = []
    data, ancdata, _flags, _addr = conn.recvmsg(
        65536, socket.CMSG_SPACE(3 * struct.calcsize("i")), socket.MSG_CMSG_CLOEXEC)
    for level, typ, payload in ancdata:
        if level == socket.SOL_SOCKET and typ == socket.SCM_RIGHTS:
            arr = array.array("i")
            arr.frombytes(payload[:len(payload) - (len(payload) % arr.itemsize)])
            fds.extend(arr)
    try:
        if len(data) < 4:
            raise ValueError("Anfrage zu kurz")
        (length,) = struct.unpack(">I", data[:4])
        if length > (1 << 22):
            raise ValueError("Anfrage zu gross")
        buf = data[4:]
        while len(buf) < length:
            chunk = conn.recv(65536)
            if not chunk:
                raise ValueError("Verbindung vorzeitig beendet")
            buf += chunk
        req = json.loads(buf[:length].decode())
        if not isinstance(req, dict):
            raise ValueError("Anfrage ist kein Objekt")
    except (ValueError, UnicodeDecodeError):
        for fd in fds:
            os.close(fd)
        raise
    return req, fds


def _session_terminate(child: subprocess.Popen) -> None:
    """Beendet einen laufenden Befehl, dessen Auftraggeber verschwunden ist
    (erst SIGINT wie Strg+C, dann SIGTERM, zuletzt SIGKILL)."""
    for sig, wait in ((signal.SIGINT, 5), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        try:
            os.killpg(child.pid, sig)
        except OSError:
            return
        try:
            child.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _session_serve(conn: socket.socket, owner_pid: int, uid: int,
                   stop: threading.Event) -> None:
    fds: list[int] = []
    try:
        conn.settimeout(None)
        pid, peer_uid, _gid = struct.unpack(
            "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        try:
            req, fds = _session_recv_request(conn)
        except (ValueError, OSError):
            return
        kind = _session_peer_kind(pid, owner_pid) if peer_uid == uid else None
        if kind is None:
            _session_send(conn, {"denied": "Aufrufer nicht berechtigt"})
            return
        op = req.get("op")
        if op == "ping":
            _session_send(conn, {"ok": True})
            return
        if op == "quit":
            if kind == "owner":
                stop.set()
                _session_send(conn, {"ok": True})
            else:
                _session_send(conn, {"denied": "nur pachuli selbst darf beenden"})
            return
        if op != "run":
            _session_send(conn, {"denied": "unbekannte Operation"})
            return

        argv = req.get("argv")
        reason = _session_validate(argv, kind)
        if reason:
            _session_send(conn, {"denied": reason})
            return
        if len(fds) != 3:
            _session_send(conn, {"denied": "stdin/stdout/stderr fehlen"})
            return
        exe = os.path.join(_SESSION_BIN_DIR, os.path.basename(argv[0]))
        if not os.path.isfile(exe):
            _session_send(conn, {"denied": f"{exe} nicht gefunden"})
            return

        env = {"PATH": _SESSION_PATH, "HOME": "/root"}
        renv = req.get("env")
        if isinstance(renv, dict):
            for key in _SESSION_ENV_PASSTHROUGH:
                val = renv.get(key)
                if isinstance(val, str) and "\0" not in val:
                    env[key] = val
        cwd = req.get("cwd")
        if not (isinstance(cwd, str) and os.path.isdir(cwd)):
            cwd = "/"

        try:
            # Eigene Sitzung: kein SIGTTIN/SIGTSTP durch das Terminal, und
            # Strg+C trifft nur pachuli (das den Abbruch dann weitergibt).
            child = subprocess.Popen(
                [exe, *argv[1:]], stdin=fds[0], stdout=fds[1], stderr=fds[2],
                cwd=cwd, env=env, start_new_session=True, close_fds=True,
            )
        except OSError as exc:
            _session_send(conn, {"denied": f"Start fehlgeschlagen: {exc}"})
            return
        finally:
            for fd in fds:
                os.close(fd)
            fds = []

        rc = None
        while True:
            rc = child.poll()
            if rc is not None:
                break
            try:
                readable, _, _ = select.select([conn], [], [], 0.2)
            except (OSError, ValueError):
                readable = [conn]
            # Lesbar = Auftraggeber hat die Verbindung geschlossen (pachuli
            # beendet/abgebrochen): laufenden Befehl sauber beenden.
            if readable or stop.is_set():
                _session_terminate(child)
                return
        _session_send(conn, {"rc": rc if rc >= 0 else 128 - rc})
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            conn.close()
        except OSError:
            pass


def _session_helper_main(argv: list[str]) -> int:
    """Einstieg des Root-Helfers: pachuli --session-helper UID PID STARTZEIT
    (stdin = vom Nutzer angelegter, lauschender Unix-Socket)."""
    try:
        uid, owner_pid, owner_start = int(argv[0]), int(argv[1]), int(argv[2])
    except (IndexError, ValueError):
        return 2
    if os.geteuid() != 0 or uid == 0:
        return 2
    os.umask(0o077)
    stop = threading.Event()
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        listener = socket.socket(fileno=os.dup(0))
    except OSError:
        return 2
    listener.settimeout(0.5)
    threads: list[threading.Thread] = []
    while not stop.is_set():
        if _proc_starttime(owner_pid) != owner_start:
            break   # pachuli ist beendet
        try:
            conn, _ = listener.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        t = threading.Thread(target=_session_serve, args=(conn, owner_pid, uid, stop),
                             daemon=True)
        t.start()
        threads = [x for x in threads if x.is_alive()] + [t]
    stop.set()
    for t in threads:
        t.join(timeout=20)
    return 0


# -- Client-Seite (läuft als Nutzer) ------------------------------------

def _session_run(argv: list[str], sock_path: str) -> int:
    """Führt argv über die Rechte-Sitzung aus; gibt den Exit-Code zurück.
    Wirft _SessionDenied, wenn der Befehl NICHT ausgeführt wurde."""
    std_fds = []
    opened = []
    for fd in (0, 1, 2):
        try:
            os.fstat(fd)
            std_fds.append(fd)
        except OSError:
            nul = os.open(os.devnull, os.O_RDWR)
            opened.append(nul)
            std_fds.append(nul)
    payload = json.dumps({
        "op": "run", "argv": argv, "cwd": os.getcwd(),
        "env": {k: os.environ[k] for k in _SESSION_ENV_PASSTHROUGH if k in os.environ},
    }).encode()
    data = struct.pack(">I", len(payload)) + payload
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            conn.connect(sock_path)
            sent = conn.sendmsg(
                [data],
                [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", std_fds))],
            )
            if sent < len(data):
                conn.sendall(data[sent:])
        except OSError as exc:
            raise _SessionDenied(f"Helfer nicht erreichbar: {exc}")
        buf = b""
        while b"\n" not in buf:
            try:
                chunk = conn.recv(4096)
            except OSError:
                chunk = b""
            if not chunk:
                if not buf:
                    return 1   # Helfer während des Befehls verschwunden
                break
            buf += chunk
        try:
            resp = json.loads(buf.split(b"\n", 1)[0].decode())
        except ValueError:
            raise _SessionDenied("ungültige Antwort des Helfers")
        if "denied" in resp:
            raise _SessionDenied(str(resp["denied"]))
        rc = resp.get("rc")
        return rc if isinstance(rc, int) else 1
    finally:
        conn.close()
        for fd in opened:
            os.close(fd)


def _session_client_main(argv: list[str]) -> int:
    """pachuli --session-run <befehl ...>: dient makepkg als PACMAN_AUTH."""
    cmd = argv[1:] if argv and argv[0] == "--" else argv
    if not cmd:
        return 2
    sock = os.environ.get(SESSION_ENV)
    if sock:
        try:
            return _session_run(cmd, sock)
        except _SessionDenied as exc:
            print(f"pachuli: Rechte-Sitzung lehnt den Befehl ab ({exc}) - "
                  f"verwende pkexec", file=sys.stderr)
    exe = cmd[0] if os.path.isabs(cmd[0]) else (shutil.which(cmd[0]) or cmd[0])
    os.execvp("pkexec", ["pkexec", exe, *cmd[1:]])
    return 127


class _PrivSession:
    """Verwaltet den Root-Helfer eines pachuli-Laufs (siehe Kommentar oben)."""

    def __init__(self) -> None:
        self.state = "idle"   # idle | active | denied | unavailable
        self.dir: str | None = None
        self.sock_path: str | None = None
        self.makepkg_conf: str | None = None
        self.proc: subprocess.Popen | None = None

    @staticmethod
    def _root_owned(path: str) -> bool:
        for p in (path, os.path.dirname(path)):
            try:
                st = os.stat(p)
            except OSError:
                return False
            if st.st_uid != 0 or (st.st_mode & 0o022):
                return False
        return True

    def _fail(self, state: str, why: str, opts: "Options") -> str:
        self.state = state
        if opts.debug or state == "unavailable":
            msg(f"Rechte-Sitzung nicht verfügbar ({why}) - pkexec wird pro Befehl "
                f"verwendet", Colors.YELLOW, opts.quiet and not opts.debug)
        self._cleanup()
        return state

    def _helper_gone(self, opts: "Options", why: str) -> str:
        """Der Helfer ist nicht (mehr) erreichbar: Exit-Code von pkexec
        entscheidet, ob der Nutzer den Dialog abgebrochen/verweigert hat
        (126/127 -> 'denied', KEIN zweiter Dialog) oder etwas anderes
        schiefging ('unavailable' -> klassisch pkexec pro Befehl)."""
        rc = None
        if self.proc is not None:
            try:
                rc = self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if rc in (126, 127):
            print(f"{Colors.RED}error:{Colors.RESET} Authentifizierung abgebrochen "
                  f"oder verweigert", file=sys.stderr)
            return self._fail("denied", "abgebrochen", opts)
        return self._fail("unavailable",
                          why if rc is None else f"Helfer endete mit Code {rc}", opts)

    def start(self, opts: "Options") -> str:
        if self.state != "idle":
            return self.state
        pkexec = shutil.which("pkexec")
        script = os.path.realpath(__file__)
        # Fester Pfad statt versionierter Binärdatei (/usr/bin/python3.12):
        # nur so greift die Polkit-Aktion mit der freundlichen Meldung.
        python = "/usr/bin/python3" if os.access("/usr/bin/python3", os.X_OK) \
            else os.path.realpath(sys.executable)
        if not pkexec:
            return self._fail("unavailable", "pkexec fehlt", opts)
        if not self._root_owned(script):
            return self._fail("unavailable", f"{script} gehört nicht root", opts)
        start = _proc_starttime(os.getpid())
        if start is None:
            return self._fail("unavailable", "/proc nicht lesbar", opts)

        base = os.environ.get("XDG_RUNTIME_DIR", "")
        if not (base and os.path.isdir(base) and os.access(base, os.W_OK)):
            base = tempfile.gettempdir()
        try:
            self.dir = tempfile.mkdtemp(prefix="pachuli-session-", dir=base)
            self.sock_path = os.path.join(self.dir, "helper.sock")
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(self.sock_path)
            os.chmod(self.sock_path, 0o600)
            listener.listen(16)
        except OSError as exc:
            return self._fail("unavailable", str(exc), opts)

        msg("Authentifizierung für diesen Lauf (einmalig)...", Colors.BLUE, opts.quiet)
        try:
            self.proc = subprocess.Popen(
                [pkexec, python, script, "--session-helper",
                 str(os.getuid()), str(os.getpid()), str(start)],
                stdin=listener.fileno(), stdout=subprocess.DEVNULL,
            )
        except OSError as exc:
            listener.close()
            return self._fail("unavailable", str(exc), opts)
        listener.close()   # der Helfer hält seine eigene Kopie

        # Auf "bereit" warten: der Helfer antwortet erst nach erfolgreicher
        # Authentifizierung. Beendet sich pkexec vorher, wurde abgebrochen.
        ping = json.dumps({"op": "ping"}).encode()
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            conn.connect(self.sock_path)
            conn.sendall(struct.pack(">I", len(ping)) + ping)
            deadline = time.monotonic() + 900
            while True:
                if self.proc.poll() is not None:
                    return self._helper_gone(opts, "Helfer vorzeitig beendet")
                readable, _, _ = select.select([conn], [], [], 0.3)
                if readable:
                    try:
                        reply = conn.recv(4096)
                    except OSError:
                        reply = b""   # Helfer (pkexec) ist weg: Abbruch/Fehler
                    if b'"ok"' in reply:
                        break
                    return self._helper_gone(opts, "keine gültige Antwort des Helfers")
                if time.monotonic() > deadline:
                    return self._fail("unavailable", "Zeitüberschreitung", opts)
        except KeyboardInterrupt:
            self._cleanup()
            raise
        except OSError as exc:
            return self._helper_gone(opts, str(exc))
        finally:
            conn.close()

        # makepkg: PACMAN_AUTH über die Sitzung statt sudo/pkexec pro Aufruf.
        try:
            conf = os.path.join(self.dir, "makepkg.conf")
            with open(conf, "w", encoding="utf-8") as fh:
                fh.write("# von pachuli erzeugt: PACMAN_AUTH über die Rechte-Sitzung\n")
                fh.write("source /etc/makepkg.conf\n")
                fh.write(f"PACMAN_AUTH=({shlex.quote(python)} {shlex.quote(script)} "
                         f"--session-run)\n")
            self.makepkg_conf = conf
        except OSError:
            self.makepkg_conf = None

        os.environ[SESSION_ENV] = self.sock_path
        self.state = "active"
        atexit.register(self.close)
        if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:
            # damit atexit (Helfer beenden, Verzeichnis löschen) auch bei
            # SIGTERM (z.B. Terminal geschlossen) läuft
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        return self.state

    def _cleanup(self) -> None:
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir = self.sock_path = self.makepkg_conf = None
        os.environ.pop(SESSION_ENV, None)

    def close(self) -> None:
        if self.state == "active" and self.sock_path:
            quit_msg = json.dumps({"op": "quit"}).encode()
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                conn.settimeout(3)
                conn.connect(self.sock_path)
                conn.sendall(struct.pack(">I", len(quit_msg)) + quit_msg)
                conn.recv(256)
            except OSError:
                pass
            finally:
                conn.close()
            if self.proc is not None:
                try:
                    self.proc.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    pass   # beendet sich ohnehin, sobald pachuli weg ist
        self.state = "idle" if self.state == "active" else self.state
        self._cleanup()


_SESSION = _PrivSession()


def session_wanted(opts: "Options") -> bool:
    return bool(opts.gui and opts.session and shutil.which("pkexec"))


def escalate(cmd: list[str], opts: Options) -> subprocess.CompletedProcess:
    """Führt cmd mit erhöhten Rechten aus (pkexec/sudo/doas/su als Fallback).
    Mit --gui läuft alles über die Rechte-Sitzung (eine einzige
    Authentifizierung pro Lauf), siehe oben."""
    if session_wanted(opts):
        state = _SESSION.start(opts)
        if state == "denied":
            return subprocess.CompletedProcess(cmd, 126)
        if state == "active" and _SESSION.sock_path:
            try:
                return subprocess.CompletedProcess(cmd, _session_run(cmd, _SESSION.sock_path))
            except _SessionDenied as exc:
                if opts.debug:
                    print(f"# debug: Rechte-Sitzung lehnt ab ({exc}), nutze pkexec",
                          file=sys.stderr)
    if opts.gui and shutil.which("pkexec"):
        full_cmd = ["pkexec", *cmd]
    elif shutil.which("sudo"):
        full_cmd = ["sudo", *cmd]
    elif shutil.which("doas"):
        full_cmd = ["doas", *cmd]
    else:
        full_cmd = ["su", "-c", shlex.join(cmd)]
    return subprocess.run(full_cmd)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    if kwargs.pop("capture", False):
        return subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    return subprocess.run(cmd, **kwargs)


def _pacman_cache_dirs() -> list[Path]:
    """Pacmans Paket-Cache-Verzeichnis(se), via `pacman-conf CacheDir`
    ermittelt (respektiert mehrere/angepasste CacheDir-Einträge in
    pacman.conf); fällt bei fehlendem/leerem pacman-conf auf den
    Standardpfad zurück."""
    try:
        result = subprocess.run(
            ["pacman-conf", "CacheDir"], capture_output=True, text=True, timeout=5,
        )
        dirs = [Path(line.strip()) for line in result.stdout.splitlines() if line.strip()]
        if dirs:
            return dirs
    except (OSError, subprocess.SubprocessError):
        pass
    return [Path("/var/cache/pacman/pkg/")]


def _clean_stale_download_dirs(opts: Options) -> None:
    """Pacmans sandboxter Downloader (DownloadUser) legt während eines
    laufenden Downloads ein leeres Platzhalter-Verzeichnis
    "download-XXXXXX" im Cache an; wird der Download unterbrochen
    (Absturz, Netzwerkfehler, gekillter Prozess), bleibt dieses leere
    Verzeichnis zurück. `pacman -Sc`/`-Scc` versucht danach, jeden
    dieser Reste als reguläre Datei zu öffnen und scheitert mit
    "could not open file ...: Error reading fd N" - harmlos, aber
    störend, und pacman räumt sie von sich aus nie auf. Vor dem
    eigentlichen -Sc/-Scc hier entfernen, damit der Aufruf sauber
    durchläuft."""
    stale = []
    for cache_dir in _pacman_cache_dirs():
        try:
            stale += [d for d in cache_dir.iterdir()
                      if d.is_dir() and d.name.startswith("download-")]
        except OSError:
            continue
    if not stale:
        return
    result = escalate(["rm", "-rf", *[str(d) for d in stale]], opts)
    if result.returncode == 0:
        msg(
            f"{len(stale)} verwaiste(s) Download-Platzhalter-Verzeichnis(se) "
            "aus dem Cache entfernt (unterbrochene Downloads)",
            Colors.BLUE, opts.quiet,
        )


# --------------------------------------------------------------------------
# AUR RPC Client
# --------------------------------------------------------------------------

class AurClient:
    """Kleiner Client für die AUR RPC v5 API (ersetzt die curl-Aufrufe)."""

    def __init__(self, base_url: str = AUR_ADDR, timeout: int = HTTP_TIMEOUT):
        self.base_url = base_url
        self.timeout = timeout
        self._base_cache: dict[str, str] = {}

    def _get_json(self, path: str) -> dict | None:
        url = f"{self.base_url}{path}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pachuli-python"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None

    def search(self, query: str) -> list[dict]:
        data = self._get_json(f"/rpc/v5/search/{urllib.parse.quote(query)}")
        if not data or data.get("resultcount", 0) == 0:
            return []
        return data.get("results", [])

    def info(self, packages: list[str]) -> list[dict]:
        if not packages:
            return []
        qs = "&".join(f"arg[]={urllib.parse.quote(p)}" for p in packages)
        data = self._get_json(f"/rpc/v5/info?{qs}")
        if not data:
            return []
        return data.get("results", [])

    def exists(self, package: str) -> bool:
        data = self._get_json(f"/rpc/v5/info?arg[]={urllib.parse.quote(package)}")
        return bool(data and data.get("resultcount", 0) > 0)

    def package_base(self, package: str) -> str:
        """Name des AUR-Git-Repos (pkgbase), aus dem `package` gebaut wird.

        Split-Pakete (z.B. shelly-bin + shelly-flatpak-backend-bin) werden
        aus EINEM Repo gebaut, das nur nach der Paketbasis heisst. Fragt man
        das AUR nach dem Repo eines der anderen Paketnamen, liefert es ein
        leeres Repo statt eines Fehlers. Ist die Basis nicht ermittelbar
        (offline, API-Fehler), wird der Paketname selbst zurückgegeben."""
        if package in self._base_cache:
            return self._base_cache[package]
        base = package
        for entry in self.info([package]):
            if entry.get("Name") == package and entry.get("PackageBase"):
                base = entry["PackageBase"]
                break
        self._base_cache[package] = base
        return base


# --------------------------------------------------------------------------
# vercmp (nutzt das echte pacman-Werkzeug, sofern verfügbar)
# --------------------------------------------------------------------------

def vercmp(v1: str, v2: str) -> int:
    """Vergleicht zwei Paketversionen wie `vercmp`. Fällt auf eine simple
    Näherung zurück, falls das Systemwerkzeug fehlt."""
    if shutil.which("vercmp"):
        result = subprocess.run(["vercmp", v1, v2], capture_output=True, text=True)
        try:
            return int(result.stdout.strip())
        except ValueError:
            pass
    # einfacher Fallback: Token-weiser Vergleich
    def tokens(v: str) -> list:
        return re.findall(r"\d+|[A-Za-z]+", v)

    t1, t2 = tokens(v1), tokens(v2)
    for a, b in zip(t1, t2):
        if a.isdigit() and b.isdigit():
            a, b = int(a), int(b)
        if a != b:
            return -1 if a < b else 1
    return (len(t1) > len(t2)) - (len(t1) < len(t2))


def search_sync_repos(query: str) -> list[dict]:
    """Durchsucht alle in pacman.conf aktivierten Sync-Repos (core, extra,
    multilib, ggf. eigene/Drittanbieter-Repos) mittels `pacman -Ss`.

    Gibt eine Liste von Dicts im selben Format wie AurClient.search()
    zurück (Name, Version, Description, Repository), damit beide
    Quellen einheitlich verarbeitet werden können."""
    result = subprocess.run(
        ["pacman", "-Ss", query], capture_output=True, text=True
    )
    if result.returncode != 0 or not result.stdout:
        return []

    entries: list[dict] = []
    lines = result.stdout.splitlines()
    i = 0
    header_re = re.compile(r"^([^/\s]+)/(\S+)\s+(\S+)")
    while i < len(lines):
        m = header_re.match(lines[i])
        if m:
            repo, name, version = m.group(1), m.group(2), m.group(3)
            desc = ""
            if i + 1 < len(lines) and lines[i + 1].startswith(("    ", "\t")):
                desc = lines[i + 1].strip()
                i += 1
            entries.append({
                "Name": name,
                "Version": version,
                "Description": desc,
                "Repository": repo,
                "Popularity": 0.0,
                "OutOfDate": None,
            })
        i += 1
    return entries


# --------------------------------------------------------------------------
# Paket-Klassifizierung (Repo vs. AUR)
# --------------------------------------------------------------------------

def classify_packages(names: list[str]) -> tuple[list[str], list[str]]:
    """Sortiert Paketnamen in (Repo-Pakete, AUR-Kandidaten).

    Nutzt `pacman -Si <name>` (exakte Sync-DB-Abfrage nach Paketname) statt
    einer `-Ss`-Regex-Suche: Letztere matcht auch gegen Beschreibungstexte
    und liefert bei verankerten Mustern wie "^pikaur$" unter Umständen
    trotzdem "pikaur-git" zurück, was zu Fehlklassifizierungen führt.

    Fragt alle Namen in EINEM `pacman -Si`-Aufruf ab statt pro Paket
    einen eigenen Subprozess zu starten - deutlich schneller bei
    mehreren Paketen. `pacman -Si` gibt einen Exit-Code != 0 zurück,
    sobald auch nur ein Name unbekannt ist, druckt aber trotzdem für
    alle bekannten Namen einen Info-Block auf stdout - deshalb wird
    hier über den Namen im Info-Block ausgewertet statt über den
    Returncode."""
    if not names:
        return [], []
    result = subprocess.run(
        ["pacman", "-Si", *names],
        capture_output=True, text=True,
    )
    found = set(re.findall(r"^Name\s*:\s*(\S+)", result.stdout, re.MULTILINE))
    repo_pkgs = [n for n in names if n in found]
    aur_pkgs = [n for n in names if n not in found]
    return repo_pkgs, aur_pkgs


def installed_foreign_packages() -> list[str]:
    """Entspricht `pacman -Qqm` (alle nicht in Repos befindlichen, also
    vermutlich AUR-Pakete)."""
    result = subprocess.run(["pacman", "-Qqm"], capture_output=True, text=True)
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def installed_versions_all() -> dict[str, str]:
    """Alle lokal installierten Pakete mit Version (entspricht `pacman -Q`
    ohne Argumente), unabhängig davon ob Repo- oder Fremd-/AUR-Paket.
    Wird für die 'installiert'-Markierung in den Suchergebnissen genutzt."""
    result = subprocess.run(["pacman", "-Q"], capture_output=True, text=True)
    if result.returncode != 0:
        return {}
    versions: dict[str, str] = {}
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2:
            versions[parts[0]] = parts[1]
    return versions


# --------------------------------------------------------------------------
# Kernoperationen
# --------------------------------------------------------------------------

def rank_results(results: list[dict], query: str) -> list[dict]:
    """Sortiert AUR-Suchergebnisse nach Relevanz zur Suchanfrage.

    Reihenfolge:
      0 = Name entspricht exakt der Anfrage (z.B. "pikaur" -> "pikaur")
      1 = Name beginnt mit der Anfrage (z.B. "pikaur-git")
      2 = Anfrage kommt irgendwo im Namen vor
      3 = Anfrage kommt nur in der Beschreibung vor
      4 = alles andere (z.B. Treffer nur wegen Provides o.ä.)
    Innerhalb einer Gruppe wird nach Popularität absteigend sortiert."""
    q = query.strip().lower()

    def rank(entry: dict) -> tuple[int, float]:
        name = (entry.get("Name") or "").lower()
        desc = (entry.get("Description") or "").lower()
        popularity = entry.get("Popularity") or 0.0
        if name == q:
            group = 0
        elif name.startswith(q):
            group = 1
        elif q in name:
            group = 2
        elif q in desc:
            group = 3
        else:
            group = 4
        return (group, -popularity)

    return sorted(results, key=rank)


def colorize_diff(diff_text: str) -> str:
    """Färbt ein unified-diff für die Terminalausgabe ein (grün=hinzugefügt,
    rot=entfernt, blau=Hunk-Header)."""
    lines = []
    for line in diff_text.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            lines.append(f"{Colors.GREEN}{line}{Colors.RESET}")
        elif line.startswith("-") and not line.startswith("---"):
            lines.append(f"{Colors.RED}{line}{Colors.RESET}")
        elif line.startswith("@@"):
            lines.append(f"{Colors.BRIGHT_BLUE}{line}{Colors.RESET}")
        else:
            lines.append(line)
    return "\n".join(lines)


DEVEL_SUFFIXES = ("-git", "-svn", "-hg", "-bzr", "-cvs", "-darcs")


def is_devel_package(name: str) -> bool:
    """Erkennt VCS-/Devel-Pakete (z.B. "pikaur-git") an ihrem Namenssuffix.
    Solche Pakete haben oft über lange Zeit dieselbe Versionsnummer im
    AUR-Metadatenindex, obwohl der Upstream-Quellcode sich längst
    weiterentwickelt hat - ein reiner Versionsvergleich erkennt hier
    keine Updates."""
    return name.lower().endswith(DEVEL_SUFFIXES)


LOG_PATH = Path(
    os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")
) / "pachuli" / "build-errors.log"


_DEP_RE = re.compile(r"^\s*([^<>=\s]+)\s*(<=|>=|=|<|>)?\s*(.*?)\s*$")


def parse_dep(dep: str) -> tuple[str, str, str]:
    """'foo>=1.2-1' -> ('foo', '>=', '1.2-1'); ohne Bedingung ('foo', '', '')."""
    m = _DEP_RE.match(dep)
    if not m:
        return dep.strip(), "", ""
    return m.group(1), m.group(2) or "", m.group(3) or ""


def dep_satisfied_by(op: str, wanted: str, have: str | None) -> bool:
    """Erfüllt die Version `have` die Bedingung `op wanted`? Ohne Bedingung
    genügt jedes Vorkommen; hat der Anbieter keine Version (Provides ohne
    '=x'), kann er eine versionierte Bedingung nicht erfüllen (pacman-Regel)."""
    if not op:
        return True
    if not have:
        return False
    c = vercmp(have, wanted)
    return {"=": c == 0, "<": c < 0, ">": c > 0, "<=": c <= 0, ">=": c >= 0}[op]


def log_failed_build(pkg: str, cmd: list[str]) -> None:
    """Hängt einen Eintrag über einen fehlgeschlagenen Build an
    ~/.local/state/pachuli/build-errors.log an (bzw. $XDG_STATE_HOME).
    Rein informativ für spätere Fehlersuche - Schreibfehler werden
    bewusst ignoriert, damit die Log-Funktion selbst nie einen sonst
    erfolgreichen/ordentlich abgebrochenen Lauf stören kann."""
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"[{timestamp}] Build fehlgeschlagen: {pkg} (Befehl: {shlex.join(cmd)})\n")
    except OSError:
        pass


# --------------------------------------------------------------------------
# Shell-Completion (bash/zsh/fish) - eingebettet, damit dieses eine
# Skript ohne Zusatzdateien alles Nötige mitbringt.
# --------------------------------------------------------------------------

BASH_COMPLETION = """\
# Bash-Completion für pachuli (pacman/yay-artige Syntax)
_pachuli() {
    local cur prev opts
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"

    opts="-S -Ss -Su -Syu -Syyu -Si -Sc -Scc -R -Rn -Rns -Q -Qu -Qi -Qii \\
          -Y -Yc \\
          -a --aur-only -v --view -N --noconfirm -g --gui \\
          -d --debug -q --quiet --devel --cleanbuild --no-session --builddir \\
          --version -h --help"

    case "$prev" in
        --builddir)
            COMPREPLY=( $(compgen -d -- "$cur") )
            return 0
            ;;
    esac

    if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
        return 0
    fi

    for w in "${COMP_WORDS[@]}"; do
        if [[ "$w" == -R* ]]; then
            COMPREPLY=( $(compgen -W "$(pacman -Qq 2>/dev/null)" -- "$cur") )
            return 0
        fi
    done
}

complete -F _pachuli pachuli
complete -F _pachuli pachuli.py
"""

ZSH_COMPLETION = """\
#compdef pachuli pachuli.py
_pachuli() {
    local -a opts
    opts=(
        '(-S)-S[Sync: Pakete suchen/installieren/aktualisieren/Info/Cache]'
        '(-R)-R[Remove: Pakete entfernen]'
        '(-Q)-Q[Query: mit u Updates, mit i/ii Paketinfo]'
        '(-Y)-Y[Yay-artig: mit c verwaiste Abhängigkeiten entfernen]'
        '(-a --aur-only)'{-a,--aur-only}'[Nur AUR-Pakete berücksichtigen]'
        '(-v --view)'{-v,--view}'[PKGBUILD zur Ansicht anzeigen]'
        '(-N --noconfirm)'{-N,--noconfirm}'[Keine Rückfragen stellen]'
        '(-g --gui)'{-g,--gui}'[pkexec statt sudo/doas nutzen]'
        '(-d --debug)'{-d,--debug}'[Debug-Ausgabe aktivieren]'
        '(-q --quiet)'{-q,--quiet}'[Statusmeldungen unterdrücken / bei -Qu nur Zahlen]'
        '--devel[Devel-/VCS-Pakete auf neue Commits prüfen (mit -Su)]'
        '--cleanbuild[Sauberen Build erzwingen (makepkg -C)]'
        '--no-session[Mit -g: pkexec pro Befehl statt gemeinsamer Rechte-Sitzung]'
        '--builddir[Build-Verzeichnis]:Verzeichnis:_directories'
        '--version[Version anzeigen]'
        '(- *)'{-h,--help}'[Hilfe anzeigen]'
        '*:Paket:->packages'
    )

    _arguments -s $opts

    case "$state" in
        packages)
            if [[ "${words[*]}" == *"-R"* ]]; then
                compadd -- $(pacman -Qq 2>/dev/null)
            fi
            ;;
    esac
}

_pachuli "$@"
"""

FISH_COMPLETION = """\
# Fish-Completion für pachuli (pacman/yay-artige Syntax)
complete -c pachuli -o S -d 'Sync: Pakete suchen/installieren/aktualisieren'
complete -c pachuli -o Ss -d 'AUR und Repos durchsuchen'
complete -c pachuli -o Su -d 'Auf Updates prüfen (ohne DB-Refresh)'
complete -c pachuli -o Syu -d 'Auf Updates prüfen (mit DB-Refresh)'
complete -c pachuli -o Syyu -d 'Auf Updates prüfen (DB-Refresh erzwungen)'
complete -c pachuli -o Si -d 'Sync-/AUR-Info zu Paketen anzeigen'
complete -c pachuli -o Sc -d 'Paket-Cache leeren (nicht mehr installierte Versionen)'
complete -c pachuli -o Scc -d 'Paket-Cache komplett leeren'
complete -c pachuli -o R -d 'Pakete entfernen'
complete -c pachuli -o Rns -d 'Pakete inkl. Konfigurationsdateien entfernen'
complete -c pachuli -o Q -d 'Query (u=Updates, i/ii=Paketinfo)'
complete -c pachuli -o Qu -d 'Anzahl/Liste verfügbarer Updates ausgeben'
complete -c pachuli -o Qi -d 'Detailinfos zu installierten Paketen'
complete -c pachuli -o Qii -d 'wie -Qi, zusätzlich Backup-Dateien'
complete -c pachuli -o Y -d 'Yay-artige Zusatzfunktionen'
complete -c pachuli -o Yc -d 'Verwaiste Abhängigkeiten entfernen'
complete -c pachuli -s a -l aur-only -d 'Nur AUR-Pakete berücksichtigen'
complete -c pachuli -s v -l view -d 'PKGBUILD zur Ansicht anzeigen'
complete -c pachuli -s N -l noconfirm -d 'Keine Rückfragen stellen'
complete -c pachuli -s g -l gui -d 'pkexec statt sudo/doas nutzen'
complete -c pachuli -s d -l debug -d 'Debug-Ausgabe aktivieren'
complete -c pachuli -s q -l quiet -d 'Statusmeldungen unterdrücken / bei -Qu nur Zahlen'
complete -c pachuli -l devel -d 'Devel-/VCS-Pakete auf neue Commits prüfen (mit -Su)'
complete -c pachuli -l cleanbuild -d 'Sauberen Build erzwingen (makepkg -C)'
complete -c pachuli -l no-session -d 'Mit -g: pkexec pro Befehl statt gemeinsamer Rechte-Sitzung'
complete -c pachuli -l builddir -d 'Build-Verzeichnis' -r -a '(__fish_complete_directories)'
complete -c pachuli -l version -d 'Version anzeigen'

complete -c pachuli -n '__fish_seen_argument -o R' -a '(pacman -Qq 2>/dev/null)'
"""


def _completion_targets() -> dict[str, tuple[list[Path], Path, str]]:
    """Für jede Shell: (Liste bekannter Orte, an denen eine Completion
    schon vorhanden sein könnte - system- oder nutzerweit -, Zielpfad
    für die automatische Installation, Dateiinhalt)."""
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    bash_user = xdg_data / "bash-completion" / "completions" / "pachuli"
    zsh_user = xdg_data / "zsh" / "site-functions" / "_pachuli"
    fish_user = xdg_config / "fish" / "completions" / "pachuli.fish"
    return {
        "bash": (
            [Path("/usr/share/bash-completion/completions/pachuli"),
             Path("/etc/bash_completion.d/pachuli"), bash_user],
            bash_user, BASH_COMPLETION,
        ),
        "zsh": (
            [Path("/usr/share/zsh/site-functions/_pachuli"), zsh_user],
            zsh_user, ZSH_COMPLETION,
        ),
        "fish": (
            [Path("/usr/share/fish/vendor_completions.d/pachuli.fish"), fish_user],
            fish_user, FISH_COMPLETION,
        ),
    }


def ensure_completions_installed(quiet: bool = False) -> None:
    """Prüft für bash/zsh/fish, ob bereits eine Completion-Datei für
    pachuli existiert (system- oder nutzerweit), und installiert sie
    andernfalls automatisch im Benutzerverzeichnis (kein root nötig,
    schreibt nur unter $XDG_DATA_HOME bzw. $XDG_CONFIG_HOME). Bereits
    vorhandene Dateien werden nie überschrieben. Schreibfehler (z.B.
    kein Speicherplatz, fehlende Rechte) werden pro Shell einzeln
    ignoriert, damit ein Problem bei einer Shell nicht den Rest oder
    den eigentlichen Programmlauf blockiert."""
    installed = []
    for shell, (known_paths, install_path, content) in _completion_targets().items():
        if any(p.is_file() for p in known_paths):
            continue
        try:
            install_path.parent.mkdir(parents=True, exist_ok=True)
            install_path.write_text(content, encoding="utf-8")
            installed.append(f"{shell} -> {install_path}")
        except OSError:
            continue
    if installed and not quiet:
        msg(
            "Shell-Completion automatisch installiert:\n    "
            + "\n    ".join(installed)
            + "\n  (neue Shell starten bzw. Konfiguration neu laden, damit sie wirkt)",
            Colors.BLUE, quiet,
        )


class Pachuli:
    def __init__(self, opts: Options):
        self.opts = opts
        self.aur = AurClient()
        self.opts.builddir.mkdir(parents=True, exist_ok=True)
        self._build_stack: list[str] = []  # geordnet, gegen Abhängigkeitszyklen
        # Paketbasen, die in DIESEM Lauf schon erfolgreich gebaut und
        # installiert wurden: Split-Pakete (mehrere pkgname aus einem
        # PKGBUILD) werden damit nur einmal gebaut, nicht pro Teilpaket.
        self._built_bases: set[str] = set()
        # Gebaute, aber noch nicht installierte Pakete (nur beim
        # Sammel-Update, siehe update()/_install_deferred()):
        # Einträge (Paketbasis, [Paketdateien], Build-Ordner).
        self._deferred: list[tuple[str, list[Path], Path]] = []

    def _ensure_privileges(self) -> bool:
        """Startet (falls nötig) die Rechte-Sitzung - die EINE Passwort-/
        Polkit-Abfrage dieses Laufs. False nur, wenn die Authentifizierung
        abgebrochen oder verweigert wurde; ist keine Sitzung möglich
        (kein --gui, kein pkexec, ...), gilt der klassische Weg und es
        wird True zurückgegeben."""
        if not session_wanted(self.opts):
            return True
        return _SESSION.start(self.opts) != "denied"

    # -- PKGBUILD ansehen --------------------------------------------------

    def view_pkgbuild(self, pkg: str) -> bool:
        """Zeigt das PKGBUILD zur Ansicht/Bearbeitung an, sofern gewünscht.
        Gibt True zurück, wenn der Build fortgesetzt werden soll."""
        if self.opts.noview:
            return True
        if not yesno(f"View/Edit the PKGBUILD for {pkg}", self.opts.noconfirm):
            return True
        pkgbuild = self.opts.builddir / pkg / "PKGBUILD"
        editor = find_editor()
        if editor is None:
            print("Kein Editor gefunden (EDITOR/VISUAL nicht gesetzt und "
                  "keiner der Standard-Editoren installiert). "
                  "Überspringe PKGBUILD-Ansicht.", file=sys.stderr)
            return True
        subprocess.run([editor, str(pkgbuild)])
        subprocess.run(
            ["makepkg", "--printsrcinfo"],
            cwd=self.opts.builddir / pkg,
            stdout=open(self.opts.builddir / pkg / ".SRCINFO", "w"),
        )
        return False

    # -- PGP-Schlüssel -------------------------------------------------

    # Keyserver in der Reihenfolge, in der sie versucht werden
    KEYSERVERS = ("keyserver.ubuntu.com", "keys.openpgp.org", "pgp.mit.edu")

    @staticmethod
    def _have_gpg_key(key: str) -> bool:
        """True, wenn der Schlüssel (Fingerabdruck, Lang-ID oder Subkey-ID)
        bereits im GPG-Schlüsselbund des aktuellen Benutzers liegt."""
        r = subprocess.run(
            ["gpg", "--batch", "--list-keys", "--with-colons", key],
            capture_output=True,
        )
        return r.returncode == 0

    def import_keys(self, keys: list[str]) -> bool:
        """Importiert fehlende Quell-Signaturschlüssel in den GPG-Schlüsselbund
        des BENUTZERS (~/.gnupg) - genau dort prüft makepkg die Signaturen
        der Quelldateien. (Der frühere Import über `pacman-key` landete im
        Schlüsselbund von pacman, den makepkg dafür gar nicht liest, sodass
        'Unbekannter öffentlicher Schlüssel' trotz Import bestehen blieb.)
        Gibt True zurück, wenn danach alle genannten Schlüssel vorhanden sind."""
        if not shutil.which("gpg"):
            msg("gpg nicht gefunden - PGP-Schlüssel können nicht importiert "
                "werden", Colors.YELLOW, self.opts.quiet)
            return False
        all_ok = True
        for key in keys:
            key = key.strip()
            if not key or self._have_gpg_key(key):
                continue
            msg(f"Resolving missing pgp key: {key}", Colors.YELLOW, self.opts.quiet)
            ok = False
            for attempt in range(2):
                for server in self.KEYSERVERS:
                    subprocess.run(
                        ["gpg", "--batch", "--keyserver", server,
                         "--recv-keys", key],
                        capture_output=True, text=True,
                    )
                    if self._have_gpg_key(key):
                        ok = True
                        break
                if ok:
                    break
                # Ein hängender dirmngr ist die häufigste Ursache für
                # fehlschlagende Keyserver-Abfragen - neu starten, nochmal.
                subprocess.run(["gpgconf", "--kill", "dirmngr"],
                               capture_output=True)
            if ok:
                msg(f"PGP key imported: {key}", Colors.GREEN, self.opts.quiet)
            else:
                all_ok = False
                msg(f"Failed to import pgp key {key}, continuing anyway",
                    Colors.YELLOW, self.opts.quiet)
        return all_ok

    def _missing_source_keys(self, pkg_dir: Path) -> list[str]:
        """Ermittelt nach einem fehlgeschlagenen Build, welche Signaturschlüssel
        makepkg vermisst, auch solche, die NICHT in validpgpkeys stehen bzw.
        als Subkey-ID gemeldet werden. Läuft mit LC_ALL=C, damit die Meldung
        ('unknown public key <ID>') unabhängig von der Systemsprache ist.
        Die Quellen liegen nach dem Build-Versuch schon im Cache, es wird
        also nichts erneut heruntergeladen."""
        env = dict(os.environ, LC_ALL="C", LANG="C")
        r = subprocess.run(
            ["makepkg", "--verifysource", "--nocolor"],
            cwd=pkg_dir, capture_output=True, text=True, env=env,
        )
        found: list[str] = []
        for m in re.finditer(r"unknown public key\s+([0-9A-Fa-f]{8,40})",
                             r.stdout + r.stderr):
            k = m.group(1).upper()
            if k not in found:
                found.append(k)
        return found

    # -- Abhängigkeiten --------------------------------------------------

    def resolve_deps(self, deps: list[str], pkg_context: str) -> None:
        for dep in deps:
            dep_name = re.sub(r"[=<>]=?[0-9.\-]*.*", "", dep)
            # Exakte Namensabfragen statt -Qs/-Ss-Regex-Suche: letztere matcht
            # auch gegen Beschreibungstexte und kann selbst mit verankertem
            # Muster ("^name$") fälschlich ein anders benanntes Paket treffen.
            has_local = subprocess.run(
                ["pacman", "-Qi", dep_name],
                capture_output=True,
            ).returncode == 0
            has_repo = subprocess.run(
                ["pacman", "-Si", dep_name],
                capture_output=True,
            ).returncode == 0
            if not has_local and not has_repo:
                if dep_name in self._build_stack:
                    die(
                        f"Abhängigkeitszyklus erkannt: '{dep_name}' hängt "
                        f"(direkt oder indirekt) von sich selbst ab "
                        f"(aktuelle Kette: {' -> '.join(self._build_stack)} -> {dep_name})."
                    )
                msg(f"Resolving {pkg_context} AUR dependency: {dep_name}", Colors.YELLOW, self.opts.quiet)
                if not self.get(dep_name):
                    die(f"failed to build dependency {dep_name}")

    # -- Bauen -------------------------------------------------------------

    def parse_srcinfo(self, pkg: str) -> dict[str, list[str]]:
        srcinfo_path = self.opts.builddir / pkg / ".SRCINFO"
        result = {"depends": [], "makedepends": [], "validpgpkeys": []}
        if not srcinfo_path.exists():
            subprocess.run(
                ["makepkg", "--printsrcinfo"],
                cwd=self.opts.builddir / pkg,
                stdout=open(srcinfo_path, "w"),
            )
        for line in srcinfo_path.read_text().splitlines():
            line = line.strip()
            for key in result:
                if line.startswith(f"{key} = "):
                    result[key].append(line.split(" = ", 1)[1])
        return result

    def build(self, pkg: str, defer: bool = False) -> bool:
        """Baut `pkg` und installiert es. Mit defer=True wird die Installation
        nur vorgemerkt und später gesammelt von _install_deferred()
        erledigt (eine einzige Rechte-Abfrage für alle Pakete)."""
        pkg_dir = self.opts.builddir / pkg
        if not pkg_dir.is_dir():
            die(f"failed to cd {pkg_dir}")

        srcinfo = self.parse_srcinfo(pkg)
        self.import_keys(srcinfo["validpgpkeys"])
        self.resolve_deps(srcinfo["depends"] + srcinfo["makedepends"], pkg)

        # Rechte-Sitzung VOR dem Bauen starten: makepkg installiert fehlende
        # Abhängigkeiten selbst (und entfernt sie mit -r wieder) - über
        # PACMAN_AUTH, das hier auf die Sitzung zeigt, ohne weitere Abfrage.
        if not self._ensure_privileges():
            die(f"Authentifizierung abgebrochen - '{pkg}' wird nicht gebaut")
        makepkg_cmd = ["makepkg", "-scr"]
        if _SESSION.state == "active" and _SESSION.makepkg_conf:
            makepkg_cmd += ["--config", _SESSION.makepkg_conf]
        if self.opts.noconfirm:
            # Ohne dies fragt makepkg beim Nachinstallieren fehlender
            # Build-/Laufzeit-Abhängigkeiten interaktiv "Proceed with
            # installation? [Y/n]" — im Gegensatz zu praktisch jedem
            # anderen pacman-Aufruf in dieser Datei (siehe z.B.
            # install_cmd unten), der --noconfirm bereits korrekt
            # weiterreicht. makepkg leitet dieses Flag an seinen eigenen
            # internen pacman-Aufruf für die Abhängigkeitsauflösung
            # weiter, siehe makepkg(8).
            makepkg_cmd.append("--noconfirm")
        if self.opts.cleanbuild:
            # -C/--cleanbuild: $srcdir wird vor dem Bauen komplett entfernt,
            # sodass wirklich frisch aus den Quellen gebaut wird (keine
            # Reste von vorherigen fehlgeschlagenen oder alten Builds).
            makepkg_cmd.append("-C")
        result = subprocess.run(makepkg_cmd, cwd=pkg_dir)
        if result.returncode != 0:
            # Fehlender PGP-Schlüssel? Dann gezielt importieren und den Build
            # genau einmal wiederholen, bevor der Clean-Build-Fallback greift.
            missing = self._missing_source_keys(pkg_dir)
            if missing:
                msg("Fehlende PGP-Schlüssel erkannt: " + ", ".join(missing),
                    Colors.YELLOW, self.opts.quiet)
                if self.import_keys(missing):
                    result = subprocess.run(makepkg_cmd, cwd=pkg_dir)
        if result.returncode != 0:
            if self.opts.cleanbuild:
                # Schon mit -C gebaut und trotzdem fehlgeschlagen - ein
                # erneuter Clean-Build würde am selben Fehler scheitern,
                # es gibt nichts mehr zu wiederholen.
                log_failed_build(pkg, makepkg_cmd)
                return False
            # Ein fehlgeschlagener Build (z.B. ein abgebrochenes check())
            # kann Reste in $srcdir zurücklassen - etwa ein halb
            # befülltes venv aus check() oder alte Objektdateien.
            # makepkg's eigenes -c räumt $srcdir nur NACH einem
            # ERFOLGREICHEN Build auf, sodass solche Reste sonst
            # stillschweigend liegen bleiben und schon den nächsten
            # Versuch mit einem verwirrenden Fehler blockieren (z.B.
            # FileExistsError beim Wiederbefüllen eines Test-venvs),
            # obwohl das Paket aus frischen Quellen problemlos bauen
            # würde. Ein einziger automatischer Neuversuch mit -C
            # (frisches $srcdir) behebt das, ohne bei einem echten
            # Build-Fehler in eine Schleife zu laufen.
            msg(
                f"Build fehlgeschlagen, versuche erneut mit sauberem Build: {pkg}",
                Colors.YELLOW, self.opts.quiet,
            )
            retry_cmd = makepkg_cmd + ["-C"]
            result = subprocess.run(retry_cmd, cwd=pkg_dir)
            if result.returncode != 0:
                log_failed_build(pkg, retry_cmd)
                return False
            makepkg_cmd = retry_cmd

        # `makepkg --packagelist` liefert die exakten, tatsächlich gebauten
        # Paketdateien (inkl. korrektem PKGEXT und ALLER pkgname-Einträge
        # bei Split-Paketen) - zuverlässiger als ein geratener Glob wie
        # "{pkg}*.pkg.tar.zst", der bei anderem PKGEXT (z.B. .xz) oder
        # Split-Paketen (mehrere pkgname in einem PKGBUILD) leerläuft.
        listing = subprocess.run(
            ["makepkg", "--packagelist"], cwd=pkg_dir, capture_output=True, text=True,
        )
        pkg_files = [Path(p) for p in listing.stdout.splitlines() if p.strip() and Path(p).is_file()]
        if not pkg_files:
            # Fallback, falls --packagelist aus irgendeinem Grund nichts
            # Verwertbares liefert (z.B. sehr altes makepkg)
            pkg_files = list(pkg_dir.glob(f"{pkg}*.pkg.tar.*"))
        if not pkg_files:
            msg("makepkg meldete Erfolg, aber kein Paketartefakt gefunden", Colors.YELLOW, self.opts.quiet)
            log_failed_build(pkg, makepkg_cmd + ["# kein Paketartefakt gefunden"])
            return False

        if defer:
            self._deferred.append((pkg, pkg_files, pkg_dir))
            msg(f"{pkg} gebaut, Installation folgt gesammelt am Ende",
                Colors.BLUE, self.opts.quiet)
            return True

        install_cmd = ["pacman", "-U", *[str(p) for p in pkg_files], "--needed"]
        if self.opts.noconfirm:
            install_cmd.append("--noconfirm")
        result = escalate(install_cmd, self.opts)
        if result.returncode != 0:
            # Bisher wurde das hier komplett ignoriert: build() gab
            # unconditional True zurück, selbst wenn der eigentliche
            # `pacman -U` fehlschlug oder die pkexec-Authentifizierung
            # abgebrochen/verweigert wurde — das frisch gebaute Paket
            # blieb dann unbemerkt uninstalliert, während der Rest des
            # Laufs (und jede Erfolgsmeldung danach) so tat, als sei
            # alles gutgegangen.
            print(f"{Colors.RED}error:{Colors.RESET} Installation von "
                  f"'{pkg}' fehlgeschlagen (pacman -U, Exit-Code "
                  f"{result.returncode})", file=sys.stderr)
            log_failed_build(pkg, install_cmd)
            return False

        for tarball in pkg_dir.glob("*.tar.*"):
            tarball.unlink(missing_ok=True)
        return True

    # -- Holen/Klonen --------------------------------------------------

    def _fetch_or_clone(self, pkg: str, pkg_dir: Path) -> None:
        """Lädt/aktualisiert das AUR-Git-Repo für `pkg`.

        Ist bereits ein Klon von einem früheren Lauf vorhanden, wird nur
        `git fetch` gemacht und der PKGBUILD-Diff zur vorherigen Version
        angezeigt (statt jedes Mal komplett neu zu klonen). Das spart Zeit
        UND gibt dir die Chance, verdächtige Änderungen zu bemerken, auch
        wenn -n/--no-view (Standard) aktiv ist. Ohne vorhandenen Klon oder
        ohne git wird wie bisher frisch geklont bzw. als tar.gz geladen."""
        has_git = shutil.which("git")
        is_existing_repo = has_git and (pkg_dir / ".git").is_dir()

        if is_existing_repo:
            msg(f"Checking {pkg} for updates...", Colors.BLUE, self.opts.quiet)
            fetched = subprocess.run(["git", "fetch", "-q"], cwd=pkg_dir).returncode == 0
            if fetched:
                fetched = subprocess.run(
                    ["git", "rev-parse", "-q", "--verify", "FETCH_HEAD"],
                    cwd=pkg_dir, capture_output=True,
                ).returncode == 0
            if not fetched:
                # Ohne gültigen FETCH_HEAD wären diff/reset unten sinnlos und
                # `git clean -fdx` würde den Ordner leerräumen.
                if (pkg_dir / "PKGBUILD").is_file():
                    msg(f"AUR-Repo von {pkg} nicht erreichbar, verwende den "
                        f"lokalen Stand", Colors.YELLOW, self.opts.quiet)
                    return
                # Leerer/kaputter Klon (z.B. von einem früheren Fehlversuch):
                # verwerfen und unten frisch klonen.
                shutil.rmtree(pkg_dir, ignore_errors=True)
                is_existing_repo = False
        if is_existing_repo:
            diff = subprocess.run(
                ["git", "diff", "HEAD..FETCH_HEAD", "--", "PKGBUILD"],
                cwd=pkg_dir, capture_output=True, text=True,
            ).stdout
            if diff.strip():
                msg(f"PKGBUILD-Änderungen für {pkg} seit dem letzten Build:", Colors.YELLOW, self.opts.quiet)
                print(colorize_diff(diff))
                if not yesno(f"Diese PKGBUILD-Änderungen für {pkg} akzeptieren", self.opts.noconfirm):
                    die(f"Abgebrochen: PKGBUILD-Änderungen für '{pkg}' nicht akzeptiert")
            else:
                msg(f"Keine PKGBUILD-Änderungen für {pkg}", quiet=self.opts.quiet)
            subprocess.run(["git", "reset", "-q", "--hard", "FETCH_HEAD"], cwd=pkg_dir)
            subprocess.run(["git", "clean", "-q", "-fdx"], cwd=pkg_dir)
            return

        shutil.rmtree(pkg_dir, ignore_errors=True)
        if has_git:
            msg(f"Cloning {pkg} package repo...", Colors.BLUE, self.opts.quiet)
            result = subprocess.run(
                ["git", "clone", f"{AUR_ADDR}/{pkg}.git"], cwd=self.opts.builddir
            )
            if result.returncode != 0:
                die(f"failed to clone package repo: {AUR_ADDR}/{pkg}.git")
        else:
            msg(f"Retrieving package archive: {pkg}", Colors.BLUE, self.opts.quiet)
            tarball_url = f"{AUR_ADDR}/cgit/aur.git/snapshot/{pkg}.tar.gz"
            tarball_path = self.opts.builddir / f"{pkg}.tar.gz"
            try:
                urllib.request.urlretrieve(tarball_url, tarball_path)
            except urllib.error.URLError:
                die(f"failed to download package: {pkg}")
            result = subprocess.run(["tar", "-xvf", str(tarball_path)], cwd=self.opts.builddir)
            if result.returncode != 0:
                die(f"failed to extract package or not a tar.gz archive: {pkg}")
            tarball_path.unlink(missing_ok=True)

    def get_pkgbuild_text(self, pkg: str) -> str:
        """Lädt das PKGBUILD für `pkg` aus dem AUR und gibt seinen Inhalt
        zurück, ohne es zu bauen oder zu installieren (kein Root nötig).
        Läuft komplett in einem eigenen Wegwerf-Temp-Verzeichnis, rührt
        also den normalen Build-Cache unter self.opts.builddir nicht an."""
        pkg = validate_pkg_name(pkg)
        tmp_dir = Path(tempfile.mkdtemp(prefix="pachuli-pkgbuild-"))
        try:
            pkg_dir = tmp_dir / pkg
            if shutil.which("git"):
                msg(f"Fetching PKGBUILD for {pkg}...", Colors.BLUE, self.opts.quiet)
                result = subprocess.run(
                    ["git", "clone", "--depth", "1", f"{AUR_ADDR}/{pkg}.git", str(pkg_dir)],
                    capture_output=True, text=True,
                )
                if result.returncode != 0:
                    die(f"failed to clone package repo: {AUR_ADDR}/{pkg}.git")
            else:
                msg(f"Retrieving package archive: {pkg}", Colors.BLUE, self.opts.quiet)
                tarball_url = f"{AUR_ADDR}/cgit/aur.git/snapshot/{pkg}.tar.gz"
                tarball_path = tmp_dir / f"{pkg}.tar.gz"
                try:
                    urllib.request.urlretrieve(tarball_url, tarball_path)
                except urllib.error.URLError:
                    die(f"failed to download package: {pkg}")
                result = subprocess.run(["tar", "-xf", str(tarball_path)], cwd=tmp_dir,
                                         capture_output=True)
                if result.returncode != 0:
                    die(f"failed to extract package or not a tar.gz archive: {pkg}")
            pkgbuild = pkg_dir / "PKGBUILD"
            if not pkgbuild.is_file():
                die(f"'{pkg}' does not contain a PKGBUILD or was not found in the AUR")
            return pkgbuild.read_text(errors="replace")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def get(self, pkg: str, defer: bool = False) -> bool:
        pkg = validate_pkg_name(pkg)
        base = self.aur.package_base(pkg)
        if base != pkg:
            msg(f"{pkg} wird zusammen mit seiner Paketbasis {base} gebaut",
                Colors.BLUE, self.opts.quiet)
            pkg = validate_pkg_name(base)
        if pkg in self._built_bases:
            msg(f"{pkg} wurde in diesem Lauf bereits gebaut und installiert",
                Colors.BLUE, self.opts.quiet)
            return True
        if pkg in self._build_stack:
            die(
                f"Abhängigkeitszyklus erkannt: '{pkg}' wird bereits weiter "
                f"oben in der Abhängigkeitskette gebaut "
                f"({' -> '.join(self._build_stack)} -> {pkg})."
            )
        self._build_stack.append(pkg)
        try:
            pkg_dir = self.opts.builddir / pkg
            self._fetch_or_clone(pkg, pkg_dir)

            if not (pkg_dir / "PKGBUILD").is_file():
                # Das AUR liefert beim Klonen eines unbekannten Namens ein
                # leeres Repo statt eines Fehlers. Dieses Wrack nicht
                # liegen lassen, sonst scheitert schon der nächste Lauf daran.
                shutil.rmtree(pkg_dir, ignore_errors=True)
                die(f"'{pkg}' hat im AUR kein PKGBUILD (Name unbekannt oder "
                    f"Teilpaket ohne eigenes Repo)")

            self._verify_pkgbuild_identity(pkg, pkg_dir)

            if self.view_pkgbuild(pkg):
                pass
            else:
                if not yesno(f"Continue building {pkg}", self.opts.noconfirm):
                    shutil.rmtree(pkg_dir, ignore_errors=True)
                    return False

            ok = self.build(pkg, defer=defer)
            if ok:
                self._built_bases.add(pkg)
            return ok
        finally:
            self._build_stack.remove(pkg)

    def _verify_pkgbuild_identity(self, pkg: str, pkg_dir: Path) -> None:
        """Stellt sicher, dass das geklonte/entpackte PKGBUILD tatsächlich
        das angeforderte Paket baut (pkgname bzw. pkgbase == pkg), damit
        z.B. bei "pikaur" nicht versehentlich "pikaur-git" o.ä. gebaut wird."""
        pkgbuild = pkg_dir / "PKGBUILD"
        content = pkgbuild.read_text(errors="replace")

        pkgbase_match = re.search(r"^pkgbase\s*=\s*(\S+)", content, re.MULTILINE)
        pkgname_matches = re.findall(r"^pkgname\s*=\s*\(?['\"]?([\w.+-]+)", content, re.MULTILINE)
        # pkgname kann auch als Array über mehrere Zeilen stehen; einfacher,
        # robuster Fallback: alle Wort-Tokens in einem etwaigen pkgname=(...)-Block
        array_match = re.search(r"pkgname\s*=\s*\(([^)]*)\)", content)
        if array_match:
            pkgname_matches += re.findall(r"['\"]?([\w.+-]+)['\"]?", array_match.group(1))

        valid_names = set(pkgname_matches)
        if pkgbase_match:
            valid_names.add(pkgbase_match.group(1))

        if valid_names and pkg not in valid_names:
            shutil.rmtree(pkg_dir, ignore_errors=True)
            die(
                f"Sicherheitsabbruch: angefordertes Paket '{pkg}' stimmt nicht mit "
                f"pkgname/pkgbase im PKGBUILD überein ({', '.join(sorted(valid_names))}). "
                f"Abgebrochen, um nicht versehentlich ein anderes Paket zu bauen."
            )

    # -- Suche -----------------------------------------------------------

    def search(self, queries: list[str], interactive: bool = False) -> list[str]:
        """Sucht nach `queries`. Im interaktiven Modus (bare `pachuli <begriff>`,
        analog zu `yay <begriff>`) wird nach jeder Trefferliste zur Auswahl
        der zu installierenden Pakete per Nummer gefragt; die gewählten
        Paketnamen werden zurückgegeben (die eigentliche Installation macht
        der Aufrufer über self.install(), nach Klassifizierung Repo/AUR)."""
        selected: list[str] = []
        installed = installed_versions_all()
        for query in queries:
            msg(f"Searching repos and AUR for '{query}'...\n", Colors.BLUE, self.opts.quiet)
            # Repo-Suche (lokaler pacman-Aufruf) und AUR-Suche (HTTP-Request)
            # sind unabhängig voneinander - parallel statt sequentiell starten.
            with ThreadPoolExecutor(max_workers=2) as pool:
                repo_future = pool.submit(
                    (lambda: []) if self.opts.auronly else (lambda: search_sync_repos(query))
                )
                aur_future = pool.submit(self.aur.search, query)
                results = repo_future.result()
                aur_results = aur_future.result()
            for entry in results:
                entry.setdefault("Repository", "repo")
            for entry in aur_results:
                entry["Repository"] = "aur"
            results = results + aur_results
            if not results:
                print(f"{Colors.RED}:: {Colors.RESET}no results found for '{query}'")
                continue
            results = rank_results(results, query)
            # Nummerierung folgt der Relevanz (1 = bester Treffer), die
            # Ausgabe selbst wird aber umgedreht, damit der beste Treffer
            # ganz unten steht (nah an der Eingabeaufforderung).
            numbered = list(enumerate(results, start=1))
            for i, entry in reversed(numbered):
                name = entry.get("Name", "")
                version = entry.get("Version", "")
                desc = entry.get("Description", "") or ""
                outdated = entry.get("OutOfDate") is not None
                repo = entry.get("Repository", "?")
                repo_color = Colors.for_repo(repo)
                line = (
                    f"{Colors.YELLOW}{i} "
                    f"{repo_color}{repo}/{Colors.RESET}"
                    f"{Colors.BRIGHT_BLUE}{name} {Colors.GREEN}{version} "
                )
                if outdated:
                    line += f"{Colors.RED}(Out of Date!) "
                installed_version = installed.get(name)
                if installed_version is not None:
                    if installed_version == version:
                        line += f"{Colors.WHITE}(Installed) "
                    else:
                        line += f"{Colors.WHITE}(Installed: {installed_version}) "
                print(line + Colors.RESET)
                if desc:
                    print(f"    {desc}")

            if interactive and not self.opts.quiet:
                try:
                    answer = input(
                        f"\n{Colors.BLUE}==>{Colors.RESET} {Colors.BOLD}Packages to install "
                        f"(eg: 1 2 3, 1-3 oder ^4, leer = keine){Colors.RESET} "
                    )
                except EOFError:
                    answer = ""
                chosen = parse_selection(answer, len(numbered))
                for i, entry in numbered:
                    if i in chosen:
                        selected.append(entry.get("Name", ""))
        return selected

    # -- Repo-Upgrade mit Konfliktbehandlung --------------------------------

    _CONFLICT_RE = re.compile(
        r"^:: (\S+) and (\S+) are in conflict(?:\. Remove (\S+)\?)?", re.M)
    _NAME_VER_RE = re.compile(r"^(\S+)-(?:\d+:)?[^-\s]+-[^-\s]+$")

    def _strip_version(self, name_ver: str) -> str:
        """'plasma-x11-session-6.7.5-3' -> 'plasma-x11-session'."""
        m = self._NAME_VER_RE.match(name_ver)
        return m.group(1) if m else name_ver

    _UNRESOLVABLE_RE = re.compile(
        r"cannot be upgraded due to unresolvable dependencies:\n((?:[ \t]+\S[^\n]*\n?)+)")

    def _dry_run_text(self, ignore: list[str] | None = None) -> str:
        """Trockenlauf `pacman -Su --print` (ohne Root, LC_ALL=C damit die
        Meldungen sprachunabhängig sind). Liefert stdout+stderr; leer, wenn
        pacman nicht gestartet werden konnte."""
        env = dict(os.environ, LC_ALL="C", LANG="C")
        cmd = ["pacman", "-Su", "--print", "--noconfirm"]
        if ignore:
            cmd += ["--ignore", ",".join(ignore)]
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                env=env, timeout=120,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return (res.stdout or "") + "\n" + (res.stderr or "")

    def _find_repo_conflicts(self, text: str | None = None) -> list[tuple[str, str]]:
        """Ermittelt per Trockenlauf die Paare (neues Paket, installiertes
        Paket, das entfernt werden müsste), die ein Upgrade blockieren.
        Leere Liste = kein Paketkonflikt."""
        if text is None:
            text = self._dry_run_text()
        conflicts: list[tuple[str, str]] = []
        for m in self._CONFLICT_RE.finditer(text):
            new_pkg = self._strip_version(m.group(1))
            # pacman nennt in der Frage "Remove X?" genau das installierte
            # Paket, das entfernt werden muss; sonst das zweite der Paar.
            old_pkg = m.group(3) or self._strip_version(m.group(2))
            if (new_pkg, old_pkg) not in conflicts:
                conflicts.append((new_pkg, old_pkg))
        return conflicts

    # Weitere Meldungen (C-Locale), die auf ein nicht aktualisierbares Paket
    # hindeuten, falls pacman im Trockenlauf (--print) die Skip-Frage samt
    # Paketliste nicht ausgibt:
    #   warning: cannot resolve "libssl.so=4-64", a dependency of "paru"
    #   :: unable to satisfy dependency 'libssl.so=4-64' required by paru
    _CANNOT_RESOLVE_RE = re.compile(r'cannot resolve "[^"]+", a dependency of "([^"]+)"')
    _UNABLE_SATISFY_RE = re.compile(r"unable to satisfy dependency '[^']+' required by (\S+)")

    def _find_unresolvable(self, text: str) -> list[str]:
        """Pakete, die pacman wegen nicht auflösbarer Abhängigkeiten nicht
        aktualisieren kann (typisch: ein Paket aus chaotic-aur wurde gegen
        eine neuere Bibliothek gebaut als in extra/core verfügbar, z. B.
        paru gegen libssl.so=4-64). pacman fragt dann "Paket überspringen?"
        - unter --noconfirm gilt Standard N, das ganze Upgrade bricht ab.
        Nur bereits installierte Pakete kommen in Frage (Überspringen =
        auf der installierten Version bleiben)."""
        names: list[str] = []
        for m in self._UNRESOLVABLE_RE.finditer(text):
            names.extend(m.group(1).split())
        for rx in (self._CANNOT_RESOLVE_RE, self._UNABLE_SATISFY_RE):
            names.extend(m.group(1) for m in rx.finditer(text))
        result: list[str] = []
        for name in names:
            if name in result:
                continue
            if subprocess.run(["pacman", "-Qq", name], capture_output=True,
                              stdin=subprocess.DEVNULL).returncode != 0:
                continue
            result.append(name)
        return result

    def _removal_is_safe(self, pkg: str) -> bool:
        """True, wenn pacman `pkg` ohne Abhängigkeitsbruch entfernen könnte
        (Simulation via `pacman -Rp`; installiert muss es ausserdem sein)."""
        if subprocess.run(["pacman", "-Qq", pkg], capture_output=True).returncode != 0:
            return False
        res = subprocess.run(["pacman", "-Rp", pkg], capture_output=True,
                             stdin=subprocess.DEVNULL)
        return res.returncode == 0

    def _repo_upgrade(self, sync_flags: str) -> None:
        """Führt `pacman <sync_flags>` aus und bricht bei Fehlschlag ab.

        Bisher wurde der Exit-Code ignoriert: Scheiterte pacman (z. B. an
        einem Paketkonflikt wie plasma-workspace <-> plasma-x11-session
        bei Plasma 6.8), lief pachuli weiter und meldete am Ende Erfolg.
        Jetzt: Fehlschlag -> Konflikte erkennen, den Nutzer fragen (bzw.
        bei --noconfirm automatisch, aber nur wenn das Entfernen sicher
        ist) und das Upgrade danach wiederholen. Alles andere -> Abbruch
        mit Exit-Code != 0, damit Aufrufer (auch Pachul) den Fehler sehen.
        """
        base = ["pacman", sync_flags] + (["--noconfirm"] if self.opts.noconfirm else [])
        result = escalate(base, self.opts)
        if result.returncode == 0:
            return

        # Nach dem ersten Versuch sind die Datenbanken bereits synchron;
        # für Wiederholungen genügt -Su (spart einen weiteren Sync).
        retry_flags = "-Su"
        retry = ["pacman", retry_flags] + (["--noconfirm"] if self.opts.noconfirm else [])

        ignore: list[str] = []
        for _ in range(5):  # Schutz vor Endlosschleifen
            text = self._dry_run_text(ignore)
            conflicts = self._find_repo_conflicts(text)
            blocked = [p for p in self._find_unresolvable(text) if p not in ignore]
            if not conflicts and not blocked:
                if not ignore and not conflicts:
                    tail = [l for l in text.splitlines() if l.strip()][-12:]
                    print(f"{Colors.YELLOW}pachuli {VERSION}: Ursache des Fehlschlags im "
                          f"Trockenlauf nicht erkannt. Ausgabe von "
                          f"`pacman -Su --print`:{Colors.RESET}", file=sys.stderr)
                    for l in tail:
                        print(f"   {l}", file=sys.stderr)
                break

            # Nicht auflösbare Abhängigkeiten: Paket bei diesem Upgrade
            # überspringen (bleibt auf der installierten Version, wird beim
            # nächsten Upgrade erneut versucht, sobald das Repo aufschliesst).
            if blocked:
                msg("Pakete mit nicht auflösbaren Abhängigkeiten:", Colors.YELLOW, self.opts.quiet)
                for pkg in blocked:
                    print(f"   {Colors.BOLD}{pkg}{Colors.RESET} kann derzeit nicht aktualisiert werden")
                if not yesno(f"{', '.join(blocked)} bei diesem Upgrade überspringen "
                             f"(bleibt auf der installierten Version)", self.opts.noconfirm):
                    die("Upgrade abgebrochen (nicht auflösbare Abhängigkeiten)")
                ignore.extend(blocked)

            if conflicts:
                msg("Paketkonflikt blockiert das System-Upgrade:", Colors.YELLOW, self.opts.quiet)
                to_remove: list[str] = []
                for new_pkg, old_pkg in conflicts:
                    print(f"   {Colors.BOLD}{new_pkg}{Colors.RESET} (neu) steht in Konflikt mit "
                          f"{Colors.BOLD}{old_pkg}{Colors.RESET} (installiert)")
                    if not self._removal_is_safe(old_pkg):
                        die(f"'{old_pkg}' kann nicht automatisch entfernt werden "
                            f"(wird von anderen Paketen benötigt). Bitte manuell auflösen: "
                            f"pacman -Rns {old_pkg}")
                    if yesno(f"'{old_pkg}' entfernen, damit '{new_pkg}' installiert werden kann",
                             self.opts.noconfirm):
                        to_remove.append(old_pkg)
                    else:
                        die("Upgrade abgebrochen (Konflikt nicht aufgelöst)")
                rm_cmd = ["pacman", "-Rns"] + (["--noconfirm"] if self.opts.noconfirm else []) + to_remove
                if escalate(rm_cmd, self.opts).returncode != 0:
                    die(f"Entfernen von {', '.join(to_remove)} fehlgeschlagen")

            retry_cmd = retry + (["--ignore", ",".join(ignore)] if ignore else [])
            if escalate(retry_cmd, self.opts).returncode == 0:
                return
        die("Repo-Upgrade (pacman) fehlgeschlagen - siehe Ausgabe oben", result.returncode or 1)

    # -- Update -----------------------------------------------------------

    def update(self, packages: list[str], count_only: bool = False) -> None:
        """Bei count_only=True (-Qu) entspricht die Standardausgabe dem
        echten `pacman`/`yay -Qu`: eine Zeile pro aktualisierbarem Paket
        im Format 'name alte_version -> neue_version'. Mit zusätzlichem
        -q/--quiet wird stattdessen (wie bisher) nur eine nackte Zahl
        ausgegeben - praktisch für Statusleisten/Skripte."""
        noview_prev = self.opts.noview
        self.opts.noview = True  # keine PKGBUILD-Ansicht bei bereits installierten Paketen

        aur_pkgs = packages or installed_foreign_packages()

        if not aur_pkgs:
            if self.opts.auronly:
                if count_only:
                    if self.opts.quiet:
                        print(0)
                    # nicht-quiet: nichts zu listen, keine Ausgabe (wie 'pacman -Qu'
                    # bei nichts zu tun)
                else:
                    msg("No AUR packages installed..", Colors.BLUE, self.opts.quiet)
            else:
                if not count_only:
                    sync_flags = self.opts.sync_flags(upgrade=True)
                    if sync_flags:
                        self._repo_upgrade(sync_flags)
                if count_only:
                    if self.opts.quiet:
                        print(f"0 {self._checkupdates_count()}")
                    else:
                        for line in self._checkupdates_lines():
                            print(line)
            self.opts.noview = noview_prev
            return

        repo_count_holder: dict[str, int] = {}
        repo_lines: list[str] = []
        if count_only and not self.opts.auronly:
            if self.opts.quiet:
                repo_count_holder["n"] = self._checkupdates_count()
            else:
                repo_lines = self._checkupdates_lines()
        elif not count_only and not self.opts.auronly:
            # Repo-Sync/-Upgrade vor der AUR-Prüfung, Flags richten sich
            # pacman-treu nach dem angegebenen y-Level (siehe Options.sync_flags):
            # -Su (ohne y) synct NICHT automatisch, nur -Sy/-Syy synchronisieren.
            # escalate() wählt bei --gui automatisch pkexec statt sudo/doas -
            # dieser Schritt darf also NICHT übersprungen werden, sonst gibt
            # es (wie berichtet) gar keine pkexec-Abfrage.
            sync_flags = self.opts.sync_flags(upgrade=True)
            if sync_flags:
                self._repo_upgrade(sync_flags)

        msg("Synchronizing AUR package versions...", Colors.BLUE, self.opts.quiet or count_only)

        old_versions = self._installed_versions(aur_pkgs)
        entries = {entry["Name"]: entry for entry in self.aur.info(aur_pkgs)}
        new_versions = {name: e.get("Version", "") for name, e in entries.items()}

        upgradable = []
        for pkg in aur_pkgs:
            old_v = old_versions.get(pkg)
            new_v = new_versions.get(pkg)
            if old_v and new_v and old_v != new_v and vercmp(new_v, old_v) > 0:
                upgradable.append((pkg, new_v))

        devel_pkgs = []
        if self.opts.devel:
            already = {p for p, _ in upgradable}
            devel_pkgs = [p for p in aur_pkgs if is_devel_package(p) and p not in already]
            if devel_pkgs and not count_only:
                msg(
                    f"{len(devel_pkgs)} Devel-Paket(e) erkannt (--devel aktiv), "
                    f"werden zum Prüfen auf neue Commits neu gebaut: "
                    f"{', '.join(devel_pkgs)}",
                    Colors.YELLOW, self.opts.quiet,
                )

        if count_only:
            if self.opts.quiet:
                # Statusleisten-/Skript-Modus: nur nackte Zahlen
                if self.opts.auronly:
                    print(len(upgradable) + len(devel_pkgs))
                else:
                    print(f"{len(upgradable) + len(devel_pkgs)} {repo_count_holder.get('n', 0)}")
            else:
                # Standard (yay-/pacman-artig): eine Zeile pro Paket
                for pkg, new_v in upgradable:
                    old_v = old_versions.get(pkg, "?")
                    print(f"{pkg} {old_v} -> {new_v}")
                for pkg in devel_pkgs:
                    print(f"{pkg} (devel, neue Commits erkannt)")
                if not self.opts.auronly:
                    for line in repo_lines:
                        print(line)
            self.opts.noview = noview_prev
            return

        if not upgradable and not devel_pkgs:
            msg("there is nothing to do", quiet=self.opts.quiet)
        else:
            msg("Starting AUR package upgrade...", Colors.BLUE, self.opts.quiet)
            names = " ".join(f"{p}{Colors.DIM}-{v}{Colors.RESET}" for p, v in upgradable)
            if devel_pkgs:
                names += (" " if names else "") + " ".join(
                    f"{p}{Colors.DIM}-devel-check{Colors.RESET}" for p in devel_pkgs
                )
            print(f"\n{Colors.BOLD}Packages ({len(upgradable) + len(devel_pkgs)}){Colors.RESET} {names}\n")
            if yesno("Proceed with package upgrade", self.opts.noconfirm):
                if not self._ensure_privileges():
                    self.opts.noview = noview_prev
                    die("Authentifizierung abgebrochen - AUR-Update wird nicht durchgeführt")
                failed = []
                # Reihenfolge: Pakete, die eine neuere Version eines anderen
                # Pakets aus DIESEM Lauf brauchen, kommen erst danach dran;
                # das benötigte Paket wird sofort installiert. Alle übrigen
                # werden nur gebaut und am Ende in EINEM pacman -U
                # installiert (eine Passwortabfrage statt einer pro Paket).
                order, immediate = self._plan_upgrade_order(upgradable, entries)
                for pkg in order:
                    defer = self._base_of(pkg, entries) not in immediate
                    if not self._get_safely(pkg, defer=defer):
                        failed.append(pkg)
                for pkg in devel_pkgs:
                    if not self._get_safely(pkg, defer=True):
                        failed.append(pkg)
                failed_bases = self._install_deferred()
                if failed_bases:
                    for pkg in [p for p, _ in upgradable] + devel_pkgs:
                        if (self._base_of(pkg, entries) in failed_bases
                                and pkg not in failed):
                            failed.append(pkg)
                if failed:
                    # Nachprüfen, was wirklich schiefging: Hat ein Paket
                    # trotz gemeldetem Fehler (z.B. ein Teilschritt im Build)
                    # die Zielversion erhalten, ist das kein Fehlschlag.
                    targets = dict(upgradable)
                    installed_now = self._installed_versions(failed)
                    really_failed = []
                    for p in failed:
                        want, have = targets.get(p), installed_now.get(p)
                        if want and have and vercmp(have, want) >= 0:
                            msg(f"'{p}' meldete einen Fehler, ist aber in Version "
                                f"{have} installiert — wird nicht als Fehlschlag gewertet",
                                Colors.YELLOW, self.opts.quiet)
                        else:
                            really_failed.append(p)
                    failed = really_failed
                if failed:
                    # Bisher wurde hier jeder Rückgabewert von self.get()
                    # verworfen — ein fehlgeschlagenes Paket (siehe build()
                    # oben) blieb dadurch folgenlos: der Gesamtlauf endete
                    # trotzdem mit Exit-Code 0, als sei alles installiert
                    # worden, obwohl das betroffene Paket unverändert auf
                    # der alten Version blieb.
                    self.opts.noview = noview_prev
                    die(f"{len(failed)} Paket(e) konnten nicht aktualisiert "
                        f"werden: {', '.join(failed)}")

        self.opts.noview = noview_prev

    def _get_safely(self, pkg: str, defer: bool = False) -> bool:
        """get() für Sammel-Updates: Ein harter Fehler (die/PachuliError) bei
        EINEM Paket soll nicht die übrigen Pakete des Laufs verhindern."""
        try:
            return self.get(pkg, defer=defer)
        except PachuliError:
            return False   # die() hat die Meldung bereits ausgegeben

    def _base_of(self, pkg: str, entries: dict[str, dict]) -> str:
        e = entries.get(pkg)
        if e and e.get("PackageBase"):
            return e["PackageBase"]
        return self.aur.package_base(pkg)

    def _plan_upgrade_order(self, upgradable: list[tuple[str, str]],
                            entries: dict[str, dict]) -> tuple[list[str], set[str]]:
        """Bestimmt die Bau-Reihenfolge eines Sammel-Updates.

        Erkennt, wenn ein zu aktualisierendes Paket P (Depends, MakeDepends,
        CheckDepends) etwas braucht, das mit dem INSTALLIERTEN Stand nicht
        erfüllt ist, aber durch die neue Version eines anderen Pakets Q aus
        demselben Lauf erfüllt wird (z.B. 'Q>=2.0' bei installiertem Q 1.9).
        Dann muss Q vor dem Bauen von P schon installiert sein.

        Rückgabe: (Paketnamen in Bau-Reihenfolge, Menge der Paketbasen, die
        sofort statt gesammelt installiert werden müssen). Zyklen werden
        aufgelöst, indem die zyklische Kante ignoriert wird."""
        names = [p for p, _ in upgradable]
        new_v = dict(upgradable)
        base_of = {n: self._base_of(n, entries) for n in names}

        # Wer kann welchen Namen bereitstellen (eigener Name + Provides)?
        providers: dict[str, list[tuple[str, str | None]]] = {}
        for n in names:
            providers.setdefault(n, []).append((n, new_v[n]))
            for prov in entries.get(n, {}).get("Provides") or []:
                pname, op, pver = parse_dep(prov)
                providers.setdefault(pname, []).append((n, pver if op == "=" else None))

        prereqs: dict[str, set[str]] = {b: set() for b in base_of.values()}
        for n in names:
            e = entries.get(n, {})
            deps = [d for key in ("Depends", "MakeDepends", "CheckDepends")
                    for d in (e.get(key) or [])]
            if not deps:
                continue
            try:
                # `pacman -T` listet genau die Abhängigkeiten, die der
                # aktuell installierte Stand NICHT erfüllt.
                out = subprocess.run(["pacman", "-T", *deps],
                                     capture_output=True, text=True).stdout
            except OSError:
                continue
            for line in out.splitlines():
                dname, op, dver = parse_dep(line)
                for q, qver in providers.get(dname, []):
                    if base_of[q] != base_of[n] and dep_satisfied_by(op, dver, qver):
                        prereqs[base_of[n]].add(base_of[q])

        # Topologische Sortierung (Voraussetzungen zuerst), Reihenfolge sonst
        # wie in `upgradable`.
        ordered_bases: list[str] = []
        state: dict[str, int] = {}   # 1 = in Arbeit, 2 = fertig

        def visit(base: str) -> None:
            if state.get(base):
                return           # fertig oder Zyklus -> Kante ignorieren
            state[base] = 1
            for dep in sorted(prereqs.get(base, ())):
                visit(dep)
            state[base] = 2
            ordered_bases.append(base)

        for n in names:
            visit(base_of[n])

        order = [n for b in ordered_bases for n in names if base_of[n] == b]
        immediate = {b for deps in prereqs.values() for b in deps}
        if immediate:
            msg("Reihenfolge angepasst: " + ", ".join(sorted(immediate))
                + " wird vor den davon abhängigen Paketen installiert",
                Colors.YELLOW, self.opts.quiet)
        return order, immediate

    def _install_deferred(self) -> list[str]:
        """Installiert alle gesammelten, fertig gebauten Pakete mit EINEM
        `pacman -U`. Schlägt das fehl (z.B. ein Konflikt bei einem Paket),
        werden sie einzeln versucht, damit ein Problem nicht alle blockiert.
        Gibt die Paketbasen zurück, die nicht installiert werden konnten."""
        items, self._deferred = self._deferred, []
        if not items:
            return []

        def cmd_for(files: list[Path]) -> list[str]:
            cmd = ["pacman", "-U", *[str(p) for p in files], "--needed"]
            if self.opts.noconfirm:
                cmd.append("--noconfirm")
            return cmd

        def cleanup(pkg_dir: Path) -> None:
            for tarball in pkg_dir.glob("*.tar.*"):
                tarball.unlink(missing_ok=True)

        all_files = [f for _, files, _ in items for f in files]
        msg(f"Installiere {len(items)} gebaute Paket(e) gemeinsam...",
            Colors.BLUE, self.opts.quiet)
        if escalate(cmd_for(all_files), self.opts).returncode == 0:
            for _, _, pkg_dir in items:
                cleanup(pkg_dir)
            return []

        msg("Gesammelte Installation fehlgeschlagen, installiere die Pakete "
            "einzeln...", Colors.YELLOW, self.opts.quiet)
        failed: list[str] = []
        for base, files, pkg_dir in items:
            cmd = cmd_for(files)
            result = escalate(cmd, self.opts)
            if result.returncode != 0:
                print(f"{Colors.RED}error:{Colors.RESET} Installation von "
                      f"'{base}' fehlgeschlagen (pacman -U, Exit-Code "
                      f"{result.returncode})", file=sys.stderr)
                log_failed_build(base, cmd)
                self._built_bases.discard(base)
                failed.append(base)
            else:
                cleanup(pkg_dir)
        return failed

    def _installed_versions(self, pkgs: list[str]) -> dict[str, str]:
        result = subprocess.run(["pacman", "-Q", *pkgs], capture_output=True, text=True)
        versions = {}
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2:
                versions[parts[0]] = parts[1]
        return versions

    def _checkupdates_count(self) -> int:
        if not shutil.which("checkupdates"):
            return 0
        result = subprocess.run(["checkupdates"], capture_output=True, text=True)
        return len([l for l in result.stdout.splitlines() if l.strip()])

    def _checkupdates_lines(self) -> list[str]:
        """Rohe `checkupdates`-Ausgabe (bereits im Format
        'paket alte_version -> neue_version' pro Zeile, wie bei
        `pacman -Qu`), für die yay-artige Listenausgabe von -Qu."""
        if not shutil.which("checkupdates"):
            return []
        result = subprocess.run(["checkupdates"], capture_output=True, text=True)
        return [l for l in result.stdout.splitlines() if l.strip()]

    # -- Installation --------------------------------------------------

    def _find_provider(self, pkg: str) -> str | None:
        """Findet ein installiertes Paket, das `pkg` über 'Provides' bereitstellt,
        aber ANDERS heisst (z.B. 'pikaur-git' stellt 'pikaur' bereit). Ohne diese
        Prüfung würde `pacman -S pikaur --needed` fälschlich als "bereits erfüllt"
        übersprungen und weiterhin 'pikaur-git' behalten."""
        result = subprocess.run(["pacman", "-Qi"], capture_output=True, text=True)
        for block in result.stdout.split("\n\n"):
            name_match = re.search(r"^Name\s*:\s*(\S+)", block, re.MULTILINE)
            provides_match = re.search(r"^Provides\s*:\s*(.+)$", block, re.MULTILINE)
            if not (name_match and provides_match):
                continue
            provides_str = provides_match.group(1).strip()
            if provides_str == "None":
                continue
            provided_names = [re.split(r"[=<>]", p.strip())[0] for p in provides_str.split()]
            if pkg in provided_names and name_match.group(1) != pkg:
                return name_match.group(1)
        return None

    def _split_by_provides_conflict(self, pkgs: list[str]) -> tuple[list[str], dict[str, str]]:
        """Teilt Pakete in (normal installierbar mit --needed) und
        (nur über Provides eines anders benannten Pakets erfüllt) auf."""
        needed_ok, conflicts = [], {}
        for pkg in pkgs:
            exact_installed = subprocess.run(
                ["pacman", "-Qq", pkg], capture_output=True
            ).returncode == 0
            if exact_installed:
                needed_ok.append(pkg)
                continue
            provider = self._find_provider(pkg)
            if provider:
                conflicts[pkg] = provider
            else:
                needed_ok.append(pkg)
        return needed_ok, conflicts

    def install(self, repo_pkgs: list[str], aur_pkgs: list[str]) -> None:
        if self.opts.auronly and not aur_pkgs:
            if repo_pkgs:
                die("targets given are official packages (no --aur-only)")
            die("no targets specified for install")
        elif not self.opts.auronly and repo_pkgs:
            needed_ok, conflicts = self._split_by_provides_conflict(repo_pkgs)
            if self.opts.debug:
                print(f"# debug: needed_ok={needed_ok} conflicts={conflicts}", file=sys.stderr)

            # Flags richten sich pacman-treu nach dem angegebenen y-Level
            # (siehe Options.sync_flags): ohne -Sy/-Syy wird die Paket-
            # datenbank nicht neu geladen. Eine reine Installation (-S)
            # führt bewusst KEIN System-Upgrade durch (kein 'u'-Flag) -
            # dafür sind -Su/-Syu/-Syyu da. sync_flags() liefert bei
            # refresh=0 ohne Upgrade None, daher Fallback auf plain "-S".
            cmd = ["pacman", self.opts.sync_flags(upgrade=False) or "-S", *needed_ok, "--needed"]
            if self.opts.debug:
                print(f"# debug: cmd={cmd}", file=sys.stderr)
            if self.opts.noconfirm:
                cmd.append("--noconfirm")
            result = escalate(cmd, self.opts)
            if result.returncode != 0:
                raise PachuliError("pacman-Installation fehlgeschlagen", 1)

            for pkg, provider in conflicts.items():
                msg(
                    f"'{provider}' stellt aktuell '{pkg}' über Provides bereit "
                    f"und würde bei --needed übersprungen. Um wirklich '{pkg}' "
                    f"zu installieren, muss '{provider}' ersetzt werden.",
                    Colors.YELLOW, self.opts.quiet,
                )
                if yesno(f"'{pkg}' installieren und dabei '{provider}' ersetzen", self.opts.noconfirm):
                    replace_cmd = ["pacman", "-S", pkg]
                    if self.opts.noconfirm:
                        replace_cmd.append("--noconfirm")
                    result = escalate(replace_cmd, self.opts)
                    if result.returncode != 0:
                        raise PachuliError(f"Ersetzen von '{provider}' durch '{pkg}' fehlgeschlagen", 1)
                else:
                    msg(f"'{pkg}' übersprungen, '{provider}' bleibt installiert", quiet=self.opts.quiet)

        failed_aur = []
        for pkg in aur_pkgs:
            if self.aur.exists(pkg):
                if not self.get(pkg):
                    msg(f"Exited {pkg} build early", Colors.YELLOW, self.opts.quiet)
                    failed_aur.append(pkg)
            else:
                die(f"unable to find package '{pkg}', is the name spelled correctly?")

        if failed_aur:
            # Bisher wurde ein Build-/Install-Fehlschlag hier nur als gelbe
            # Warnung ausgegeben, während die Funktion danach ganz normal
            # zurückkehrte — der Gesamtlauf (und jeder Aufrufer, der nur den
            # Exit-Code auswertet, z.B. Pachul selbst) sah das als
            # vollständigen Erfolg an, obwohl das betroffene Paket
            # unverändert auf der alten Version blieb. Siehe dieselbe
            # Problematik oben in upgrade().
            die(f"{len(failed_aur)} AUR-Paket(e) konnten nicht installiert "
                f"werden: {', '.join(failed_aur)}")

    # -- Entfernen --------------------------------------------------

    def install_local(self, files: list[str]) -> None:
        """Installiert lokale Paketdateien (*.pkg.tar.*) via pacman -U.

        Jede Datei wird vorher mit `pacman -Qp` geprüft (liest nur die
        Metadaten, braucht keine Rechte), damit nichts Beliebiges mit
        Root-Rechten an pacman übergeben wird.
        """
        paths: list[str] = []
        for f in files:
            p = Path(f).expanduser()
            if not p.is_file():
                die(f"Datei nicht gefunden: {f}")
            check = subprocess.run(
                ["pacman", "-Qp", str(p)], capture_output=True, text=True
            )
            if check.returncode != 0:
                die(f"'{f}' ist kein gültiges Arch-Paket:\n{check.stderr.strip()}")
            msg(f"Paket: {check.stdout.strip()}", Colors.BLUE, self.opts.quiet)
            paths.append(str(p.resolve()))

        if not yesno(f"{len(paths)} Paketdatei(en) mit pacman -U installieren",
                     self.opts.noconfirm):
            msg("Abgebrochen", quiet=self.opts.quiet)
            return

        cmd = ["pacman", "-U", *paths]
        if self.opts.noconfirm:
            cmd.append("--noconfirm")
        result = escalate(cmd, self.opts)
        if result.returncode != 0:
            raise PachuliError("pacman -U fehlgeschlagen", 1)
        msg("Installation abgeschlossen", Colors.GREEN, self.opts.quiet)

    def remove(self, packages: list[str], purge: bool = False) -> None:
        """Entfernt Pakete via pacman -R (bzw. -Rns bei purge=True).

        -Rs entfernt zusätzlich verwaiste Abhängigkeiten, -Rns zusätzlich
        auch die zugehörigen Konfigurationsdateien.
        """
        not_installed = [
            pkg for pkg in packages
            if subprocess.run(
                ["pacman", "-Qq", pkg], capture_output=True
            ).returncode != 0
        ]
        if not_installed:
            die(f"target(s) not installed: {', '.join(not_installed)}")

        flags = "-Rns" if purge else "-Rs"
        msg(f"Removing package(s): {', '.join(packages)}", Colors.BLUE, self.opts.quiet)
        if not yesno(f"Proceed with removing {', '.join(packages)}", self.opts.noconfirm):
            msg("Abgebrochen", quiet=self.opts.quiet)
            return

        cmd = ["pacman", flags, *packages]
        if self.opts.noconfirm:
            cmd.append("--noconfirm")
        result = escalate(cmd, self.opts)
        if result.returncode != 0:
            raise PachuliError("pacman-Deinstallation fehlgeschlagen", 1)

    # -- Query-Info (-Qi / -Qii) -----------------------------------------

    def query_info(self, packages: list[str], extended: bool = False) -> None:
        """Entspricht `pacman -Qi` (bzw. `-Qii` für zusätzlich die Liste
        der Backup-Dateien samt Änderungsstatus): Detailinfos zu bereits
        installierten Paketen. Ohne Angabe von Paketen werden alle
        installierten Pakete aufgelistet - bei aktivem -a/--aur-only in
        dem Fall nur die Fremd-/AUR-Pakete (wie bei `pacman -Qim`)."""
        targets = packages or (installed_foreign_packages() if self.opts.auronly else [])
        flag = "-Qii" if extended else "-Qi"
        result = subprocess.run(["pacman", flag, *targets])
        if result.returncode != 0:
            raise PachuliError("pacman -Qi meldete einen Fehler (siehe Ausgabe oben)", 1)

    # -- Sync-Info (-Si) ---------------------------------------------------

    def sync_info(self, packages: list[str]) -> None:
        """Entspricht `pacman -Si` für Pakete aus den Sync-Repos; für alles,
        was pacman dort nicht kennt (oder generell bei -a/--aur-only),
        wird stattdessen automatisch ein Info-Block aus dem AUR (RPC v5)
        angezeigt. Wie bei der Suche deckt pachuli hier beide Quellen ab,
        nicht nur pacmans eigene Sync-Datenbanken."""
        if self.opts.auronly:
            repo_pkgs, aur_pkgs = [], list(packages)
        else:
            repo_pkgs, aur_pkgs = classify_packages(packages)

        ok = True
        if repo_pkgs:
            result = subprocess.run(["pacman", "-Si", *repo_pkgs])
            ok = ok and result.returncode == 0

        if aur_pkgs:
            entries = self.aur.info(aur_pkgs)
            found = {e.get("Name") for e in entries}
            for entry in entries:
                self._print_aur_info(entry)
            missing = [p for p in aur_pkgs if p not in found]
            for name in missing:
                print(f"{Colors.RED}error:{Colors.RESET} package '{name}' was not found", file=sys.stderr)
                ok = False

        if not ok:
            raise PachuliError("ein oder mehrere Pakete wurden nicht gefunden", 1)

    def _print_aur_info(self, entry: dict) -> None:
        """Formatiert einen AUR-RPC-Eintrag im Stil von `pacman -Si`."""

        def line(label: str, value) -> None:
            print(f"{Colors.BOLD}{label:<15}: {Colors.RESET}{value}")

        print(f"{Colors.BOLD}Repository      : {Colors.RESET}{Colors.for_repo('aur')}aur{Colors.RESET}")
        line("Name", entry.get("Name", ""))
        line("Version", entry.get("Version", ""))
        line("Description", entry.get("Description") or "None")
        line("URL", entry.get("URL") or "None")
        depends = entry.get("Depends") or []
        line("Depends On", " ".join(depends) if depends else "None")
        makedepends = entry.get("MakeDepends") or []
        line("Make Depends", " ".join(makedepends) if makedepends else "None")
        line("Maintainer", entry.get("Maintainer") or "None")
        line("Votes", entry.get("NumVotes", 0))
        line("Popularity", round(float(entry.get("Popularity") or 0.0), 2))
        line("Out Of Date", "Yes" if entry.get("OutOfDate") else "No")
        licenses = entry.get("License") or []
        line("Licenses", " ".join(licenses) if licenses else "None")
        for key, label in (("FirstSubmitted", "First Submitted"), ("LastModified", "Last Modified")):
            ts = entry.get(key)
            if ts:
                line(label, datetime.fromtimestamp(ts).strftime("%a %d %b %Y %H:%M:%S"))
        print()

    # -- Cache leeren (-Sc / -Scc) -----------------------------------------

    def clean_cache(self, force: bool = False) -> None:
        """Entspricht `pacman -Sc`/`-Scc` (Paket-Cache bereinigen: einmal
        'c' entfernt nicht mehr installierte Paketversionen, zweimal 'c'
        räumt den kompletten Cache leer). Zusätzlich wird - wie bei yay -
        angeboten, auch pachulis eigenes Build-Verzeichnis zu bereinigen:
        bei -Sc nur die Build-Ordner nicht (mehr) installierter AUR-Pakete,
        bei -Scc ausnahmslos alle. Mit -a/--aur-only wird der pacman-eigene
        Paket-Cache nicht angefasst, nur der pachuli-Build-Cache."""
        if not self.opts.auronly:
            _clean_stale_download_dirs(self.opts)
            flags = "-Scc" if force else "-Sc"
            cmd = ["pacman", flags]
            if self.opts.noconfirm:
                cmd.append("--noconfirm")
            result = escalate(cmd, self.opts)
            if result.returncode != 0:
                msg("pacman-Cache-Bereinigung übersprungen oder abgebrochen", Colors.YELLOW, self.opts.quiet)

        if not self.opts.builddir.is_dir():
            return
        installed = installed_versions_all()
        stale_dirs = sorted(
            d for d in self.opts.builddir.iterdir()
            if d.is_dir() and (force or d.name not in installed)
        )
        if not stale_dirs:
            msg("Kein pachuli-Build-Cache zu bereinigen", quiet=self.opts.quiet)
            return
        label = "alle" if force else "nicht mehr installierte"
        msg(
            f"{label} Build-Ordner in {self.opts.builddir} gefunden ({len(stale_dirs)}): "
            f"{', '.join(d.name for d in stale_dirs)}",
            Colors.BLUE, self.opts.quiet,
        )
        if yesno("pachuli-Build-Cache jetzt bereinigen", self.opts.noconfirm):
            for d in stale_dirs:
                shutil.rmtree(d, ignore_errors=True)
            msg("pachuli-Build-Cache bereinigt", Colors.GREEN, self.opts.quiet)
        else:
            msg("Build-Cache-Bereinigung übersprungen", quiet=self.opts.quiet)

    # -- Verwaiste Abhängigkeiten entfernen (-Yc) --------------------------

    def clean_orphans(self) -> None:
        """Entspricht `yay -Yc` bzw. dem klassischen
        `pacman -Rns $(pacman -Qtdq)`: findet und entfernt verwaiste
        Abhängigkeiten - als Fremdabhängigkeit installierte Pakete, die
        von keinem anderen installierten Paket mehr benötigt werden."""
        result = subprocess.run(["pacman", "-Qtdq"], capture_output=True, text=True)
        orphans = [line for line in result.stdout.splitlines() if line.strip()]
        if not orphans:
            msg("no unneeded packages found", quiet=self.opts.quiet)
            return
        msg(
            f"{len(orphans)} verwaiste Abhängigkeit(en) gefunden: {', '.join(orphans)}",
            Colors.BLUE, self.opts.quiet,
        )
        if not yesno(f"Verwaiste Abhängigkeiten entfernen ({', '.join(orphans)})", self.opts.noconfirm):
            msg("Abgebrochen", quiet=self.opts.quiet)
            return
        cmd = ["pacman", "-Rns", *orphans]
        if self.opts.noconfirm:
            cmd.append("--noconfirm")
        result = escalate(cmd, self.opts)
        if result.returncode != 0:
            raise PachuliError("Entfernen der verwaisten Abhängigkeiten fehlgeschlagen", 1)


# --------------------------------------------------------------------------
# Systemvoraussetzungen prüfen
# --------------------------------------------------------------------------

def check_requirements() -> None:
    if os.geteuid() == 0:
        die("do not run pachuli as root")
    if not (shutil.which("makepkg") and shutil.which("pacman")):
        die("pachuli only supports systems that use pacman as their package manager")
    if not (shutil.which("su")):
        die("pachuli requires the following packages: su\n\n\toptional packages: git sudo doas pacman-contrib")


# --------------------------------------------------------------------------
# CLI (pacman/yay-artige Syntax: eine Operation + stapelbare Modifikatoren)
# --------------------------------------------------------------------------
#
# Statt einzelner argparse-Flags wie -s/-u/-i/-c/-r übernimmt pachuli hier
# das Parsing-Modell von pacman/yay: genau EINE Grossbuchstaben-Operation
# (-S = Sync/Install, -R = Remove, -Q = Query) plus optionale, stapelbare
# Kleinbuchstaben-Modifikatoren, z.B.:
#
#   pachuli -Ss firefox     Suche (S + Modifikator s)
#   pachuli -S paket        Installation (S ohne Modifikator)
#   pachuli -Su             Update aller AUR-Pakete, Repos ohne DB-Refresh (S + u)
#   pachuli -Syu            wie -Su, zusätzlich normaler Repo-DB-Refresh
#   pachuli -Syyu           wie -Syu, Repo-DB-Refresh erzwungen
#   pachuli -R paket        Entfernen
#   pachuli -Rns paket      Entfernen inkl. Konfigurationsdateien
#   pachuli -Qu             Liste verfügbarer Updates (name alt -> neu, wie yay -Qu)
#   pachuli -Qu -q          wie -Qu, aber nur nackte Zahlen (für Statuszeilen)
#   pachuli -Qi [paket ...] Detailinfos zu installierten Paketen (pacman -Qi)
#   pachuli -Qii            wie -Qi, zusätzlich Backup-Dateien/Änderungsstatus
#   pachuli -Si paket       Sync-/AUR-Paketinfo (pacman -Si, plus AUR-Fallback)
#   pachuli -Sc / -Scc      Paket-Cache leeren (einfach/komplett), inkl.
#                           pachulis eigenem AUR-Build-Cache
#   pachuli -Yc             verwaiste Abhängigkeiten suchen und entfernen
#                           (wie yay -Yc, entspricht pacman -Rns $(pacman -Qtdq))
#
# -Q unterstützt neben 'u' (Updates) bewusst nur noch 'i'/'ii' (Info) als
# weiteren Modifikator, jeweils mit echtem pacman/yay-Ausgabeformat als
# Standard - für alles darüber hinaus (z.B. das Auflisten ALLER installierten
# Pakete ohne Filterung) bitte weiterhin `pacman -Q` direkt nutzen.

LONG_TO_SHORT = {
    "sync": "S", "remove": "R", "query": "Q", "yay": "Y",
    "search": "s", "update": "u", "refresh": "y",
    "aur-only": "a", "gui": "g", "view": "v", "debug": "d",
    "quiet": "q", "noconfirm": "N",
    "purge": "n", "nosave": "n", "pkgbuild": "p",
}
WORD_FLAGS = {"devel", "cleanbuild", "no-session"}  # nur als --lang-flags verfügbar, kein Kurzbuchstabe
# 'i' (Info: -Qi/-Qii, -Si) und 'c' (Clean: -Sc/-Scc, -Yc) werden wie 'y'
# separat gezählt (i_count/c_count), um zwischen einfacher und doppelter
# Angabe zu unterscheiden (-Qi vs. -Qii, -Sc vs. -Scc) - siehe parse_pachuli_args.
SHORT_CHARS = set("SRQYUsuynagvdqNicp")

USAGE = """usage: pachuli {-S | -R | -Q | -Y} [optionen] [ziel ...]
       pachuli <begriff ...>   (bare-modus, siehe unten)

operationen (genau eine erforderlich, ausser im bare-modus):
  -S            Sync: Pakete suchen/installieren/aktualisieren/Info/Cache leeren
  -R            Remove: Pakete entfernen
  -Q            Query: Modifikatoren 'u' (Updates) oder 'i'/'ii' (Info)
  -Y            Yay-artige Zusatzfunktionen: nur mit Modifikator 'c' unterstützt
  -U            Upgrade/Install: lokale Paketdatei(en) (*.pkg.tar.*) installieren

bare-modus (wie 'yay <begriff>'):
  pachuli <begriff ...>   Suche wie -Ss, fragt danach per Nummer(n) ab,
                          welche Treffer direkt installiert werden sollen
                          (z.B. "1 3", "1-3", "^4", "all", leer = keine)

häufige kombinationen:
  -Ss <begriff>     im AUR und den Repos suchen
  -S <paket ...>    Paket(e) installieren
  -Su [paket ...]   Updates prüfen, Repos OHNE Datenbank-Refresh
  -Syu              wie -Su, zusätzlich normaler Repo-DB-Refresh
  -Syyu             wie -Syu, Repo-DB-Refresh erzwungen
  -Si <paket ...>   Sync-/AUR-Info zu (noch) nicht installierten Paketen
  -Sp <paket ...>   PKGBUILD anzeigen, ohne zu bauen/installieren
  -Sc               Paket-Cache leeren (nicht mehr installierte Versionen)
  -Scc              Paket-Cache komplett leeren (auch installierte Pakete)
  -U <datei ...>    lokale Paketdatei(en) installieren (wie pacman -U)
  -R <paket ...>    Paket(e) entfernen
  -Rns <paket ...>  Paket(e) inkl. Konfigurationsdateien entfernen
  -Qu               verfügbare Updates auflisten (name alt -> neu, wie yay -Qu)
  -Qu -q            wie -Qu, aber nur nackte Zahlen (für Statuszeilen)
  -Qi [paket ...]   Detailinfos zu installierten Paketen (leer = alle)
  -Qii [paket ...]  wie -Qi, zusätzlich Backup-Dateien und deren Status
  -Yc               verwaiste Abhängigkeiten suchen und entfernen (wie yay -Yc)

modifikatoren:
  a   --aur-only         nur AUR berücksichtigen (mit -S/-Q)
  i   --info             Info anzeigen (-Qi/-Qii installiert, -Si Sync/AUR)
  c   --clean            Cache leeren (-Sc/-Scc) bzw. verwaiste Abh. (-Yc)
  p   --pkgbuild         PKGBUILD abrufen und ausgeben, ohne zu bauen (mit -S)
  n   --nosave, --purge  bei -R: Konfigurationsdateien mitentfernen

weitere optionen:
  -v, --view        PKGBUILD vor dem Bauen ansehen/bearbeiten
  -N, --noconfirm   keine Rückfragen stellen
  -g, --gui         pkexec statt sudo/doas verwenden (eine einzige Authentifizierung
                    pro Lauf, auch für makepkg - siehe --no-session)
  -d, --debug       Debug-Ausgabe aktivieren
  -q, --quiet       Statusmeldungen unterdrücken
  --devel           VCS-/Devel-Pakete auf neue Commits prüfen (mit -Su)
  --cleanbuild      makepkg mit -C bauen (frischer Build)
  --no-session      mit -g: pkexec pro Befehl statt einer gemeinsamen Rechte-Sitzung
  --builddir PATH   Build-Verzeichnis festlegen
  --version         Version anzeigen
  -h, --help        diese Hilfe anzeigen

datenbank-refresh (pacman-treu):
  -Su    kein automatischer Sync, nur Upgrade aus lokalem Cache
  -Syu   normaler Sync (nur falls Datenbank veraltet ist) + Upgrade
  -Syyu  erzwungener Sync (auch wenn Datenbank aktuell aussieht) + Upgrade
"""


@dataclass
class ParsedArgs:
    action: str  # "install_local"|"search"|"install"|"update"|"count"|"remove"|"combined"|
                 # "sync_info"|"query_info"|"clean_cache"|"clean_orphans"
    packages: list[str]
    cli_flags: set  # enthält Kurzbuchstaben (z.B. "a","N",...) und Worte ("devel","cleanbuild")
    builddir: Path | None
    purge: bool
    refresh_level: int = 0  # Anzahl 'y' (0 = kein Sync, 1 = -Sy, 2+ = -Syy erzwungen)
    info_level: int = 0  # Anzahl 'i' (1 = -Qi/-Si, 2+ = -Qii)
    clean_level: int = 0  # Anzahl 'c' (1 = -Sc, 2+ = -Scc)


def parse_pachuli_args(argv: list[str]) -> ParsedArgs:
    """Pacman/yay-artiges Getopt-Parsing: Operation (S/R/Q) + Modifikatoren,
    beliebig stapel- oder trennbar (-Rns == -R -n -s), plus --lang-optionen."""
    cli_flags: set = set()
    packages: list[str] = []
    builddir: Path | None = None
    stop_parsing = False
    y_count = 0  # separat gezählt, da -Syy (zweifaches y) sich von -Sy unterscheidet
    i_count = 0  # separat gezählt, da -Qii (zweifaches i) sich von -Qi unterscheidet
    c_count = 0  # separat gezählt, da -Scc (zweifaches c) sich von -Sc unterscheidet

    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]

        if stop_parsing:
            packages.append(tok)
            i += 1
            continue

        if tok == "--":
            stop_parsing = True
            i += 1
            continue

        if tok in ("-h", "--help"):
            print(USAGE)
            raise SystemExit(0)
        if tok == "--version":
            print(f"pachuli {VERSION}")
            raise SystemExit(0)

        if tok.startswith("--") and len(tok) > 2:
            name = tok[2:]
            value = None
            if "=" in name:
                name, _, value = name.partition("=")
            if name == "builddir":
                if value is None:
                    i += 1
                    if i >= n:
                        die("--builddir erwartet einen Pfad")
                    value = argv[i]
                builddir = Path(value).expanduser()
            elif name == "refresh":
                cli_flags.add("y")
                y_count += 1
            elif name == "info":
                cli_flags.add("i")
                i_count += 1
            elif name == "clean":
                cli_flags.add("c")
                c_count += 1
            elif name in WORD_FLAGS:
                cli_flags.add(name)
            elif name in LONG_TO_SHORT:
                cli_flags.add(LONG_TO_SHORT[name])
            else:
                die(f"unbekannte Option '--{name}' (siehe pachuli --help)")
            i += 1
            continue

        if tok.startswith("-") and len(tok) > 1:
            for ch in tok[1:]:
                if ch not in SHORT_CHARS:
                    die(f"unbekannte Option '-{ch}' (siehe pachuli --help)")
                cli_flags.add(ch)
                if ch == "y":
                    y_count += 1
                elif ch == "i":
                    i_count += 1
                elif ch == "c":
                    c_count += 1
            i += 1
            continue

        packages.append(tok)
        i += 1

    operations = cli_flags & {"S", "R", "Q", "Y", "U"}
    if len(operations) == 0:
        if packages:
            # Bare-Modus, analog zu `yay <begriff>`: Suche + anschliessende
            # interaktive Auswahl der zu installierenden Pakete per Nummer.
            return ParsedArgs(
                action="combined",
                packages=packages,
                cli_flags=cli_flags,
                builddir=builddir,
                purge="n" in cli_flags,
                refresh_level=y_count,
                info_level=i_count,
                clean_level=c_count,
            )
        die("keine Operation angegeben (-S, -R, -Q, -Y oder -U erforderlich, siehe pachuli --help)")
    if len(operations) > 1:
        die("nur eine Operation (-S, -R, -Q, -Y oder -U) darf angegeben werden")
    operation = operations.pop()

    if operation == "U":
        action = "install_local"
    elif operation == "S":
        modes = []
        if "s" in cli_flags:
            modes.append("s")
        if "i" in cli_flags:
            modes.append("i")
        if "c" in cli_flags:
            modes.append("c")
        if "p" in cli_flags:
            modes.append("p")
        if "u" in cli_flags or "y" in cli_flags:
            modes.append("u")
        if len(modes) > 1:
            die("die Modifikatoren s/u/i/c/p (Suche/Update/Info/Cache-Clean/PKGBUILD) schliessen sich bei -S gegenseitig aus")
        if "s" in cli_flags:
            action = "search"
        elif "i" in cli_flags:
            action = "sync_info"
        elif "c" in cli_flags:
            action = "clean_cache"
        elif "p" in cli_flags:
            action = "get_pkgbuild"
        elif "u" in cli_flags or "y" in cli_flags:
            action = "update"
        else:
            action = "install"
    elif operation == "R":
        action = "remove"
    elif operation == "Q":
        if "u" in cli_flags and "i" in cli_flags:
            die("-Qu und -Qi/-Qii schliessen sich gegenseitig aus")
        if "i" in cli_flags:
            action = "query_info"
        elif "u" in cli_flags:
            action = "count"
        else:
            die("von -Q wird nur 'pachuli -Qu', '-Qi' oder '-Qii' unterstützt (siehe pachuli --help)")
    else:  # Y
        if "c" not in cli_flags:
            die("von -Y wird nur 'pachuli -Yc' unterstützt (verwaiste Abhängigkeiten entfernen, siehe pachuli --help)")
        action = "clean_orphans"

    return ParsedArgs(
        action=action,
        packages=packages,
        cli_flags=cli_flags,
        builddir=builddir,
        purge="n" in cli_flags,
        refresh_level=y_count,
        info_level=i_count,
        clean_level=c_count,
    )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Interne Modi der Rechte-Sitzung (nicht für den direkten Aufruf gedacht)
    if argv and argv[0] == "--session-helper":
        return _session_helper_main(argv[1:])
    if argv and argv[0] == "--session-run":
        return _session_client_main(argv[1:])
    try:
        parsed = parse_pachuli_args(argv)
    except PachuliError as exc:
        return exc.code

    config = load_config()

    def resolve(flag, config_key: str, builtin_default: bool) -> bool:
        """CLI-Flag (falls gesetzt) > Konfigdatei-Wert > eingebauter Standard."""
        if flag in parsed.cli_flags:
            return True
        if config_key in config:
            return config[config_key]
        return builtin_default

    builddir = parsed.builddir if parsed.builddir is not None else config.get("builddir", DEFAULT_BUILD_DIR)

    # noview ist das Gegenteil von -v/--view: Standard ist "an" (kein
    # Ansehen des PKGBUILD), -v schaltet es aus. CLI hat Vorrang vor der
    # Konfigdatei, die wiederum vor dem eingebauten Standard (True).
    if "v" in parsed.cli_flags:
        noview = False
    elif "noview" in config:
        noview = config["noview"]
    else:
        noview = True

    opts = Options(
        auronly=resolve("a", "auronly", False),
        noconfirm=resolve("N", "noconfirm", False),
        noview=noview,
        gui=resolve("g", "gui", False),
        debug=resolve("d", "debug", False),
        quiet=resolve("q", "quiet", False),
        devel=resolve("devel", "devel", False),
        cleanbuild=resolve("cleanbuild", "cleanbuild", False),
        # --no-session > Konfigdatei (session = false) > Standard (an)
        session=("no-session" not in parsed.cli_flags) and config.get("session", True),
        builddir=builddir,
        refresh=parsed.refresh_level,
    )

    if opts.debug:
        print(f"# debug: parsed={parsed}", file=sys.stderr)
        print(f"# debug: config={config}", file=sys.stderr)
        print(f"# debug: opts={opts}", file=sys.stderr)

    # -Qu liefert bewusst nur eine nackte Zahl (für Statusleisten, Skripte
    # etc.) - dort keine zusätzliche Meldung ausgeben, die Installation
    # der Completions läuft aber still im Hintergrund trotzdem mit.
    ensure_completions_installed(quiet=opts.quiet or parsed.action == "count")

    try:
        if not parsed.packages and parsed.action not in (
            "update", "count", "query_info", "clean_cache", "clean_orphans",
        ):
            die(f"no targets specified for {parsed.action}")

        check_requirements()
        pac = Pachuli(opts)

        if parsed.action == "search":
            pac.search(parsed.packages)
        elif parsed.action == "combined":
            selected = pac.search(parsed.packages, interactive=True)
            if not selected:
                msg("Keine Pakete zur Installation ausgewählt", quiet=opts.quiet)
            else:
                repo_pkgs, aur_pkgs = classify_packages(selected)
                if opts.debug:
                    print(f"# debug: repo_pkgs={repo_pkgs} aur_pkgs={aur_pkgs}", file=sys.stderr)
                pac.install(repo_pkgs, aur_pkgs)
        elif parsed.action == "update":
            pac.update(parsed.packages, count_only=False)
        elif parsed.action == "count":
            if not shutil.which("checkupdates") and not opts.auronly:
                die("-Qu ohne -a/--aur-only benötigt das Paket 'pacman-contrib'")
            pac.update(parsed.packages, count_only=True)
        elif parsed.action == "install":
            if opts.auronly:
                # -a/--aur-only: baue gezielt aus dem AUR, auch wenn ein
                # gleichnamiges Paket zusätzlich in einem Sync-Repo
                # existiert - klassifiziere hier bewusst NICHT über
                # classify_packages() (das würde wie ohne -a immer das
                # Repo bevorzugen). Ohne das hier würde pac.install()
                # unten schlicht mit "targets given are official
                # packages" abbrechen, sobald ein Ziel auch im Repo
                # bekannt ist - -a hätte also nie etwas bewirkt.
                repo_pkgs, aur_pkgs = [], list(parsed.packages)
            else:
                repo_pkgs, aur_pkgs = classify_packages(parsed.packages)
            if opts.debug:
                print(f"# debug: repo_pkgs={repo_pkgs} aur_pkgs={aur_pkgs}", file=sys.stderr)
            pac.install(repo_pkgs, aur_pkgs)
        elif parsed.action == "get_pkgbuild":
            for pkg in parsed.packages:
                print(pac.get_pkgbuild_text(pkg))
        elif parsed.action == "install_local":
            pac.install_local(parsed.packages)
        elif parsed.action == "remove":
            pac.remove(parsed.packages, purge=parsed.purge)
        elif parsed.action == "sync_info":
            pac.sync_info(parsed.packages)
        elif parsed.action == "query_info":
            pac.query_info(parsed.packages, extended=parsed.info_level >= 2)
        elif parsed.action == "clean_cache":
            pac.clean_cache(force=parsed.clean_level >= 2)
        elif parsed.action == "clean_orphans":
            pac.clean_orphans()

    except PachuliError as exc:
        return exc.code
    except KeyboardInterrupt:
        print("^C")
        return 130

    return 0


if __name__ == "__main__":
    sys.exit(main())
