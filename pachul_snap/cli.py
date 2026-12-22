import argparse
from datetime import datetime, timezone
import json
import os
import sys
import time

from . import __version__, health, settings, state
from .backend import SnapshotBackend
from .config import load_config
from .preupdate import run_pre_update


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pachul-snap",
        description="Schlanker System-Snapshot-Manager (Btrfs nativ, Timeshift-Backend für ext4)",
    )
    parser.add_argument("--version", action="version", version=f"pachul-snap {__version__}")
    parser.add_argument("--json", action="store_true", help="Ausgabe als JSON formatieren")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="System- und Snapshot-Status anzeigen")
    sub.add_parser("setup-check", help="Systemvoraussetzungen prüfen und Einrichtungsschritte anzeigen")
    ts_cfg_cmd = sub.add_parser("configure-timeshift", help="Timeshift-Konfiguration anlegen oder aktualisieren")
    ts_cfg_cmd.add_argument(
        "--type",
        default="RSYNC",
        choices=["RSYNC", "BTRFS", "rsync", "btrfs"],
        help="Sicherungsmodus für Timeshift (Standard: RSYNC)",
    )
    ts_cfg_cmd.add_argument(
        "--device",
        default=None,
        help="Optionales Ziellaufwerk / UUID für Timeshift",
    )
    sub.add_parser("list", help="Vorhandene Snapshots auflisten")

    create_cmd = sub.add_parser("create", help="Neuen Snapshot erstellen (Btrfs nativ oder Timeshift)")
    create_cmd.add_argument(
        "--reason",
        default="manual",
        help="Grund für den Snapshot (z. B. manual, pre-update)",
    )

    delete_cmd = sub.add_parser("delete", help="Einen Snapshot anhand von ID oder Name löschen (Timeshift: Zeitstempel-Name)")
    delete_cmd.add_argument("target", help="Snapshot-ID oder Name")

    prune_cmd = sub.add_parser("prune", help="Alte Snapshots gemäss Aufbewahrungszahl bereinigen")
    prune_cmd.add_argument(
        "--keep",
        type=int,
        default=5,
        help="Anzahl der neuesten Snapshots, die behalten werden sollen (Standard: 5)",
    )

    restore_cmd = sub.add_parser("restore", help="Rollback auf einen Snapshot planen oder ausführen")
    restore_cmd.add_argument("target", help="Snapshot-ID oder Name")
    restore_cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="Nur Rollback-Schritte anzeigen, ohne Änderungen auszuführen",
    )
    restore_cmd.add_argument(
        "--apply",
        action="store_true",
        help="Rollback tatsächlich anwenden (erfordert Root-Rechte)",
    )
    pre = sub.add_parser("pre-update", help="Vor einem Update nach den Regeln einen Snapshot anlegen")
    pre.add_argument("--force", action="store_true", help="Regeln übergehen, Snapshot in jedem Fall")
    pre.add_argument("--source", default="manual", help="Aufrufer, fürs Log")
    pre.add_argument("packages", nargs="*", help="Paketnamen (sonst: anstehende Updates)")
    sub.add_parser("hook", help="Aufruf durch den pacman-Hook (Paketnamen auf stdin)")
    sub.add_parser("skip-once", help="Den Hook für die nächsten 30 Minuten aussetzen")
    sub.add_parser("points", help="Eigene Wiederherstellungspunkte mit Paketliste (ohne Root)")
    st = sub.add_parser("settings", help="Einstellungen lesen (get) oder speichern (set JSON)")
    st.add_argument("action", choices=["get", "set"])
    st.add_argument("data", nargs="?", default="{}")
    sub.add_parser("all", help="Snapper-, Timeshift- und Btrfs-Stände gemeinsam auflisten")
    sub.add_parser("health", help="Neue Probleme seit dem letzten pre-update anzeigen")
    return parser


def _skip_marker_active() -> bool:
    try:
        return time.time() - (state.RUN_DIR / "skip").stat().st_mtime < 1800
    except OSError:
        return False


def _in_chroot() -> bool:
    try:
        return not os.path.samefile("/", "/proc/1/root/.")
    except OSError:
        return False


def run_hook() -> int:
    if os.environ.get("PACHUL_SNAP_SKIP") == "1" or _skip_marker_active() or _in_chroot():
        print("pachul-snap: übersprungen.")
        return 0
    packages = [line.strip() for line in sys.stdin if line.strip()]
    cfg = load_config()
    try:
        with state.lock():
            result = run_pre_update(packages, source="pacman-hook", cfg=cfg)
        ok, message = result.ok, result.message
    except Exception as exc:  # noqa: BLE001 - die Fehlerpolitik muss immer greifen
        ok, message = False, str(exc)
        state.log(f"Hook: {message}")
    print(f"pachul-snap: {message}")
    if ok:
        return 0
    if cfg.on_error == "continue":
        print("pachul-snap: Update läuft trotzdem weiter (on_error = continue).")
        return 0
    print("pachul-snap: Update abgebrochen. Ohne Snapshot: sudo PACHUL_SNAP_SKIP=1 pacman -Syu")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "hook":
        return run_hook()

    writes = (args.command == "settings" and args.action == "set") or args.command in {"create", "delete", "prune", "pre-update", "configure-timeshift"} or (
        args.command == "restore" and args.apply and not args.dry_run
    )
    try:
        if writes:
            with state.lock():
                code = _dispatch(args)
                state.log(f"{args.command}: Exit-Code {code}")
                return code
        return _dispatch(args)
    except state.Busy as exc:
        if args.json:
            print(json.dumps({"ok": False, "action": args.command, "message": str(exc)}, ensure_ascii=False))
        else:
            print(exc)
        return 3


