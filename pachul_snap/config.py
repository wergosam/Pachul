"""Konfiguration (/etc/pachul-snap.conf, TOML)."""

from dataclasses import dataclass, field, fields
from fnmatch import fnmatch
from pathlib import Path
import sys
import tomllib

CONFIG_PATH = Path("/etc/pachul-snap.conf")
CRITICAL_DEFAULT = [
    "linux", "linux-lts", "linux-zen", "linux-hardened", "linux[0-9]*", "linux-firmware*",
    "systemd", "systemd-libs", "glibc", "mesa", "nvidia*", "grub", "mkinitcpio", "dracut",
    "pacman",
]


@dataclass
class Config:
    mode: str = "critical"            # always | critical | never
    critical: list[str] = field(default_factory=lambda: list(CRITICAL_DEFAULT))
    threshold: int = 30               # ab so vielen Paketen gilt ein Update als kritisch (0 = aus)
    dedupe_minutes: int = 10          # jüngerer Snapshot wird immer wiederverwendet
    reuse_minutes: int = 720          # nur Timeshift: wiederverwenden, wenn seither kein Paket geändert wurde
    keep: int = 5                     # eigene Snapshots behalten (0 = nie aufräumen)
    min_free_gb: int = 5
    on_error: str = "abort"           # abort | continue

    def matches(self, packages: list[str]) -> list[str]:
        return [p for p in packages if any(fnmatch(p, pat) for pat in self.critical)]


def load_config(path: Path | None = None) -> Config:
    path = path or CONFIG_PATH
    cfg = Config()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return cfg
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"pachul-snap: {path} unlesbar, es gelten die Vorgaben: {exc}", file=sys.stderr)
        return cfg

    for f in fields(Config):
        if f.name not in raw:
            continue
        value = raw[f.name]
        if type(value) is type(getattr(cfg, f.name)):
            setattr(cfg, f.name, value)
        else:
            print(f"pachul-snap: Wert für '{f.name}' hat den falschen Typ, ignoriert.", file=sys.stderr)
    if cfg.mode not in ("always", "critical", "never"):
        cfg.mode = "critical"
    if cfg.on_error not in ("abort", "continue"):
        cfg.on_error = "abort"
    return cfg
