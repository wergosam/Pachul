<div align="center">

<img src="screenshots/pachul01.webp" width="72" alt="Pachul Icon"/>

# Pachul

**A modern, graphical package manager for Arch Linux, Manjaro, Debian/Ubuntu, Fedora and openSUSE**
**Ein moderner, grafischer Paketmanager für Arch Linux, Manjaro, Debian/Ubuntu, Fedora und openSUSE**

[![License: GPL v2](https://img.shields.io/badge/License-GPLv2-blue.svg)](https://www.gnu.org/licenses/old-licenses/gpl-2.0)
[![Platform](https://img.shields.io/badge/Platform-Arch%20%7C%20Debian%2FUbuntu%20%7C%20Fedora%20%7C%20openSUSE-1793D1)](https://archlinux.org)
[![AUR](https://img.shields.io/badge/AUR-available-5277C3)](https://aur.archlinux.org)
[![GTK4](https://img.shields.io/badge/GTK-4-4A90D9)](https://gtk.org)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB)](https://www.python.org)
[![Languages](https://img.shields.io/badge/i18n-EN%20%7C%20DE%20%7C%20FR%20%7C%20IT%20%7C%20ES%20%7C%20PT--BR-success)](#-language--sprache)

**[English](#-english)** · **[Deutsch](#-deutsch)**

</div>

---

<a id="-english"></a>
# 🇬🇧 English

## Table of Contents

- [Overview](#overview)
- [Screenshots](#screenshots)
- [Features](#features)
- [Installation](#installation)
- [Usage](#usage)
- [Background Update Notifications](#background-update-notifications)
- [Language](#language)
- [Project Structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [License](#license)

---

## Overview

Pachul is a clean, fast GTK4 / libadwaita **multi-distro package manager** with a graphical front end for `pacman` and the AUR on Arch/Manjaro, `apt` on Debian/Ubuntu, `dnf`/`dnf5` on Fedora, and `zypper` on openSUSE. The distro family is detected automatically at startup, so the same app searches, installs, updates and manages packages on any of them without touching the terminal — while still giving you full, transparent control: every privileged action runs through a visible terminal panel, so you always see exactly what command is being executed. Optional native bindings (`python-apt`, `python3-dnf`, `python3-libdnf5`) are used automatically when available for a large speed boost on top of the CLI-based path.

On Arch/Manjaro, AUR packages are handled through `yay`, `paru`, `pikaur`, or [**pachuli**](#pachuli) — a minimal custom AUR helper described below — whichever is available; the choice is auto-detected or configurable in Preferences.

Arch-only tools (Mirror Rater, PKGBUILD viewer, Arch news check, the `pacman.conf` repo editor) only appear on Arch/Manjaro; on other distros their native equivalents are used instead (third-party repo management, native downgrade commands, etc. — see [Features](#features)), or they're simply hidden rather than shown greyed-out.

Pachul follows the GNOME Human Interface Guidelines and adapts automatically to your system's light or dark style.

**Repository:** [github.com/wergosam/Pachul](https://github.com/wergosam/Pachul)

---

## Screenshots

<table>
<tr>
<td align="center">
<img src="screenshots/pachul01.webp" alt="Pachul – Package Search" width="520"/><br/>
<sub>Deutsch</sub>
</td>
<td align="center">
<img src="screenshots/pachul02.webp" alt="Pachul – Tools Menu" width="520"/><br/>
<sub>Englisch</sub>
</td>
</tr>
<tr>
<td align="center">
<img src="screenshots/pachul03.webp" alt="Pachul – Package Search" width="520"/><br/>
<sub>Francais</sub>
</td>
<td align="center">
<img src="screenshots/pachul04.webp" alt="Pachul – Tools Menu" width="520"/><br/>
<sub>Italian</sub>
</td>
</tr>
</table>

---

## Features

### Package management
- **Multi-distro backend** — Arch/Manjaro (`pacman`/AUR), Debian/Ubuntu (`apt`), Fedora (`dnf`/`dnf5`) and openSUSE (`zypper`), auto-detected; optional native bindings (`python-apt`, `python3-dnf`, `python3-libdnf5`) speed things up further where available (package-info lookups up to ~30× faster on Debian/Ubuntu), with a transparent fallback to the CLI-based path if anything goes wrong
- **Search** official repositories and the AUR simultaneously, with live result counts
- **Browse** packages by repository: `core`, `extra`, `multilib`, `aur`, `chaotic-aur`, and any other repo configured in `pacman.conf` — each gets its own sidebar filter and badge automatically
- **Installed packages** — view, filter and manage everything on your system
- **AUR / Foreign** packages tracked separately, with source clearly badged
- **AUR package metadata** — vote count, popularity, maintainer and out-of-date status, pulled live from the AUR RPC API and shown right in the detail panel
- **Update manager** — see all available updates at a glance and upgrade in one click, or one at a time, with a live percentage progress bar during the operation, parsed straight from the package manager's own output
- **Multi-select batch actions** — tick packages via checkbox and install, remove, hold, or mark them all as explicit/dependency in one batch; the selection survives search and filter changes
- **Downgrade on every distro** — reinstall an older cached `.deb`/`.rpm`/pacman package, or on Debian/Ubuntu any version still resolvable via `apt-cache madison`, through each distro's native downgrade command (`apt-get install --allow-downgrades`, `dnf downgrade`, `zypper install --oldpackage`, or a cached package under `/var/cache/pacman/pkg` on Arch)
- **Detail panel** — description, dependencies, size, install reason, build/install dates, and full raw package-info output for every package

### AUR helpers (Arch/Manjaro) <a id="pachuli"></a>
- **yay, paru, pikaur, or pachuli** — whichever is installed is auto-detected and used for AUR search, install, update and remove; the preference order (or an explicit choice) is configurable in Preferences → AUR Helper
- **pachuli** — a minimal, dependency-free custom AUR helper (`pachuli.py`, pacman/yay-style CLI) covering search, install, update and remove for the AUR, plus a plain-text PKGBUILD preview without building (`-Sp`) and a way to force an AUR build even when a same-named package also exists in a repo (`-a`/`--aur-only`). When present, it's preferred over yay/paru/pikaur; unlike them, its own privilege escalation goes through `pkexec` (`-g`) for a native graphical prompt instead of an internal `sudo` call. **All AUR updates run through pachuli**, whatever the "AUR Helper" preference says, and need only **one authentication per run**: pachuli starts a small root helper through a single `pkexec` and routes the repo upgrade, makepkg's dependency installs/removals and the final `pacman -U` through it (makepkg is pointed at it via a temporary `PACMAN_AUTH`). The helper accepts requests only from the running pachuli (checked via UID and process ancestry), allows makepkg nothing but dependency installs/removals (so a PKGBUILD can't use it to get root), and exits with pachuli; `--no-session` (or `session = false` in `~/.config/pachuli/config`) falls back to one `pkexec` per command. If Pachul finds a local `pachuli.py` next to its own files but not yet on your `PATH`, Preferences offers a one-click system-wide install
- **AUR-ahead-of-repo banner** — flags a package where the AUR version is newer than the one in a sync repo, with a one-click override to build from the AUR anyway

### Tools
- Sync Databases (`F5`)
- Check for Updates (`Strg+U` / `Ctrl+U`)
- **File → Package Search** — find out which package owns a given file path, via `pacman -Fx` (offers a one-click files-database sync if it's missing)
- **Find Fastest Mirrors** — geo-aware ranking via `rate-mirrors`, with sort order, HTTPS-only filter, automatic backup and configurable mirror count
- Find Orphans — bulk-remove packages that are no longer required by anything
- Clean Cache
- **Third-party repository management** — inspect and toggle enabled repos; edit `pacman.conf` directly on Arch, or add/remove **PPAs** (Debian/Ubuntu, including modern deb822 `.sources` files), **COPR** (Fedora) and **OBS repositories** (openSUSE) on other distros
- View / Merge Config Files (`.pacnew` / `.pacsave`) with a side-by-side diff view
- Package History
- System Info — OS, kernel, hardware, package counts and cache size at a glance
- Export / Import Package Lists — great for reproducing a setup on a new machine
- **Backup (rsync)** — back up folders to another drive with `rsync`: in *snapshot* mode every run becomes a dated, browsable copy in which unchanged files are hard-linked (they take no extra space) and old backups are pruned automatically; in *mirror* mode one copy is kept current. Includes presets for home/system backups, exclude patterns, restore of everything or a single file/folder (to its original place — replaced files are kept in `~/.local/share/pachul/restore-undo` — or to another folder), a test run, optional administrator rights via `pkexec`, and an optional `systemd --user` timer. Safety nets: only empty or Pachul-created folders are used as destination, unmounted USB drives are detected, and a backup is only finalised (and old ones pruned) after rsync succeeded. Also usable without the GUI: `python3 rsyncbackup.py --help`
- **Install Local Package…** — manually install a downloaded file: a built Arch package (`*.pkg.tar.*`, detected by its `.PKGINFO`) via `pacman -U`, a source tarball with a `PKGBUILD` (e.g. an AUR snapshot `.tar.gz`) via `makepkg` + `pacman -U` — the PKGBUILD is shown for review first and nothing is unpacked until you confirm — a `.deb` / `.rpm` on Debian/Ubuntu / Fedora/openSUSE, or a Flatpak bundle (`.flatpak`) / reference (`.flatpakref`), installed per user via `flatpak install --user`
- View PKGBUILD (AUR) before installing
- Hold / Unhold Selected Packages (via `IgnorePkg`)
- Mark Selected as Explicit or as Dependency
- Arch Linux news check before system upgrades, so you never miss a manual-intervention notice

### Safety & recovery
- **Pre-upgrade snapshots** — optionally create a Timeshift or Snapper snapshot automatically before every system upgrade, as a safety net if something goes wrong (off by default, since Timeshift's rsync mode can be slow)
- **GPG signature-failure recovery** — recognizes unknown-key and outdated-keyring errors across `pacman`, `apt`, `dnf` and `zypper` alike, and offers a one-click **Import & Retry** or **Update Keyring & Retry** fix
- **Stale database-lock recovery** — detects a locked package database, confirms (via `fuser`) nothing is genuinely still using it, and offers a one-click **Remove Lock & Retry** fix — works across `pacman`, `apt`, `dnf` and `zypper`
- Confirmation dialogs before destructive actions (configurable)

### Quality of life
- **Background update checks** — an optional `systemd --user` timer checks for updates and sends a desktop notification even while Pachul is closed
- **Multi-language interface** — English, German, French and Italian, switchable in Preferences
- **Keyboard shortcuts** for all common actions
- Light and dark theme support, following your system style automatically

---

## Installation

### From the AUR (Arch / Manjaro)

```bash
yay -S pachul
```

### Manual (from source, any supported distro)

Works the same way on Arch/Manjaro, Debian/Ubuntu, Fedora and openSUSE — Pachul detects the distro family automatically at startup:

```bash
git clone https://github.com/wergosam/Pachul.git
cd Pachul
python3 app.py
```

**Dependencies:**

| Package | Purpose |
|---------|---------|
| `python` ≥ 3.10 | Runtime |
| `python-gobject` | GTK4 / Adwaita Python bindings |
| `gtk4` | GUI toolkit |
| `libadwaita` | GNOME-style widgets and theming |
| `pacman` (Arch) / `apt` (Debian, Ubuntu) / `dnf` (Fedora) / `zypper` (openSUSE) | Package backend, whichever matches your distro |
| `yay`, `paru`, `pikaur` or `pachuli` | AUR support on Arch (optional, auto-detected; see [AUR helpers](#pachuli)) |
| `python-apt` / `python3-dnf` or `python3-libdnf5` | Optional native bindings for faster package operations on Debian/Ubuntu or Fedora (falls back to CLI automatically if absent) |
| `rate-mirrors` | Mirror ranking on Arch (optional) |
| `rsync` | Backup tool (optional) |
| `timeshift` or `snapper` | Pre-upgrade snapshot safety net (optional, either one) |
| `systemd` | Background update-check timer (optional) |

---

## Usage

| Action | Shortcut |
|--------|----------|
| Focus Search | `Strg+F` / `Ctrl+F` |
| Sync Databases | `F5` |
| Refresh List | `Strg+R` / `Ctrl+R` |
| Check for Updates | `Strg+U` / `Ctrl+U` |
| Preferences | `Strg+,` / `Ctrl+,` |
| Keyboard Shortcuts | `Strg+?` / `Ctrl+?` |
| Quit | `Strg+Q` / `Ctrl+Q` |

---

## Background Update Notifications

Enable **Run background update checks** in Preferences to install a `systemd --user` timer (`pachul-update-check`). It runs headlessly on a schedule (no GTK dependency in this code path) and sends a desktop notification via `notify-send` when updates are available — even if Pachul itself isn't running.

The check interval — **hourly**, **every 6 hours**, or **daily** — is configurable in Preferences alongside the toggle.

### Tray icon

For a persistent, always-visible indicator instead of (or alongside) the popup notification, `pachul-tray` shows a system-tray icon reflecting the current update status — the normal Pachul icon when the system is up to date, or a small update-count badge when updates are pending. It starts automatically at login via an autostart entry installed with the package, and its own menu lets you check now, open Pachul, or quit it. It re-checks on the same interval configured above.

Requires `libayatana-appindicator` (optional dependency — install with `sudo pacman -S libayatana-appindicator` if the icon doesn't appear).

---

## Language

Pachul currently ships with **English, German, French and Italian** translations, covering the entire interface: menus, dialogs, toasts, and terminal-panel messages.

Change the interface language under **Preferences → Language**. The choice is saved immediately; the change takes full effect after restarting Pachul.

---

## Project Structure

```
pachul/
├── app.py          # Adw.Application entry point, GActions & accelerators
├── window.py       # Main window: sidebar, list view, detail panel, search page
├── dialogs.py      # Secondary dialogs (repos, mirrors, orphans, history,
│                    #   downgrade, PKGBUILD, pacdiff, preferences, shortcuts, news)
├── models.py       # GObject package model, virtualized ListView, sidebar rows
├── backend.py      # pacman / AUR integration, settings, systemd timer helpers
├── distro.py       # Distro-family detection (Arch / Debian / Fedora / openSUSE)
├── pkgmanager.py   # CLI-based apt / dnf / zypper command & parser layer
├── localpkg.py     # Analysis + install commands for manually chosen package files (.tar.gz, .pkg.tar.*, .deb, .rpm, .flatpak)
├── pkgmanager_native.py  # Optional native bindings (python-apt, python3-dnf/dnf5) with CLI fallback
├── notifier.py     # Headless entry point for the systemd background timer
├── rsyncbackup.py # rsync backup engine + CLI (snapshots, mirror, restore, schedule); no GTK
├── backupdialog.py # GTK front end for rsyncbackup.py (profiles, restore)
├── styles.py       # Application-wide CSS
├── icons.py        # Icon theme handling
├── i18n.py         # Translation loader
├── lang/           # One JSON file per language (DE / FR / IT / ES / PT-BR)
├── screenshots/    # README assets
└── requirements.txt
```

---

## Troubleshooting

- **No AUR results / AUR actions fail** — install `yay`, `paru`, `pikaur`, or your own `pachuli`, or set the helper explicitly in Preferences → AUR Helper.
- **Background notifications never appear** — check the timer is enabled in Preferences, and that `notify-send` (usually part of `libnotify`) is installed.
- **Mirror rating tool missing** — install `rate-mirrors` from the AUR; Pachul offers a one-click install button when it's absent.
- **Language doesn't fully change** — some UI elements are only re-translated after a full restart of Pachul; this is expected.
- **"error: failed to commit transaction (conflicting files)" when installing/reinstalling via `yay`, `paru`, `pachuli`, or plain `pacman -U`** — happens if Pachul was previously installed with `install.sh`: pacman refuses to install a package whose files already exist on disk but aren't owned by any package. Run `sudo pachul-uninstall` first (it removes exactly what `install.sh` put there) — this command ships with the AUR package itself, so no source checkout is needed once Pachul has been installed via AUR at least once; otherwise run `sudo bash uninstall.sh` from a source checkout instead. Then install normally through your AUR helper. Alternatively, without removing anything first: `yay -S pachul --overwrite '*'` (or the equivalent flag for `paru`/`pikaur`) tells pacman to take ownership of the conflicting files instead of refusing.
- **"Failed to lock database" / `db.lck` errors, especially right after every single operation** — usually caused by another package-management daemon running alongside Pachul and briefly re-locking the same database (commonly PackageKit, or on Manjaro, `pamac-daemon` together with its tray icon). Pachul offers an automatic **Remove Lock & Retry** fix for one-off cases, but if it keeps recurring, disable the conflicting service for good, e.g.:
  ```bash
  sudo systemctl mask pamac-daemon
  ```
  and disable its tray-icon autostart if you use Pachul as your primary package manager. To confirm what's actually holding the lock at the moment it happens, run `sudo fuser -v /var/lib/pacman/db.lck`.

Found a bug that isn't covered here? Please [open an issue](https://github.com/wergosam/Pachul/issues).

---

## Contributing

Pull requests are welcome. For major changes, please [open an issue](https://github.com/wergosam/Pachul/issues) first to discuss what you'd like to change.

1. Fork the repository
2. Create your feature branch: `git checkout -b feature/my-feature`
3. Commit your changes: `git commit -m 'Add my feature'`
4. Push to the branch: `git push origin feature/my-feature`
5. Open a Pull Request

New UI strings should be added to every file in `lang/` (the English text is the key). Spanish and Brazilian Portuguese are still incomplete.

---

## License

This project is licensed under the **GNU General Public License v2.0** — see the [LICENSE](https://github.com/wergosam/Pachul/blob/main/LICENSE) file for details.

---

<div align="center">

[⬆ Back to top](#pachul)

</div>

<br>

---

<a id="-deutsch"></a>
# 🇩🇪 Deutsch

## Inhaltsverzeichnis

- [Übersicht](#übersicht)
- [Screenshots](#screenshots-1)
- [Funktionen](#funktionen)
- [Installation](#installation-1)
- [Verwendung](#verwendung)
- [Hintergrund-Update-Benachrichtigungen](#hintergrund-update-benachrichtigungen)
- [Sprache](#sprache)
- [Projektstruktur](#projektstruktur)
- [Fehlerbehebung](#fehlerbehebung)
- [Mitwirken](#mitwirken)
- [Lizenz](#lizenz-1)

---

## Übersicht

Pachul ist ein schlankes, schnelles GTK4- / libadwaita-**Multi-Distro-Paketmanager** mit grafischer Oberfläche für `pacman` und das AUR unter Arch/Manjaro, `apt` unter Debian/Ubuntu, `dnf`/`dnf5` unter Fedora und `zypper` unter openSUSE. Die Distro-Familie wird beim Start automatisch erkannt, sodass dieselbe App auf jeder davon Pakete suchen, installieren, aktualisieren und verwalten kann, ohne das Terminal anzufassen — und behält dabei volle, transparente Kontrolle: Jede privilegierte Aktion läuft über ein sichtbares Terminal-Panel, sodass du immer genau siehst, welcher Befehl ausgeführt wird. Optionale native Bindings (`python-apt`, `python3-dnf`, `python3-libdnf5`) werden automatisch genutzt, wenn vorhanden, und bringen zusätzlich zum CLI-basierten Pfad einen deutlichen Geschwindigkeitsschub.

Unter Arch/Manjaro werden AUR-Pakete über `yay`, `paru`, `pikaur` oder [**pachuli**](#pachuli) abgewickelt — einen minimalistischen eigenen AUR-Helfer, weiter unten beschrieben — je nachdem, was verfügbar ist; die Wahl wird automatisch erkannt oder lässt sich in den Einstellungen festlegen.

Rein Arch-spezifische Werkzeuge (Spiegelserver-Bewertung, PKGBUILD-Ansicht, Arch-News-Prüfung, der `pacman.conf`-Editor) erscheinen nur unter Arch/Manjaro; auf anderen Distros kommen stattdessen deren native Entsprechungen zum Einsatz (Drittanbieter-Repository-Verwaltung, native Downgrade-Befehle usw. — siehe [Funktionen](#funktionen)), oder sie werden schlicht ausgeblendet statt ausgegraut angezeigt.

Pachul folgt den GNOME-Gestaltungsrichtlinien (HIG) und passt sich automatisch an den hellen oder dunklen Stil deines Systems an.

**Repository:** [github.com/wergosam/Pachul](https://github.com/wergosam/Pachul)

---

## Screenshots

<table>
<tr>
<td align="center">
<img src="screenshots/pachul01.webp" alt="Pachul – Paketsuche" width="520"/><br/>
<sub><b>Paketsuche</b> — Offizielle Repos und AUR durchsuchen, mit Live-Paketzahlen</sub>
</td>
<td align="center">
<img src="screenshots/pachul02.webp" alt="Pachul – Werkzeuge-Menü" width="520"/><br/>
<sub><b>Werkzeuge-Menü</b> — Datenbanken synchronisieren, Schnellste Spiegelserver finden, Konfigurationsdateien verwalten und mehr</sub>
</td>
</tr>
</table>

---

## Funktionen

### Paketverwaltung
- **Multi-Distro-Backend** — Arch/Manjaro (`pacman`/AUR), Debian/Ubuntu (`apt`), Fedora (`dnf`/`dnf5`) und openSUSE (`zypper`), automatisch erkannt; optionale native Bindings (`python-apt`, `python3-dnf`, `python3-libdnf5`) beschleunigen zusätzlich, wo verfügbar (Paketinfo-Abfragen auf Debian/Ubuntu bis zu ~30× schneller), mit transparentem Rückfall auf den CLI-basierten Pfad, falls etwas schiefgeht
- **Suche** gleichzeitig in offiziellen Repositorien und im AUR, mit Live-Trefferzahl
- **Durchsuchen** nach Repository: `core`, `extra`, `multilib`, `aur`, `chaotic-aur` sowie jedem weiteren, in `pacman.conf` konfigurierten Repository — jedes erhält automatisch einen eigenen Filter und ein eigenes Badge in der Seitenleiste
- **Installierte Pakete** — alles auf deinem System ansehen, filtern und verwalten
- **AUR / Fremde** Pakete werden separat erfasst, mit klar erkennbarer Herkunfts-Badge
- **AUR-Paketmetadaten** — Stimmenzahl, Popularität, Maintainer und Veraltet-Status, live über die AUR-RPC-API abgerufen und direkt in der Detailansicht angezeigt
- **Update-Verwaltung** — alle verfügbaren Updates auf einen Blick, mit einem Klick alle oder einzeln aktualisieren, mit Live-Fortschrittsbalken in Prozent, direkt aus der Ausgabe des jeweiligen Paketmanagers ausgelesen
- **Mehrfachauswahl-Sammelaktionen** — Pakete per Checkbox ankreuzen und alle zusammen installieren, entfernen, sperren oder als explizit/Abhängigkeit markieren; die Auswahl bleibt auch bei Such-/Filteränderungen erhalten
- **Downgrade auf jeder Distro** — eine ältere zwischengespeicherte `.deb`-/`.rpm`-/Pacman-Paketversion neu installieren, auf Debian/Ubuntu zusätzlich jede über `apt-cache madison` noch auflösbare Version, jeweils über den nativen Downgrade-Befehl der jeweiligen Distro (`apt-get install --allow-downgrades`, `dnf downgrade`, `zypper install --oldpackage`, oder eine zwischengespeicherte Version unter `/var/cache/pacman/pkg` auf Arch)
- **Detailansicht** — Beschreibung, Abhängigkeiten, Grösse, Installationsgrund, Build-/Installationsdatum sowie die vollständige rohe Paketinfo-Ausgabe zu jedem Paket

### AUR-Helfer (Arch/Manjaro) <a id="pachuli-de"></a>
- **yay, paru, pikaur oder pachuli** — was immer installiert ist, wird automatisch erkannt und für AUR-Suche, -Installation, -Aktualisierung und -Entfernung genutzt; die Rangfolge (oder eine feste Wahl) lässt sich unter Einstellungen → AUR-Helfer festlegen
- **pachuli** — ein minimalistischer, abhängigkeitsfreier eigener AUR-Helfer (`pachuli.py`, CLI im pacman-/yay-Stil), der Suche, Installation, Aktualisierung und Entfernung im AUR abdeckt, dazu eine reine PKGBUILD-Textvorschau ohne Bauen (`-Sp`) und eine Möglichkeit, ein AUR-Build gezielt zu erzwingen, auch wenn ein gleichnamiges Paket zusätzlich in einem Repository existiert (`-a`/`--aur-only`). Ist es vorhanden, wird es gegenüber yay/paru/pikaur bevorzugt; anders als diese läuft seine eigene Rechteeskalation über `pkexec` (`-g`) für einen echten grafischen Dialog statt über einen internen `sudo`-Aufruf. **Alle AUR-Updates laufen über pachuli** – unabhängig von der Einstellung „AUR-Helfer“ – und brauchen nur **eine einzige Authentifizierung pro Lauf**: pachuli startet über ein einziges `pkexec` einen kleinen Root-Helfer und leitet Repo-Upgrade, makepkgs Abhängigkeits-Installation/-Entfernung und das abschliessende `pacman -U` darüber (makepkg wird per temporärem `PACMAN_AUTH` darauf umgelenkt). Der Helfer nimmt nur Anfragen des laufenden pachuli an (geprüft über UID und Prozess-Abstammung), erlaubt makepkg ausschliesslich Abhängigkeits-Installation/-Entfernung (ein PKGBUILD kann damit keine Root-Rechte erlangen) und beendet sich mit pachuli; `--no-session` (oder `session = false` in `~/.config/pachuli/config`) schaltet auf ein `pkexec` pro Befehl zurück. Findet Pachul eine lokale `pachuli.py` neben den eigenen Dateien, die aber noch nicht im `PATH` liegt, bieten die Einstellungen eine Ein-Klick-Installation systemweit an
- **AUR-vor-Repo-Banner** — markiert ein Paket, dessen AUR-Version neuer ist als die eines Sync-Repos, mit einem Ein-Klick-Override, es trotzdem aus dem AUR zu bauen

### Werkzeuge
- Datenbanken synchronisieren (`F5`)
- Auf Updates prüfen (`Strg+U`)
- **Datei-→-Paket-Suche** — herausfinden, welches Paket einen bestimmten Dateipfad besitzt, über `pacman -Fx` (bietet bei fehlender Dateien-Datenbank einen Ein-Klick-Sync an)
- **Schnellste Spiegelserver finden** — standortbasiertes Ranking über `rate-mirrors`, mit Sortieroptionen, Nur-HTTPS-Filter, automatischer Sicherung und einstellbarer Anzahl der Spiegelserver
- Waisen finden — nicht mehr benötigte Pakete gesammelt entfernen
- Cache leeren
- **Drittanbieter-Repository-Verwaltung** — aktivierte Repos einsehen und umschalten; unter Arch `pacman.conf` direkt bearbeiten, auf anderen Distros **PPAs** (Debian/Ubuntu, inkl. moderner deb822-`.sources`-Dateien), **COPR** (Fedora) und **OBS-Repositories** (openSUSE) hinzufügen/entfernen
- Konfigurationsdateien anzeigen/zusammenführen (`.pacnew` / `.pacsave`) mit Diff-Ansicht nebeneinander
- Paketverlauf
- Systeminformationen — Betriebssystem, Kernel, Hardware, Paketanzahl und Cache-Grösse auf einen Blick
- Paketlisten exportieren/importieren — praktisch, um ein Setup auf einem neuen Rechner zu reproduzieren
- **Backup (rsync)** — Ordner mit `rsync` auf ein anderes Laufwerk sichern: Im *Snapshot*-Modus wird jeder Lauf zu einer datierten, durchsuchbaren Kopie, in der unveränderte Dateien per Hardlink verknüpft sind (kein zusätzlicher Platz) und alte Backups automatisch entfernt werden; im *Spiegel*-Modus bleibt eine Kopie aktuell. Mit Vorlagen für Home-/System-Backups, Ausschlussmustern, Wiederherstellung von allem oder einzelnen Dateien/Ordnern (an den Originalort — ersetzte Dateien bleiben in `~/.local/share/pachul/restore-undo` erhalten — oder in einen anderen Ordner), Testlauf, optionalen Administratorrechten über `pkexec` und optionalem `systemd --user`-Timer. Sicherheitsnetze: Als Ziel dienen nur leere oder von Pachul angelegte Ordner, nicht eingehängte USB-Laufwerke werden erkannt, und ein Backup wird erst nach erfolgreichem rsync abgeschlossen (und erst dann werden alte entfernt). Auch ohne Oberfläche nutzbar: `python3 rsyncbackup.py --help`
- **Lokales Paket installieren…** — eine heruntergeladene Datei manuell installieren: ein fertiges Arch-Paket (`*.pkg.tar.*`, erkannt an der `.PKGINFO`) per `pacman -U`, ein Quell-Tarball mit `PKGBUILD` (z. B. ein AUR-Snapshot als `.tar.gz`) per `makepkg` + `pacman -U` — das PKGBUILD wird vorher zur Prüfung angezeigt, entpackt wird erst nach deiner Bestätigung — eine `.deb` / `.rpm` unter Debian/Ubuntu bzw. Fedora/openSUSE oder ein Flatpak-Bundle (`.flatpak`) / eine Referenz (`.flatpakref`), pro Benutzer installiert per `flatpak install --user`
- PKGBUILD (AUR) vor der Installation ansehen
- Ausgewählte Pakete sperren/entsperren (über `IgnorePkg`)
- Auswahl als explizit oder als Abhängigkeit markieren
- Arch-Linux-News-Prüfung vor Systemaktualisierungen, damit manuelle Eingriffe nie übersehen werden

### Sicherheit & Wiederherstellung
- **Snapshots vor Upgrades** — optional automatisch einen Timeshift- oder Snapper-Snapshot vor jedem Systemupgrade erstellen, als Sicherheitsnetz falls etwas schiefgeht (standardmässig deaktiviert, da Timeshifts Rsync-Modus langsam sein kann)
- **GPG-Signaturfehler-Behebung** — erkennt unbekannte Schlüssel und veraltete Keyring-Fehler gleichermassen bei `pacman`, `apt`, `dnf` und `zypper` und bietet einen Ein-Klick-Fix „Importieren & erneut versuchen" oder „Keyring aktualisieren & erneut versuchen" an
- **Behebung veralteter Datenbank-Sperren** — erkennt eine gesperrte Paketdatenbank, bestätigt per `fuser`, dass wirklich nichts mehr darauf zugreift, und bietet einen Ein-Klick-Fix „Sperre entfernen & erneut versuchen" an — funktioniert bei `pacman`, `apt`, `dnf` und `zypper`
- Bestätigungsdialoge vor destruktiven Aktionen (einstellbar)

### Komfortfunktionen
- **Hintergrund-Update-Prüfung** — ein optionaler `systemd --user`-Timer prüft auf Updates und sendet eine Desktop-Benachrichtigung, auch wenn Pachul geschlossen ist
- **Mehrsprachige Oberfläche** — Englisch, Deutsch, Französisch und Italienisch, umschaltbar in den Einstellungen
- **Tastenkombinationen** für alle gängigen Aktionen
- Unterstützung für helles und dunkles Design, folgt automatisch dem Systemstil

---

## Installation

### Aus dem AUR (Arch / Manjaro)

```bash
yay -S pachul
```

### Manuell (aus dem Quellcode, auf jeder unterstützten Distro)

Funktioniert gleichermassen auf Arch/Manjaro, Debian/Ubuntu, Fedora und openSUSE — Pachul erkennt die Distro-Familie beim Start automatisch:

```bash
git clone https://github.com/wergosam/Pachul.git
cd Pachul
python3 app.py
```

**Abhängigkeiten:**

| Paket | Zweck |
|---------|---------|
| `python` ≥ 3.10 | Laufzeitumgebung |
| `python-gobject` | GTK4-/Adwaita-Python-Bindings |
| `gtk4` | GUI-Toolkit |
| `libadwaita` | GNOME-typische Widgets und Theming |
| `pacman` (Arch) / `apt` (Debian, Ubuntu) / `dnf` (Fedora) / `zypper` (openSUSE) | Paket-Backend, je nach Distro |
| `yay`, `paru` oder `pikaur` bzw. `pachuli` | AUR-Unterstützung auf Arch (optional, automatisch erkannt; siehe [AUR-Helfer](#pachuli-de)) |
| `python-apt` / `python3-dnf` bzw. `python3-libdnf5` | Optionale native Bindings für schnellere Paketoperationen auf Debian/Ubuntu bzw. Fedora (fällt automatisch auf CLI zurück, falls nicht vorhanden) |
| `rate-mirrors` | Spiegelserver-Bewertung auf Arch (optional) |
| `rsync` | Backup-Werkzeug (optional) |
| `timeshift` oder `snapper` | Snapshot-Sicherheitsnetz vor Upgrades (optional, eines von beiden) |
| `systemd` | Timer für Hintergrund-Update-Prüfung (optional) |

---

## Verwendung

| Aktion | Tastenkombination |
|--------|----------|
| Suche fokussieren | `Strg+F` |
| Datenbanken synchronisieren | `F5` |
| Liste aktualisieren | `Strg+R` |
| Auf Updates prüfen | `Strg+U` |
| Einstellungen | `Strg+,` |
| Tastenkombinationen | `Strg+?` |
| Beenden | `Strg+Q` |

---

## Hintergrund-Update-Benachrichtigungen

Aktiviere **Update-Prüfungen im Hintergrund ausführen** in den Einstellungen, um einen `systemd --user`-Timer (`pachul-update-check`) einzurichten. Dieser läuft nach Zeitplan headless (in diesem Codepfad ohne GTK-Abhängigkeit) und sendet über `notify-send` eine Desktop-Benachrichtigung, sobald Updates verfügbar sind — auch wenn Pachul selbst nicht läuft.

Das Prüfintervall — **stündlich**, **alle 6 Stunden** oder **täglich** — lässt sich zusammen mit dem Schalter in den Einstellungen konfigurieren.

### Tray-Icon

Für eine dauerhaft sichtbare Anzeige statt (oder zusätzlich zu) der Popup-Benachrichtigung zeigt `pachul-tray` ein Tray-Icon mit dem aktuellen Update-Status — das normale Pachul-Icon, wenn das System aktuell ist, oder ein Icon mit kleinem Zähler, wenn Updates anstehen. Es startet automatisch bei der Anmeldung über einen mit dem Paket installierten Autostart-Eintrag; über sein eigenes Menü lässt sich manuell prüfen, Pachul öffnen oder beenden. Es prüft im selben Intervall wie oben konfiguriert.

Benötigt `libayatana-appindicator` (optionale Abhängigkeit — mit `sudo pacman -S libayatana-appindicator` nachinstallieren, falls das Icon nicht erscheint).

---

## Sprache

Pachul wird aktuell mit Übersetzungen in **Englisch, Deutsch, Französisch und Italienisch** ausgeliefert und deckt die gesamte Oberfläche ab: Menüs, Dialoge, Toasts und Terminal-Panel-Meldungen.

Die Sprache lässt sich unter **Einstellungen → Sprache** ändern. Die Auswahl wird sofort gespeichert; die Änderung wirkt sich vollständig nach einem Neustart von Pachul aus.

---

## Projektstruktur

```
pachul/
├── app.py          # Adw.Application-Einstiegspunkt, GActions & Tastenkürzel
├── window.py       # Hauptfenster: Seitenleiste, Listenansicht, Detailansicht, Suchseite
├── dialogs.py      # Alle weiteren Dialoge (Repos, Spiegelserver, Waisen, Verlauf,
│                    #   Downgrade, PKGBUILD, Pacdiff, Einstellungen, Kurzbefehle, News)
├── models.py       # GObject-Paketmodell, virtualisierte ListView, Seitenleisten-Zeilen
├── backend.py      # pacman-/AUR-Integration, Einstellungen, systemd-Timer-Hilfsfunktionen
├── distro.py       # Distro-Familien-Erkennung (Arch / Debian / Fedora / openSUSE)
├── pkgmanager.py   # CLI-basierte Befehls-/Parser-Schicht für apt / dnf / zypper
├── localpkg.py     # Analyse + Installationsbefehle für manuell gewählte Paketdateien (.tar.gz, .pkg.tar.*, .deb, .rpm, .flatpak)
├── pkgmanager_native.py  # Optionale native Bindings (python-apt, python3-dnf/dnf5) mit CLI-Fallback
├── notifier.py     # Headless-Einstiegspunkt für den systemd-Hintergrund-Timer
├── rsyncbackup.py # rsync-Backup-Kern + CLI (Snapshots, Spiegel, Wiederherstellung, Zeitplan); ohne GTK
├── backupdialog.py # GTK-Oberfläche für rsyncbackup.py (Profile, Wiederherstellung)
├── styles.py       # Anwendungsweites CSS
├── icons.py        # Icon-Theme-Verwaltung
├── i18n.py         # Lädt die Übersetzungen
├── lang/           # Eine JSON-Datei je Sprache (DE / FR / IT / ES / PT-BR)
├── screenshots/    # README-Grafiken
└── requirements.txt
```

---

## Fehlerbehebung

- **Keine AUR-Ergebnisse / AUR-Aktionen schlagen fehl** — installiere `yay`, `paru`, `pikaur` oder deinen eigenen `pachuli`, oder lege den Helfer explizit unter Einstellungen → AUR-Helfer fest.
- **Hintergrund-Benachrichtigungen erscheinen nie** — prüfe, ob der Timer in den Einstellungen aktiviert ist und ob `notify-send` (üblicherweise Teil von `libnotify`) installiert ist.
- **Werkzeug zur Spiegelserver-Bewertung fehlt** — installiere `rate-mirrors` aus dem AUR; Pachul bietet dafür einen Ein-Klick-Installationsbutton an, falls es fehlt.
- **Sprache wechselt nicht vollständig** — manche UI-Elemente werden erst nach einem vollständigen Neustart von Pachul neu übersetzt; das ist beabsichtigt.
- **„error: failed to commit transaction (conflicting files)" bei der (Neu-)Installation über `yay`, `paru`, `pachuli` oder reines `pacman -U`** — passiert, wenn Pachul zuvor mit `install.sh` installiert wurde: pacman verweigert die Installation eines Pakets, dessen Dateien bereits auf der Platte liegen, aber keinem Paket gehören. Zuerst `sudo pachul-uninstall` ausführen (entfernt genau das, was `install.sh` dort abgelegt hat) — dieses Kommando ist im AUR-Paket selbst enthalten, sobald Pachul einmal über AUR installiert wurde, braucht es also keinen Source-Checkout mehr; andernfalls stattdessen `sudo bash uninstall.sh` aus einem Source-Checkout ausführen. Danach ganz normal über den AUR-Helfer installieren. Alternativ, ohne vorher etwas zu löschen: `yay -S pachul --overwrite '*'` (bzw. das entsprechende Flag bei `paru`/`pikaur`) weist pacman an, die Besitzrechte an den betroffenen Dateien zu übernehmen, statt die Installation zu verweigern.
- **„Datenbank kann nicht gesperrt werden" / `db.lck`-Fehler, besonders nach jedem einzelnen Vorgang** — meist verursacht durch einen weiteren, parallel laufenden Paketverwaltungs-Dienst, der dieselbe Datenbank kurz danach erneut sperrt (häufig PackageKit, oder unter Manjaro `pamac-daemon` zusammen mit dessen Tray-Icon). Pachul bietet für Einzelfälle einen automatischen Fix **„Sperre entfernen & erneut versuchen"** an — tritt es aber wiederholt auf, den störenden Dienst dauerhaft deaktivieren, z. B.:
  ```bash
  sudo systemctl mask pamac-daemon
  ```
  und dessen Tray-Icon-Autostart deaktivieren, falls du Pachul als deinen Haupt-Paketmanager nutzt. Um herauszufinden, was die Sperre im konkreten Moment tatsächlich hält, hilft `sudo fuser -v /var/lib/pacman/db.lck`.

Einen Fehler gefunden, der hier nicht behandelt wird? Bitte [ein Issue eröffnen](https://github.com/wergosam/Pachul/issues).

---

## Mitwirken

Pull Requests sind willkommen. Bei grösseren Änderungen bitte zuerst [ein Issue eröffnen](https://github.com/wergosam/Pachul/issues), um das gewünschte Vorhaben zu besprechen.

1. Repository forken
2. Feature-Branch erstellen: `git checkout -b feature/my-feature`
3. Änderungen committen: `git commit -m 'Add my feature'`
4. Branch pushen: `git push origin feature/my-feature`
5. Pull Request eröffnen

Neue UI-Texte sollten in jeder Datei unter `lang/` ergänzt werden (der englische Text ist der Schlüssel). Spanisch und brasilianisches Portugiesisch sind noch unvollständig.

---

## Lizenz

Dieses Projekt steht unter der **GNU General Public License v2.0** — siehe die [LICENSE](https://github.com/wergosam/Pachul/blob/main/LICENSE)-Datei für Details.

---

<div align="center">

[⬆ Nach oben](#pachul)

</div>

<br>

---

<div align="center">
Made for the Arch Linux community 🐧 · Gemacht für die Arch-Linux-Community 🐧
</div>
