from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from . import snapper, state
from .detector import (
    detect_distro,
    detect_helpers,
    get_root_filesystem,
    get_root_subvolume,
    is_grub_btrfs_ready,
    is_root_user,
    list_timeshift_snapshots,
    snapper_root_config,
    timeshift_tag_label,
)
from .models import (
    OperationResult,
    PruneResult,
    SetupCheckItem,
    SetupPlan,
    SnapshotInfo,
    SystemStatus,
)

DEFAULT_SNAPSHOT_DIR = Path("/.snapshots/pachul-snap")
# Timeshift-Snapshots heissen nach ihrem Zeitstempel, z. B. 2026-12-14_08-30-00
OWN_PREFIX = "pachul-snap:"
TIMESHIFT_NAME_RE = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}")


class SnapshotBackend:
    def __init__(
        self,
        snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
        toplevel_mount_point: Path | None = None,
    ) -> None:
        self.snapshot_dir = snapshot_dir
        self.toplevel_mount_point = toplevel_mount_point

    def run_setup_check(self) -> SetupPlan:
        distro = detect_distro()
        fs = get_root_filesystem()
        subvol = get_root_subvolume()
        helpers = detect_helpers()
        grub_ready = is_grub_btrfs_ready()
        ext_snapshots = list_timeshift_snapshots() if "timeshift" in helpers else []

        if shutil.which("timeshift-gtk"):
            ts_action_label, ts_action_command = "Timeshift-GUI öffnen", ["timeshift-gtk"]
        elif shutil.which("timeshift"):
            ts_action_label, ts_action_command = "Timeshift-CLI prüfen", ["timeshift", "--list"]
        else:
            ts_action_label, ts_action_command = "", []

        btrfs_ok = fs == "btrfs" and "btrfs" in helpers
        checks: list[SetupCheckItem] = [
            SetupCheckItem(
                key="filesystem",
                label="Root-Dateisystem (Btrfs)",
                ok=btrfs_ok,
                detail=(
                    f"Btrfs erkannt (Subvolume: {subvol or 'unbekannt'})"
                    if btrfs_ok
                    else f"Erkannt: '{fs}' – native Subvolume-Snapshots von pachul-snap erfordern Btrfs auf '/'."
                ),
            ),
            SetupCheckItem(
                key="btrfs_tool",
                label="Werkzeug 'btrfs' (btrfs-progs)",
                ok="btrfs" in helpers,
                detail="Vorhanden" if "btrfs" in helpers else "Fehlt im PATH",
            ),
            SetupCheckItem(
                key="pkexec",
                label="Privilegierter Aufruf (pkexec / Polkit)",
                ok="pkexec" in helpers,
                detail="Vorhanden" if "pkexec" in helpers else "Fehlt – Root-Aktionen laufen nur mit sudo/root",
            ),
            SetupCheckItem(
                key="grub_btrfs",
                label="GRUB-Snapshot-Integration (grub-btrfs)",
                ok=grub_ready,
                detail="Erkannt" if grub_ready else "Nicht erkannt (optional für Boot aus GRUB)",
            ),
            SetupCheckItem(
                key="timeshift",
                label="Externer Fallback (Timeshift)",
                ok="timeshift" in helpers,
                detail=(
                    f"Vorhanden ({len(ext_snapshots)} Snapshot(s) sichtbar)"
                    if "timeshift" in helpers
                    else "Nicht installiert"
                ),
                action_label=ts_action_label,
                action_command=ts_action_command,
            ),
        ]

        steps: list[str] = []
        if btrfs_ok:
            if not self.snapshot_dir.exists():
                steps.append(f"Snapshot-Verzeichnis '{self.snapshot_dir}' bei erstem Snapshot anlegen")
            if not grub_ready:
                steps.append("Optional: 'grub-btrfs' installieren, um aus GRUB in Snapshots zu booten")
            steps.append("Ersten Snapshot erstellen (z. B. über 'Snapshot erstellen' oder '--reason pre-update')")
            steps.append("Regelmässige Bereinigung festlegen (z. B. '--keep 5')")
            ready = True
            summary = "System bereit für native Btrfs-Snapshots mit pachul-snap."
        elif "timeshift" in helpers:
            steps.append("pachul-snap nutzt Timeshift als Backend (Erstellen, Löschen, Wiederherstellen)")
            if not ext_snapshots:
                steps.append("In Timeshift unter 'Einstellungen -> Typ' RSYNC wählen und ein Ziellaufwerk festlegen")
                steps.append("Danach hier 'Snapshot erstellen' ausführen, um den ersten Snapshot anzulegen")
            ready = True
            summary = f"Root ist {fs}: pachul-snap nutzt Timeshift als Backend."
        elif fs == "ext4":
            steps.append(f"Timeshift ({distro.install_pipx_cmd.replace('pipx', 'timeshift')}) installieren oder Backup-Ziel einrichten")
            steps.append("Für native pachul-snap-Snapshots und GRUB-Rollbacks wird ein Btrfs-Root benötigt")
            ready = False
            summary = "Root ist ext4: Timeshift installieren, damit pachul-snap Sicherungen anlegen kann."
        else:
            steps.append(f"Dateisystem '{fs}' wird für native Btrfs-Snapshots nicht unterstützt")
            ready = False
            summary = f"Dateisystem '{fs}' wird für native pachul-snap-Snapshots nicht unterstützt."

        return SetupPlan(
            ready=ready,
            distro=distro,
            filesystem=fs,
            checks=checks,
            recommended_steps=steps,
            summary=summary,
        )

    def configure_timeshift(self, snapshot_type: str = "RSYNC", backup_device: str | None = None) -> OperationResult:
        mode = snapshot_type.upper()
        if mode not in {"RSYNC", "BTRFS"}:
            return OperationResult(
                ok=False,
                action="configure-timeshift",
                message=f"Ungültiger Timeshift-Typ '{snapshot_type}'. Erlaubt sind RSYNC oder BTRFS.",
            )

        if shutil.which("timeshift") is None:
            return OperationResult(
                ok=False,
                action="configure-timeshift",
                message="Timeshift ist nicht installiert. Bitte zuerst 'timeshift' über den Paketmanager installieren.",
            )

        cfg_path = Path("/etc/timeshift/timeshift.json")
        if not cfg_path.exists():
            cfg_path = Path("/etc/timeshift.json")

        data: dict[str, object] = {}
        if cfg_path.exists():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}

        if not data:
            data = {
                "backup_device_uuid": "",
                "parent_device_uuid": "",
                "do_first_run": "false",
                "btrfs_mode": "false",
                "include_btrfs_home": "false",
                "stop_cron_emails": "true",
                "schedule_monthly": "false",
                "schedule_weekly": "false",
                "schedule_daily": "false",
                "schedule_hourly": "false",
                "schedule_boot": "false",
                "count_monthly": "2",
                "count_weekly": "3",
                "count_daily": "5",
                "count_hourly": "6",
                "count_boot": "5",
                "snapshot_size": "0",
                "snapshot_count": "0",
                "date_format": "%Y-%m-%d %H:%M:%S",
                "exclude": [],
                "exclude-apps": [],
            }

        data["btrfs_mode"] = "true" if mode == "BTRFS" else "false"
        data["do_first_run"] = "false"
        if backup_device:
            data["backup_device_uuid"] = backup_device

        target_file = Path("/etc/timeshift/timeshift.json")
        try:
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return OperationResult(
                ok=True,
                action="configure-timeshift",
                message=f"Timeshift-Konfiguration unter '{target_file}' auf Modus {mode} gesetzt.",
                steps=[
                    f"Modus {mode} in {target_file} gespeichert",
                    "Falls noch kein Ziellaufwerk gewählt wurde, in Timeshift ('Einstellungen -> Ort') das Ziel prüfen",
                    "Ersten Snapshot über Timeshift oder CLI erstellen",
                ],
            )
        except PermissionError:
            return OperationResult(
                ok=False,
                action="configure-timeshift",
                message=f"Keine Schreibrechte für '{target_file}'. Bitte mit Root-Rechten (sudo oder pkexec) ausführen.",
            )
        except OSError as exc:
            return OperationResult(
                ok=False,
                action="configure-timeshift",
                message=f"Timeshift-Konfiguration fehlgeschlagen: {exc}",
            )

    def get_status(self) -> SystemStatus:
        distro = detect_distro()
        fs = get_root_filesystem()
        subvol = get_root_subvolume()
        helpers = detect_helpers()
        grub_ready = is_grub_btrfs_ready()
        external_fallback = (
            "timeshift"
            if "timeshift" in helpers
            else ("snapper" if "snapper" in helpers else None)
        )
        ext_snapshots = list_timeshift_snapshots() if "timeshift" in helpers else []

        config = snapper_root_config()
        if config:
            own = snapper.list_snapshots(config, OWN_PREFIX)
            return SystemStatus(
                supported=True, backend_mode="snapper", filesystem=fs, root_subvolume=subvol,
                snapshot_dir="/.snapshots", snapshot_count=len(own), latest_snapshot=None,
                detected_helpers=helpers, grub_btrfs_ready=grub_ready,
                external_fallback=external_fallback, distro=distro, external_snapshots=ext_snapshots,
                message=f"[{distro.pretty_name}] Snapper-Backend aktiv (Konfiguration '{config}').",
            )

        if fs != "btrfs" or "btrfs" not in helpers:
            if "timeshift" in helpers:
                ext_sorted = sorted(ext_snapshots, key=lambda x: x.name, reverse=True)
                if ext_sorted:
                    msg = (
                        f"[{distro.pretty_name}] Root ist {fs}: Timeshift-Backend aktiv, "
                        f"{len(ext_sorted)} Snapshot(s) vorhanden."
                    )
                else:
                    msg = (
                        f"[{distro.pretty_name}] Root ist {fs}: Timeshift-Backend aktiv, aber noch keine "
                        "Snapshots. Timeshift einmal einrichten (Typ RSYNC, Ziellaufwerk), dann "
                        "'Snapshot erstellen'."
                    )
                return SystemStatus(
                    supported=True,
                    backend_mode="timeshift",
                    filesystem=fs,
                    root_subvolume=subvol,
                    snapshot_dir=str(self.snapshot_dir),
                    snapshot_count=len(ext_sorted),
                    latest_snapshot=None,
                    detected_helpers=helpers,
                    grub_btrfs_ready=grub_ready,
                    external_fallback=external_fallback,
                    distro=distro,
                    external_snapshots=ext_sorted,
                    message=msg,
                )
            if fs == "ext4":
                msg = (
                    f"[{distro.pretty_name}] Root ist ext4 (keine nativen Btrfs-Snapshots). "
                    "Empfehlung: Timeshift installieren (RSYNC) oder ein separates Backup nutzen."
                )
            else:
                msg = (
                    f"[{distro.pretty_name}] Dateisystem '{fs}' wird für native Btrfs-Snapshots "
                    "aktuell nicht unterstützt."
                )

            return SystemStatus(
                supported=False,
                backend_mode="unsupported-ext4" if fs == "ext4" else "unsupported",
                filesystem=fs,
                root_subvolume=subvol,
                snapshot_dir=str(self.snapshot_dir),
                snapshot_count=0,
                latest_snapshot=None,
                detected_helpers=helpers,
                grub_btrfs_ready=grub_ready,
                external_fallback=external_fallback,
                distro=distro,
                external_snapshots=ext_snapshots,
                message=msg,
            )

        snapshots = self.list_snapshots()
        latest = snapshots[0] if snapshots else None
        msg = (
            f"[{distro.pretty_name}] {len(snapshots)} Snapshot(s) verfügbar."
            if snapshots
            else f"[{distro.pretty_name}] Btrfs erkannt, aber noch keine eigenen Snapshots vorhanden."
        )

        return SystemStatus(
            supported=True,
            backend_mode="btrfs-native",
            filesystem=fs,
            root_subvolume=subvol,
            snapshot_dir=str(self.snapshot_dir),
            snapshot_count=len(snapshots),
            latest_snapshot=latest,
            detected_helpers=helpers,
            grub_btrfs_ready=grub_ready,
            external_fallback=external_fallback,
            distro=distro,
            external_snapshots=ext_snapshots,
            message=msg,
        )

    def list_snapshots(self) -> list[SnapshotInfo]:
        if not self.snapshot_dir.exists():
            return []

        items: list[SnapshotInfo] = []
        for meta_file in sorted(self.snapshot_dir.glob("*.meta.json"), reverse=True):
            try:
                raw = json.loads(meta_file.read_text(encoding="utf-8"))
                snap_path = Path(raw["path"])
                if snap_path.exists():
                    items.append(
                        SnapshotInfo(
                            id=raw["id"],
                            name=raw["name"],
                            path=str(snap_path),
                            created_at=raw["created_at"],
                            reason=raw.get("reason", ""),
                            read_only=bool(raw.get("read_only", True)),
                        )
                    )
            except (OSError, KeyError, json.JSONDecodeError):
                continue
        return items

    def create_snapshot(self, reason: str = "manual") -> OperationResult:
        status = self.get_status()
        if status.backend_mode == "snapper":
            return self._create_snapper(reason)
        if status.backend_mode == "timeshift":
            return self.create_timeshift_snapshot(reason)
        if not status.supported:
            return OperationResult(ok=False, action="create", message=status.message)

        if not is_root_user():
            return OperationResult(
                ok=False,
                action="create",
                message="Root-Rechte erforderlich (z. B. über pkexec oder sudo).",
            )

        now = datetime.now(timezone.utc)
        snap_id = now.strftime("%Y%m%d-%H%M%S")
        safe_reason = (
            "".join(c if c.isalnum() or c in "-_" else "-" for c in reason).strip("-")
            or "manual"
        )
        snap_name = f"{snap_id}_{safe_reason}"
        snap_path = self.snapshot_dir / snap_name
        meta_path = self.snapshot_dir / f"{snap_name}.meta.json"

        try:
            self.snapshot_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["btrfs", "subvolume", "snapshot", "-r", "/", str(snap_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            info = SnapshotInfo(
                id=snap_id,
                name=snap_name,
                path=str(snap_path),
                created_at=now.isoformat(),
                reason=reason,
                read_only=True,
            )
            meta_path.write_text(json.dumps(info.to_dict(), indent=2), encoding="utf-8")
            return OperationResult(
                ok=True,
                action="create",
                message=f"Snapshot '{snap_name}' erfolgreich erstellt.",
                snapshot=info,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return OperationResult(
                ok=False,
                action="create",
                message=f"Snapshot-Erstellung fehlgeschlagen: {exc}",
            )

    def _resolve_snapshot_by_id_or_name(self, identifier: str) -> tuple[Path, Path] | None:
        if not self.snapshot_dir.exists():
            return None

        root = self.snapshot_dir.resolve()
        for meta_file in self.snapshot_dir.glob("*.meta.json"):
            try:
                raw = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue

            snap_id = str(raw.get("id", ""))
            snap_name = str(raw.get("name", ""))
            if identifier in (snap_id, snap_name):
                snap_path = Path(raw.get("path", "")).resolve()
                if snap_path.parent == root and snap_path.exists():
                    return snap_path, meta_file.resolve()
        return None

    def delete_snapshot(self, identifier: str) -> OperationResult:
        if self._is_timeshift_name(identifier):
            return self.delete_timeshift_snapshot(identifier)
        if identifier.startswith(snapper.PREFIX):
            return self._delete_snapper(identifier)

        status = self.get_status()
        if not status.supported:
            return OperationResult(ok=False, action="delete", message=status.message)

        if not is_root_user():
            return OperationResult(
                ok=False,
                action="delete",
                message="Root-Rechte erforderlich (z. B. über pkexec oder sudo).",
            )

        resolved = self._resolve_snapshot_by_id_or_name(identifier)
        if resolved is None:
            return OperationResult(
                ok=False,
                action="delete",
                message=f"Snapshot '{identifier}' wurde nicht gefunden.",
            )

        snap_path, meta_path = resolved

        try:
            subprocess.run(
                ["btrfs", "property", "set", "-ts", str(snap_path), "ro", "false"],
                capture_output=True,
                text=True,
                check=False,
            )
            subprocess.run(
                ["btrfs", "subvolume", "delete", str(snap_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            meta_path.unlink(missing_ok=True)
            state.forget_point(identifier)
            return OperationResult(
                ok=True,
                action="delete",
                message=f"Snapshot '{snap_path.name}' wurde gelöscht.",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return OperationResult(
                ok=False,
                action="delete",
                message=f"Löschen von '{snap_path.name}' fehlgeschlagen: {exc}",
            )

    def prune_snapshots(self, keep: int = 5) -> PruneResult:
        if keep < 0:
            return PruneResult(
                ok=False,
                kept_count=0,
                message="Parameter --keep darf nicht negativ sein.",
            )

        status = self.get_status()
        if status.backend_mode == "timeshift":
            own = [
                s.name for s in status.external_snapshots
                if s.comments.startswith(OWN_PREFIX)
                and set(s.tags.lower().replace(",", " ").split()) <= {"o", "ondemand"}
            ]
            return self._prune_timeshift(keep, own)

        if status.backend_mode == "snapper":
            return self._prune_snapper(keep)

        snapshots = self.list_snapshots()
        to_keep = snapshots[:keep]
        to_delete = snapshots[keep:]

        if not to_delete:
            return PruneResult(
                ok=True,
                kept_count=len(to_keep),
                deleted=[],
                failed=[],
                message=f"Nichts zu bereinigen ({len(to_keep)} Snapshot(s) behalten).",
            )

        deleted: list[str] = []
        failed: list[str] = []

        for snap in to_delete:
            res = self.delete_snapshot(snap.id)
            if res.ok:
                deleted.append(snap.name)
            else:
                failed.append(snap.name)

        ok = len(failed) == 0
        msg = (
            f"{len(deleted)} Snapshot(s) gelöscht, {len(to_keep)} behalten."
            if ok
            else f"{len(deleted)} gelöscht, {len(failed)} fehlgeschlagen (Root-Rechte prüfen)."
        )
        return PruneResult(
            ok=ok,
            kept_count=len(to_keep),
            deleted=deleted,
            failed=failed,
            message=msg,
        )

    def _get_root_device(self) -> str | None:
        try:
            res = subprocess.run(
                ["findmnt", "-n", "-o", "SOURCE", "/"],
                capture_output=True,
                text=True,
                check=True,
            )
            raw = res.stdout.strip().split("[", 1)[0]
            return raw or None
        except (subprocess.SubprocessError, FileNotFoundError):
            return None

    def _update_grub_if_present(self, helpers: list[str]) -> None:
        if "grub-mkconfig" in helpers:
            grub_cfg = (
                "/boot/grub2/grub.cfg"
                if Path("/boot/grub2").exists()
                else "/boot/grub/grub.cfg"
            )
            subprocess.run(
                ["grub-mkconfig", "-o", grub_cfg],
                capture_output=True,
                text=True,
                check=False,
            )
        elif "update-grub" in helpers:
            subprocess.run(
                ["update-grub"],
                capture_output=True,
                text=True,
                check=False,
            )

    @staticmethod
    def _btrfs_restore_blocker(subvol: str | None) -> str:
        if not subvol or subvol.strip("/") == "":
            return "Root liegt nicht in einem eigenen Subvolume (z. B. '@'). Bitte manuell zurücksetzen."
        try:
            for line in Path("/etc/fstab").read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) > 3 and not line.startswith("#") and parts[1] == "/" and "subvolid=" in parts[3]:
                    return "/etc/fstab bindet Root per 'subvolid=' ein. Bitte zuerst auf 'subvol=' umstellen."
        except OSError:
            pass
        return ""

    def restore_snapshot(self, identifier: str, dry_run: bool = True) -> OperationResult:
        if self._is_timeshift_name(identifier):
            return self.restore_timeshift_snapshot(identifier, dry_run=dry_run)
        if identifier.startswith(snapper.PREFIX):
            return self._restore_snapper(identifier, dry_run)

        status = self.get_status()
        if not status.supported:
            return OperationResult(ok=False, action="restore", message=status.message)

        resolved = self._resolve_snapshot_by_id_or_name(identifier)
        if resolved is None:
            return OperationResult(
                ok=False,
                action="restore",
                message=f"Snapshot '{identifier}' wurde nicht gefunden.",
            )

        snap_path, _ = resolved
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_subvol = f"@_pre_restore_{stamp}"
        target_subvol = status.root_subvolume or "@"

        blocker = self._btrfs_restore_blocker(status.root_subvolume)
        if blocker:
            return OperationResult(ok=False, action="restore", message=blocker)

        planned_steps = [
            "1. Top-Level-Btrfs-Subvolume (subvolid=5) temporär einhängen",
            f"2. Aktives Subvolume '{target_subvol}' in '{backup_subvol}' umbenennen (bleibt erhalten)",
            f"3. Snapshot '{snap_path.name}' als neues beschreibbares '{target_subvol}' klonen",
            "4. GRUB-Konfiguration aktualisieren (falls vorhanden) und Neustart durchführen",
            "Nicht zurückgesetzt werden: /home und andere Subvolumes, ein separates /boot bzw. die EFI-Partition",
        ]

        if dry_run:
            return OperationResult(
                ok=True,
                action="restore",
                message=f"Trockenlauf (Dry-Run) für Rollback auf '{snap_path.name}' erstellt.",
                steps=planned_steps,
            )

        if not is_root_user():
            return OperationResult(
                ok=False,
                action="restore",
                message="Root-Rechte erforderlich (z. B. über pkexec oder sudo).",
                steps=planned_steps,
            )

        return self._swap_root(snap_path, snap_path.name, status, backup_subvol, planned_steps)

    def _swap_root(self, snap_path: Path, label: str, status: SystemStatus,
                   backup_subvol: str, planned_steps: list[str]) -> OperationResult:
        """Root-Subvolume umbenennen und den Snapshot an seine Stelle klonen."""
        target_subvol = status.root_subvolume or "@"
        root_dev = self._get_root_device()
        if self.toplevel_mount_point is None and not root_dev:
            return OperationResult(
                ok=False,
                action="restore",
                message="Root-Blockgerät konnte nicht ermittelt werden.",
                steps=planned_steps,
            )

        temp_ctx = None
        try:
            if self.toplevel_mount_point is not None:
                top_dir = self.toplevel_mount_point
            else:
                temp_ctx = tempfile.TemporaryDirectory(prefix="pachul-snap-top-")
                top_dir = Path(temp_ctx.name)
                subprocess.run(
                    ["mount", "-o", "subvolid=5", str(root_dev), str(top_dir)],
                    capture_output=True,
                    text=True,
                    check=True,
                )

            active = top_dir / target_subvol.lstrip("/")
            backup = top_dir / backup_subvol
            moved = False
            if active.exists():
                # Umbenennen geht auch beim eingehängten Root, Löschen nicht
                os.rename(active, backup)
                moved = True
            try:
                subprocess.run(
                    ["btrfs", "subvolume", "snapshot", str(snap_path), str(active)],
                    capture_output=True, text=True, check=True,
                )
            except (OSError, subprocess.SubprocessError):
                if moved:
                    os.rename(backup, active)
                raise

            (active / "var/lib/pacman/db.lck").unlink(missing_ok=True)

            self._update_grub_if_present(status.detected_helpers)

            return OperationResult(
                ok=True,
                action="restore",
                message=(
                    f"Rollback auf '{label}' vorbereitet "
                    f"(Sicherung unter '{backup_subvol}'). Bitte System neu starten."
                ),
                steps=planned_steps,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return OperationResult(
                ok=False,
                action="restore",
                message=f"Rollback fehlgeschlagen: {exc}",
                steps=planned_steps,
            )
        finally:
            if temp_ctx is not None:
                subprocess.run(
                    ["umount", temp_ctx.name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                temp_ctx.cleanup()

    # ------------------------------------------------------------------
    # Snapper-Backend
    # ------------------------------------------------------------------
    def _create_snapper(self, reason: str) -> OperationResult:
        if not is_root_user():
            return OperationResult(ok=False, action="create", message="Root-Rechte erforderlich.")
        try:
            name = snapper.create(snapper_root_config(), f"{OWN_PREFIX} {reason.strip() or 'manual'}")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return OperationResult(ok=False, action="create", message=f"Snapper-Snapshot fehlgeschlagen: {exc}")
        return OperationResult(
            ok=True, action="create", message=f"Snapper-Snapshot '{name}' erstellt.", snapshot_name=name,
        )

    def _delete_snapper(self, identifier: str) -> OperationResult:
        config = snapper_root_config()
        if not config or not is_root_user():
            return OperationResult(ok=False, action="delete", message="Snapper-Konfiguration und Root-Rechte nötig.")
        try:
            snapper.delete(config, identifier)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return OperationResult(ok=False, action="delete", message=f"Löschen von '{identifier}' fehlgeschlagen: {exc}")
        state.forget_point(identifier)
        return OperationResult(ok=True, action="delete", message=f"'{identifier}' wurde gelöscht.")

    def _prune_snapper(self, keep: int) -> PruneResult:
        own = [e["id"] for e in snapper.list_snapshots(snapper_root_config(), OWN_PREFIX) if e["own"]]
        deleted, failed = [], []
        for identifier in own[keep:]:
            (deleted if self._delete_snapper(identifier).ok else failed).append(identifier)
        return PruneResult(
            ok=not failed, kept_count=len(own[:keep]), deleted=deleted, failed=failed,
            message=f"{len(deleted)} Snapper-Snapshot(s) gelöscht, {len(failed)} fehlgeschlagen.",
        )

    def _restore_snapper(self, identifier: str, dry_run: bool) -> OperationResult:
        def fail(message: str, steps: list[str] | None = None) -> OperationResult:
            return OperationResult(ok=False, action="restore", message=message, steps=steps or [])

        config = snapper_root_config()
        if not config:
            return fail("Keine Snapper-Konfiguration für '/' gefunden.")
        try:
            number = snapper.number_of(identifier)
        except ValueError:
            return fail(f"'{identifier}' ist keine gültige Snapper-Nummer.")

        status = self.get_status()
        subvol = status.root_subvolume or ""
        # openSUSE-Layout: Root ist selbst ein Snapshot, dafür gibt es 'snapper rollback'
        native_rollback = ".snapshots" in subvol
        if not native_rollback:
            blocker = self._btrfs_restore_blocker(status.root_subvolume)
            if status.filesystem != "btrfs":
                blocker = "Snapper-Rollback wird nur auf Btrfs unterstützt."
            elif not blocker and not os.path.ismount("/.snapshots"):
                blocker = ("'/.snapshots' ist kein eigenes, eingehängtes Subvolume. Ein automatischer "
                           "Rollback würde die Snapshots abhängen, bitte manuell zurücksetzen.")
            if blocker:
                return fail(blocker)

        snap_path = Path(f"/.snapshots/{number}/snapshot")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup = f"@_pre_restore_{stamp}"
        steps = (
            [f"snapper rollback {number}, danach neu starten"] if native_rollback else
            [f"'{subvol}' in '{backup}' umbenennen", f"Snapper-Snapshot {number} an seine Stelle klonen",
             "Neu starten. /home, andere Subvolumes und ein separates /boot bleiben unverändert"]
        )
        if dry_run:
            return OperationResult(ok=True, action="restore", message="Vorschau (nichts geändert).", steps=steps)
        if not is_root_user():
            return fail("Root-Rechte erforderlich.", steps)
        if native_rollback:
            try:
                snapper.rollback(config, identifier)
            except (OSError, subprocess.SubprocessError) as exc:
                return fail(f"Rollback fehlgeschlagen: {exc}", steps)
            return OperationResult(ok=True, action="restore", message="Rollback vorbereitet, bitte neu starten.", steps=steps)
        if not snap_path.exists():
            return fail(f"Snapper-Snapshot {number} wurde nicht gefunden.", steps)
        return self._swap_root(snap_path, identifier, status, backup, steps)

    def all_points(self) -> list[dict]:
        """Snapper-, Timeshift- und eigene Btrfs-Stände in einer Liste (vollständig nur als root)."""
        entries: list[dict] = []
        config = snapper_root_config()
        if config:
            entries += snapper.list_snapshots(config, OWN_PREFIX)
        for snap in list_timeshift_snapshots():
            entries.append({
                "id": snap.name, "backend": "timeshift", "date": snap.date,
                "reason": snap.comments or timeshift_tag_label(snap.tags),
                "own": snap.comments.startswith(OWN_PREFIX),
            })
        for snap in self.list_snapshots():
            entries.append({
                "id": snap.name, "backend": "btrfs", "date": snap.created_at,
                "reason": snap.reason, "own": True,
            })
        packages = {p["name"]: p.get("packages", []) for p in state.list_points()}
        for entry in entries:
            entry["packages"] = packages.get(entry["id"], [])
        return sorted(entries, key=lambda e: e["date"].replace("T", " "), reverse=True)

    # ------------------------------------------------------------------
    # Timeshift-Backend (z. B. für ext4-Systeme ohne Btrfs-Snapshots)
    # ------------------------------------------------------------------
    @staticmethod
    def _is_timeshift_name(identifier: str) -> bool:
        return TIMESHIFT_NAME_RE.fullmatch(identifier) is not None

    @staticmethod
    def _timeshift_output(res: subprocess.CompletedProcess[str]) -> str:
        text = "\n".join(part for part in (res.stdout, res.stderr) if part)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return " | ".join(lines[-4:])[:700] or f"Rückgabecode {res.returncode}"

    @staticmethod
    def _run_timeshift(args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["timeshift", *args, "--scripted"],
            capture_output=True,
            text=True,
            check=False,
        )

    @staticmethod
    def _timeshift_precheck(action: str) -> OperationResult | None:
        if shutil.which("timeshift") is None:
            return OperationResult(
                ok=False,
                action=action,
                message="Timeshift ist nicht installiert. Bitte zuerst 'timeshift' über den Paketmanager installieren.",
            )
        if not is_root_user():
            return OperationResult(
                ok=False,
                action=action,
                message="Root-Rechte erforderlich (z. B. über pkexec oder sudo).",
            )
        return None

    def create_timeshift_snapshot(self, reason: str = "manual") -> OperationResult:
        err = self._timeshift_precheck("create")
        if err is not None:
            return err

        before = {s.name for s in list_timeshift_snapshots()}
        comment = f"{OWN_PREFIX} {reason.strip() or 'manual'}"
        try:
            res = self._run_timeshift(["--create", "--comments", comment])
        except OSError as exc:
            return OperationResult(ok=False, action="create", message=f"Timeshift konnte nicht gestartet werden: {exc}")
        if res.returncode != 0:
            return OperationResult(
                ok=False,
                action="create",
                message=f"Timeshift-Snapshot fehlgeschlagen: {self._timeshift_output(res)}",
            )

        new = [s.name for s in list_timeshift_snapshots() if s.name not in before]
        label = f" '{new[0]}'" if new else ""
        return OperationResult(
            ok=True, action="create", message=f"Timeshift-Snapshot{label} erfolgreich erstellt.",
            snapshot_name=new[0] if new else "",
        )

    def delete_timeshift_snapshot(self, name: str) -> OperationResult:
        if not self._is_timeshift_name(name):
            return OperationResult(ok=False, action="delete", message=f"'{name}' ist kein gültiger Timeshift-Snapshot-Name.")
        err = self._timeshift_precheck("delete")
        if err is not None:
            return err
        if name not in {s.name for s in list_timeshift_snapshots()}:
            return OperationResult(ok=False, action="delete", message=f"Timeshift-Snapshot '{name}' wurde nicht gefunden.")

        try:
            res = self._run_timeshift(["--delete", "--snapshot", name, "--yes"])
        except OSError as exc:
            return OperationResult(ok=False, action="delete", message=f"Timeshift konnte nicht gestartet werden: {exc}")
        if res.returncode != 0:
            return OperationResult(
                ok=False,
                action="delete",
                message=f"Löschen von '{name}' fehlgeschlagen: {self._timeshift_output(res)}",
            )
        state.forget_point(name)
        return OperationResult(ok=True, action="delete", message=f"Timeshift-Snapshot '{name}' wurde gelöscht.")

    def restore_timeshift_snapshot(self, name: str, dry_run: bool = True) -> OperationResult:
        if not self._is_timeshift_name(name):
            return OperationResult(ok=False, action="restore", message=f"'{name}' ist kein gültiger Timeshift-Snapshot-Name.")
        # Ohne Root liefert Timeshift keine Liste: die Vorschau prüft nicht, der echte Lauf schon
        if (not dry_run or is_root_user()) and name not in {s.name for s in list_timeshift_snapshots()}:
            return OperationResult(ok=False, action="restore", message=f"Timeshift-Snapshot '{name}' wurde nicht gefunden.")

        planned_steps = [
            f"1. Timeshift stellt '{name}' auf dem laufenden System wieder her (timeshift --restore)",
            "2. Dateien, die sich seit dem Snapshot geändert haben, werden überschrieben bzw. entfernt "
            "(Ausschlüsse wie /home richten sich nach den Timeshift-Einstellungen)",
            "3. Der Bootloader wird nicht neu installiert (--skip-grub); ein separates /boot prüfen",
            "4. Danach neu starten (Timeshift kann das selbst auslösen; offene Arbeit vorher speichern)",
            "Empfehlung: vorher einen neuen Snapshot erstellen, damit der aktuelle Stand gesichert ist",
        ]
        if dry_run:
            return OperationResult(
                ok=True,
                action="restore",
                message=f"Trockenlauf (Dry-Run) für die Wiederherstellung von '{name}' erstellt.",
                steps=planned_steps,
            )

        err = self._timeshift_precheck("restore")
        if err is not None:
            err.steps = planned_steps
            return err

        try:
            res = self._run_timeshift(["--restore", "--snapshot", name, "--skip-grub", "--yes"])
        except OSError as exc:
            return OperationResult(
                ok=False, action="restore", message=f"Timeshift konnte nicht gestartet werden: {exc}", steps=planned_steps
            )
        if res.returncode != 0:
            return OperationResult(
                ok=False,
                action="restore",
                message=f"Wiederherstellung fehlgeschlagen: {self._timeshift_output(res)}",
                steps=planned_steps,
            )
        return OperationResult(
            ok=True,
            action="restore",
            message=f"Snapshot '{name}' wiederhergestellt. Bitte System neu starten.",
            steps=planned_steps,
        )

    def _prune_timeshift(self, keep: int, names: list[str]) -> PruneResult:
        ordered = sorted(names, reverse=True)
        to_keep, to_delete = ordered[:keep], ordered[keep:]
        if not to_delete:
            return PruneResult(
                ok=True,
                kept_count=len(to_keep),
                message=f"Nichts zu bereinigen ({len(to_keep)} Timeshift-Snapshot(s) behalten).",
            )

        deleted: list[str] = []
        failed: list[str] = []
        for name in to_delete:
            (deleted if self.delete_timeshift_snapshot(name).ok else failed).append(name)

        ok = not failed
        msg = (
            f"{len(deleted)} Timeshift-Snapshot(s) gelöscht, {len(to_keep)} behalten."
            if ok
            else f"{len(deleted)} gelöscht, {len(failed)} fehlgeschlagen (Root-Rechte prüfen)."
        )
        return PruneResult(ok=ok, kept_count=len(to_keep), deleted=deleted, failed=failed, message=msg)