def _dispatch(args) -> int:
    backend = SnapshotBackend()

    if args.command == "points":
        points = state.list_points()
        known = {p.get("name") for p in points}
        points += [{**e, "name": e["id"], "created_at": e["date"], "cached": True}
                   for e in state.cached_points() if e["id"] not in known]
        points.sort(key=lambda p: (p.get("created_at") or "").replace("T", " "), reverse=True)
        if args.json:
            print(json.dumps(points, indent=2, ensure_ascii=False))
        else:
            for p in points:
                print(f"- {p['name']} | {p['reason']} | {len(p.get('packages', []))} Paket(e)")
        return 0

    if args.command == "settings":
        if args.action == "get":
            print(json.dumps(settings.get(), ensure_ascii=False))
            return 0
        if os.geteuid() != 0:
            print("Root-Rechte erforderlich.")
            return 1
        try:
            print(settings.save(json.loads(args.data)))
        except (ValueError, TypeError, AttributeError, OSError) as exc:
            print(f"Nicht gespeichert: {exc}")
            return 1
        return 0

    if args.command in ("all", "list"):
        if os.geteuid() != 0 and args.command == "all":
            print("Root-Rechte erforderlich.", file=sys.stderr)
            return 1
        entries = backend.all_points()
        if os.geteuid() == 0 and args.command == "all":
            state.write_json("all.json", {"time": time.time(), "entries": entries})
        if args.json:
            print(json.dumps(entries, indent=2, ensure_ascii=False))
        else:
            for e in entries:
                print(f"- {e['id']} | {e['backend']} | {e['date']} | {e['reason']}")
            if not entries:
                print("Keine Snapshots sichtbar (ohne Root ist die Liste unvollständig).")
        return 0

    if args.command == "health":
        report = health.compare()
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print("\n".join(report["new_problems"]) or "Keine neuen Probleme.")
            if report["reboot_needed"]:
                print("Hinweis: Neustart nötig (Kernel wurde aktualisiert).")
        return 1 if report["new_problems"] else 0

    if args.command == "skip-once":
        if os.geteuid() != 0:
            print("Root-Rechte erforderlich.")
            return 1
        state.RUN_DIR.mkdir(parents=True, exist_ok=True)
        (state.RUN_DIR / "skip").touch()
        return 0

    if args.command == "pre-update":
        cfg = load_config()
        if args.force:
            cfg.mode = "always"
        result = run_pre_update(args.packages or None, source=args.source, cfg=cfg, backend=backend)
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(result.message)
        return 0 if result.ok or cfg.on_error == "continue" else 1

    if args.command == "configure-timeshift":
        result = backend.configure_timeshift(snapshot_type=args.type, backup_device=args.device)
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(result.message)
            for step in result.steps:
                print(f"  - {step}")
        return 0 if result.ok else 1

    if args.command == "setup-check":
        plan = backend.run_setup_check()
        if args.json:
            print(json.dumps(plan.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(f"Bereit für pachul-snap: {'Ja' if plan.ready else 'Nein'}")
            print(f"Distribution: {plan.distro.pretty_name} | Dateisystem: {plan.filesystem}")
            print(f"Zusammenfassung: {plan.summary}")
            print("Prüfpunkte:")
            for item in plan.checks:
                mark = "[OK]" if item.ok else "[--]"
                print(f"  {mark} {item.label}: {item.detail}")
            print("Nächste Einrichtungsschritte:")
            for idx, step in enumerate(plan.recommended_steps, start=1):
                print(f"  {idx}. {step}")
        return 0 if plan.ready else 2

    if args.command == "status":
        status = backend.get_status()
        if args.json:
            print(json.dumps(status.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(f"Status: {'Bereit' if status.supported else 'Nicht unterstützt'}")
            print(f"Distribution: {status.distro.pretty_name} (Familie: {status.distro.family}, PM: {status.distro.package_manager})")
            print(f"Modus: {status.backend_mode}")
            print(f"Dateisystem: {status.filesystem} (Subvolume: {status.root_subvolume or '-'})")
            print(f"GRUB-Btrfs: {'Erkannt' if status.grub_btrfs_ready else 'Nicht erkannt'}")
            if status.external_fallback:
                print(f"Externer Fallback: {status.external_fallback}")
            if status.external_snapshots:
                print(f"Externe Snapshots: {len(status.external_snapshots)}")
                for ext in status.external_snapshots:
                    print(f"  - [{ext.provider}] {ext.name} ({ext.date})")
            print(f"Snapshots: {status.snapshot_count}")
            if status.latest_snapshot:
                print(f"Letzter Snapshot: {status.latest_snapshot.name} ({status.latest_snapshot.created_at})")
            print(f"Hinweis: {status.message}")
        return 0 if status.supported else 2

    if args.command == "create":
        result = backend.create_snapshot(reason=args.reason)
        name = result.snapshot.name if result.snapshot else result.snapshot_name
        if result.ok and name:
            state.add_point({
                "name": name, "backend": "manual", "reason": args.reason, "own": True, "packages": [],
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(result.message)
        return 0 if result.ok else 1

    if args.command == "delete":
        result = backend.delete_snapshot(args.target)
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(result.message)
        return 0 if result.ok else 1

    if args.command == "prune":
        result = backend.prune_snapshots(keep=args.keep)
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(result.message)
        return 0 if result.ok else 1

    if args.command == "restore":
        dry_run = not args.apply or args.dry_run
        result = backend.restore_snapshot(args.target, dry_run=dry_run)
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(result.message)
            for step in result.steps:
                print(f"  {step}")
        return 0 if result.ok else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
