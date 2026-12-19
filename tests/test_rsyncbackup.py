import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import rsyncbackup as rb

pytestmark = pytest.mark.skipif(not rb.rsync_available(), reason="rsync nicht installiert")


class _Clock(datetime):
    """datetime mit künstlichem, pro Aufruf um 1 Minute fortschreitendem now()."""
    _t = datetime(2026, 12, 19, 8, 0, 0)

    @classmethod
    def now(cls, tz=None):
        cls._t += timedelta(minutes=1)
        return cls._t


@pytest.fixture(autouse=True)
def _paths(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(rb, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(rb, "PROFILES_FILE", tmp_path / "config" / "profiles.json")
    monkeypatch.setattr(rb, "SYSTEMD_USER_DIR", tmp_path / "systemd")
    monkeypatch.setattr(rb, "datetime", _Clock)
    _Clock._t = datetime(2026, 12, 19, 8, 0, 0)


@pytest.fixture
def env(tmp_path):
    src = tmp_path / "src"
    (src / "docs").mkdir(parents=True)
    (src / "docs" / "a.txt").write_text("alpha")
    (src / "docs" / "b.txt").write_text("beta")
    (src / ".cache").mkdir()
    (src / ".cache" / "junk").write_text("x")
    dest = tmp_path / "dest"
    dest.mkdir()
    prof = rb.Profile("test", [str(src)], str(dest), "snapshot", keep=3, excludes=[".cache/"])
    return prof, src, dest


def _run(prof, **kw):
    return rb.run_backup(prof, tty=False, quiet=True, **kw)


# ─── Profil / Validierung ────────────────────────────────────────────────────

def test_validate_rejects_bad_profiles(tmp_path):
    ok = rb.Profile("good", [str(tmp_path / "a")], str(tmp_path / "b"))
    assert rb.validate_profile(ok) == []
    assert rb.validate_profile(rb.Profile("-x", ["/a"], "/b"))                 # Name
    assert rb.validate_profile(rb.Profile("n", [], "/b"))                      # keine Quelle
    assert rb.validate_profile(rb.Profile("n", ["rel"], "/b"))                 # relativ
    assert rb.validate_profile(rb.Profile("n", ["/a"], "/"))                   # Ziel /
    assert rb.validate_profile(rb.Profile("n", ["/a"], "host:/b"))             # kein Remote
    assert rb.validate_profile(rb.Profile("n", ["/a"], "/a/backup"))           # Ziel in Quelle
    assert rb.validate_profile(rb.Profile("n", ["/a/b"], "/a"))                # Quelle in Ziel
    assert rb.validate_profile(rb.Profile("n", ["/a"], "/b", keep=0))
    assert rb.validate_profile(rb.Profile("n", ["/a"], "/b", as_root=True, schedule="daily"))


def test_profiles_roundtrip(tmp_path):
    p = rb.Profile("one", ["/home/x"], "/mnt/b", excludes=["*.tmp"], keep=5, acls_xattrs=True)
    rb.save_profile(p)
    loaded = rb.load_profiles()
    assert loaded["one"] == p
    with pytest.raises(ValueError):
        rb.save_profile(rb.Profile("bad name", ["/a"], "/b"))
    assert rb.delete_profile("one") and not rb.load_profiles()
    assert not rb.delete_profile("one")


def test_load_profiles_survives_garbage(tmp_path):
    rb.PROFILES_FILE.parent.mkdir(parents=True)
    rb.PROFILES_FILE.write_text("{kaputt")
    assert rb.load_profiles() == {}


# ─── Kommando-Aufbau ─────────────────────────────────────────────────────────

def test_backup_cmd_is_argument_list_with_separator():
    p = rb.Profile("n", ["/home/u/--evil", "/etc"], "/mnt/b", excludes=["*.o", " "], bwlimit_kbps=500,
                   acls_xattrs=True)
    cmd = rb.build_backup_cmd(p, "/mnt/b/x.partial", link_dest="/mnt/b/prev", dry_run=True)
    assert isinstance(cmd, list) and cmd[0] == "rsync"
    sep = cmd.index("--")
    assert cmd[sep + 1:] == ["/home/u/--evil", "/etc", "/mnt/b/x.partial/"]
    flags = cmd[:sep]
    assert "--link-dest=/mnt/b/prev" in flags and "--exclude=*.o" in flags and "--bwlimit=500" in flags
    assert "-n" in flags and "-A" in flags and "-X" in flags and "-x" in flags
    assert "--exclude= " not in flags                                          # leere Muster entfallen


def test_mirror_cmd_deletes_after_and_has_no_link_dest():
    p = rb.Profile("n", ["/a"], "/b", mode="mirror")
    flags = rb.build_backup_cmd(p, "/b", link_dest="/ignored")
    assert "--delete-after" in flags and not any(f.startswith("--link-dest") for f in flags)


# ─── Snapshot-Läufe ──────────────────────────────────────────────────────────

def test_first_snapshot_copies_with_full_path_and_honours_excludes(env):
    prof, src, dest = env
    assert _run(prof) == rb.EXIT_OK
    snaps = rb.list_snapshots(dest)
    assert len(snaps) == 1
    copy = Path(snaps[0].path) / str(src).lstrip("/")
    assert (copy / "docs" / "a.txt").read_text() == "alpha"
    assert not (copy / ".cache").exists()
    assert (dest / "latest").is_symlink() and os.readlink(dest / "latest") == snaps[0].name
    assert rb.read_marker(dest)["profile"] == "test"
    assert rb.last_status("test")["code"] == 0


def test_second_snapshot_hardlinks_unchanged_files(env):
    prof, src, dest = env
    _run(prof)
    (src / "docs" / "b.txt").write_text("beta changed")
    assert _run(prof) == rb.EXIT_OK
    new, old = rb.list_snapshots(dest)
    rel = str(src).lstrip("/") + "/docs/"
    same = os.stat(Path(old.path) / rel / "a.txt").st_ino == os.stat(Path(new.path) / rel / "a.txt").st_ino
    changed = os.stat(Path(old.path) / rel / "b.txt").st_ino != os.stat(Path(new.path) / rel / "b.txt").st_ino
    assert same and changed
    assert (Path(old.path) / rel / "b.txt").read_text() == "beta"             # alter Stand bleibt


def test_retention_keeps_only_n_newest(env):
    prof, src, dest = env
    for i in range(5):
        f = src / "docs" / "a.txt"
        f.write_text(f"v{i}")
        os.utime(f, (1_700_000_000 + i * 60, 1_700_000_000 + i * 60))   # rsync prüft Grösse + mtime
        assert _run(prof) == rb.EXIT_OK
    snaps = rb.list_snapshots(dest)
    assert len(snaps) == 3
    assert os.readlink(dest / "latest") == snaps[0].name
    rel = str(src).lstrip("/") + "/docs/a.txt"
    assert (Path(snaps[0].path) / rel).read_text() == "v4"
    assert (Path(snaps[2].path) / rel).read_text() == "v2"


def test_prune_handles_readonly_directories(env):
    prof, src, dest = env
    _run(prof)
    _run(prof)
    oldest = rb.list_snapshots(dest)[-1]
    (Path(oldest.path) / str(src).lstrip("/") / "docs").chmod(0o555)
    removed = rb.prune(prof, keep=1, quiet=True)
    assert removed == [oldest.name] and len(rb.list_snapshots(dest)) == 1


def test_dry_run_changes_nothing(env):
    prof, src, dest = env
    assert _run(prof, dry_run=True) == rb.EXIT_OK
    assert os.listdir(dest) == []
    assert rb.last_status("test") is None


def test_interrupted_partial_is_continued_not_listed(env):
    prof, src, dest = env
    (dest / "2026-12-18_010101.partial").mkdir()
    (dest / rb.MARKER).write_text(json.dumps({"profile": "test"}))
    assert rb.list_snapshots(dest) == []
    assert _run(prof) == rb.EXIT_OK
    assert [d for d in os.listdir(dest) if d.endswith(".partial")] == []
    assert len(rb.list_snapshots(dest)) == 1


def test_failed_rsync_keeps_partial_and_old_backups(env, monkeypatch):
    prof, src, dest = env
    _run(prof)
    real = rb._run

    def broken(args):                       # rsync läuft an, bricht aber mit Fehler ab
        real(args)
        return 12
    monkeypatch.setattr(rb, "_run", broken)
    assert _run(prof) == rb.EXIT_ERROR
    assert len(rb.list_snapshots(dest)) == 1                                   # nichts gelöscht
    assert any(d.endswith(".partial") for d in os.listdir(dest))               # Teilstand bleibt für den nächsten Lauf
    assert rb.last_status("test")["code"] == rb.EXIT_ERROR


def test_rsync_23_finishes_with_warning(env, monkeypatch):
    prof, src, dest = env
    real = rb._run

    def fake(args):
        real(args)
        return 23
    monkeypatch.setattr(rb, "_run", fake)
    assert _run(prof) == rb.EXIT_WARN
    assert len(rb.list_snapshots(dest)) == 1


# ─── Schutzmechanismen ───────────────────────────────────────────────────────

def test_refuses_foreign_non_empty_destination(env):
    prof, src, dest = env
    (dest / "wichtig.doc").write_text("nicht anfassen")
    assert _run(prof) == rb.EXIT_ERROR
    assert os.listdir(dest) == ["wichtig.doc"]


def test_marker_of_other_profile_blocks_until_adopted(env):
    prof, src, dest = env
    (dest / rb.MARKER).write_text(json.dumps({"profile": "someone-else"}))
    assert _run(prof) == rb.EXIT_ERROR
    assert _run(prof, adopt=True) == rb.EXIT_OK
    assert rb.read_marker(dest)["profile"] == "test"


def test_missing_source_is_an_error(env):
    prof, src, dest = env
    prof.sources.append(str(src.parent / "gibtsnicht"))
    assert _run(prof) == rb.EXIT_ERROR
    assert os.listdir(dest) == []


def test_missing_destination_parent_is_not_created(env, tmp_path):
    prof, src, dest = env
    prof.dest = str(tmp_path / "nicht" / "da")
    assert _run(prof) == rb.EXIT_ERROR
    assert not (tmp_path / "nicht").exists()


def test_single_missing_destination_folder_is_created(env, tmp_path):
    prof, src, dest = env
    prof.dest = str(tmp_path / "neu")
    assert _run(prof) == rb.EXIT_OK
    assert (tmp_path / "neu" / rb.MARKER).exists()


def test_unmounted_removable_drive_is_detected(monkeypatch):
    assert rb._mount_missing("/run/media/jemand/STICK/backup") is True
    assert rb._mount_missing("/media/STICK") is True
    monkeypatch.setattr(rb.os.path, "ismount", lambda p: p == "/run/media/jemand/STICK")
    assert rb._mount_missing("/run/media/jemand/STICK/backup") is False
    assert rb._mount_missing("/mnt/backup") is False                            # normale Ordner ok


def test_second_run_cannot_start_while_locked(env):
    prof, src, dest = env
    with rb._Lock("test"):
        assert _run(prof) == rb.EXIT_ERROR


def test_invalid_profile_returns_usage_code(env):
    prof, src, dest = env
    prof.keep = 0
    assert _run(prof) == rb.EXIT_USAGE


# ─── Mirror ──────────────────────────────────────────────────────────────────

def test_mirror_removes_deleted_files_inside_sources_only(env):
    prof, src, dest = env
    prof.mode = "mirror"
    assert _run(prof) == rb.EXIT_OK
    mirrored = dest / str(src).lstrip("/")
    assert (mirrored / "docs" / "b.txt").exists()
    (src / "docs" / "b.txt").unlink()
    assert _run(prof) == rb.EXIT_OK
    assert not (mirrored / "docs" / "b.txt").exists() and (mirrored / "docs" / "a.txt").exists()
    assert rb.list_snapshots(dest) == []


# ─── Wiederherstellung ───────────────────────────────────────────────────────

def test_restore_single_file_to_original_location_with_undo(env, tmp_path, monkeypatch):
    prof, src, dest = env
    monkeypatch.setattr(rb, "_real_home", lambda: tmp_path / "home")
    _run(prof)
    target = src / "docs" / "a.txt"
    target.write_text("kaputt überschrieben")
    assert rb.run_restore(prof, "latest", only=str(target), tty=False) == rb.EXIT_OK
    assert target.read_text() == "alpha"
    undo = list((tmp_path / "home" / ".local/share/pachul/restore-undo").rglob("a.txt"))
    assert len(undo) == 1 and undo[0].read_text() == "kaputt überschrieben"


def test_restore_whole_snapshot_brings_back_deleted_folder(env, tmp_path, monkeypatch):
    prof, src, dest = env
    monkeypatch.setattr(rb, "_real_home", lambda: tmp_path / "home")
    _run(prof)
    import shutil
    shutil.rmtree(src / "docs")
    assert rb.run_restore(prof, "latest", tty=False) == rb.EXIT_OK
    assert (src / "docs" / "b.txt").read_text() == "beta"


def test_restore_to_alternative_folder_keeps_originals_untouched(env, tmp_path):
    prof, src, dest = env
    _run(prof)
    (src / "docs" / "a.txt").write_text("neu")
    out = tmp_path / "wiederhergestellt"
    out.mkdir()
    only = str(src / "docs" / "a.txt")
    assert rb.run_restore(prof, "latest", only=only, to=str(out), tty=False) == rb.EXIT_OK
    assert (out / str(src).lstrip("/") / "docs" / "a.txt").read_text() == "alpha"
    assert (src / "docs" / "a.txt").read_text() == "neu"


def test_restore_dry_run_and_validation(env):
    prof, src, dest = env
    _run(prof)
    (src / "docs" / "a.txt").write_text("neu")
    assert rb.run_restore(prof, "latest", only=str(src / "docs" / "a.txt"), dry_run=True, tty=False) == rb.EXIT_OK
    assert (src / "docs" / "a.txt").read_text() == "neu"
    assert rb.run_restore(prof, "latest", only="/etc/passwd", tty=False) == rb.EXIT_USAGE
    assert rb.run_restore(prof, "1999-01-01_000000", tty=False) == rb.EXIT_ERROR


# ─── Zeitplan ────────────────────────────────────────────────────────────────

def test_unit_files_contents():
    p = rb.Profile("home", ["/home/u"], "/mnt/b", schedule="daily")
    service, timer = rb.unit_files(p, python="/usr/bin/python3", script="/usr/share/pachul/my script.py",
                                   profiles_file="/home/u/.config/pachul/backup-profiles.json")
    assert 'ExecStart="/usr/bin/python3" "/usr/share/pachul/my script.py" "--profiles" ' in service
    assert '"run" "home" "--quiet"' in service
    assert "SuccessExitStatus=3" in service and "Nice=19" in service
    assert "OnCalendar=daily" in timer and "Persistent=true" in timer


def test_apply_schedule_writes_and_removes_units(monkeypatch):
    calls = []
    monkeypatch.setattr(rb, "_systemctl", lambda *a: calls.append(a) or 0)
    p = rb.Profile("home", ["/home/u"], "/mnt/b", schedule="weekly")
    assert rb.apply_schedule(p)
    service, timer = rb.unit_names("home")
    assert (rb.SYSTEMD_USER_DIR / service).exists() and (rb.SYSTEMD_USER_DIR / timer).exists()
    assert ("enable", "--now", timer) in calls
    p.schedule = ""
    rb.apply_schedule(p)
    assert not (rb.SYSTEMD_USER_DIR / timer).exists()
    assert ("disable", "--now", timer) in calls


# ─── Kommandozeile ───────────────────────────────────────────────────────────

def test_cli_add_run_list_and_snapshots(env, tmp_path, capsys):
    prof, src, dest = env
    pf = str(tmp_path / "cli.json")
    base = ["--profiles", pf]
    assert rb.main(base + ["add", "cli", "--source", str(src), "--dest", str(dest), "--keep", "2",
                           "--exclude", ".cache/"]) == 0
    assert rb.main(base + ["add", "cli", "--source", str(src), "--dest", str(dest)]) == rb.EXIT_USAGE  # ohne --force
    assert rb.main(base + ["run", "cli", "--quiet"]) == 0
    capsys.readouterr()
    assert rb.main(base + ["snapshots", "cli", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert rb.main(base + ["check", "cli"]) == 0
    assert rb.main(base + ["remove", "cli"]) == 0
    with pytest.raises(SystemExit) as exc:
        rb.main(base + ["run", "cli"])
    assert exc.value.code == rb.EXIT_USAGE


def test_cli_elevates_root_profiles_via_pkexec(env, tmp_path, monkeypatch):
    prof, src, dest = env
    prof.as_root = True
    pf = tmp_path / "root.json"
    rb.save_profile(prof, pf)
    seen = {}
    monkeypatch.setattr(rb.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(rb, "_elevate", lambda tail, f: seen.update(tail=tail, pf=f))
    rb.main(["--profiles", str(pf), "run", "test", "--dry-run"])
    assert seen["tail"] == ["run", "test", "--dry-run"] and seen["pf"] == pf


@pytest.mark.skipif(os.geteuid() != 0, reason="chown braucht root")
def test_give_to_user_never_touches_directories_outside_home(tmp_path, monkeypatch):
    home = tmp_path / "home" / "u"
    deep = home / ".local" / "share" / "pachul" / "x"
    deep.mkdir(parents=True)
    monkeypatch.setenv("PKEXEC_UID", "12345")

    class _PW:
        pw_dir, pw_uid, pw_gid = str(home), 12345, 12345
    monkeypatch.setattr(rb.pwd, "getpwuid", lambda uid: _PW)
    rb._give_to_user(deep)
    assert deep.stat().st_uid == 12345 and (home / ".local").stat().st_uid == 12345
    assert home.stat().st_uid == 0 and home.parent.stat().st_uid == 0 and tmp_path.stat().st_uid == 0
