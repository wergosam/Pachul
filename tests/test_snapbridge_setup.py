import snapbridge


def _env(monkeypatch, owned, local_hook, have, want=(0, 11, 0), hook=True):
    monkeypatch.setattr(snapbridge, "setup_script", lambda: "/x/pachul-snap-setup")
    monkeypatch.setattr(snapbridge.shutil, "which", lambda *_a, **_k: "/usr/bin/pacman")
    monkeypatch.setattr(snapbridge.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(snapbridge.os.path, "exists", lambda p: local_hook and "hooks" in p)
    monkeypatch.setattr(snapbridge, "_package_owned", lambda: owned)
    monkeypatch.setattr(snapbridge, "installed_version", lambda: have)
    monkeypatch.setattr(snapbridge, "bundled_version", lambda: want)
    monkeypatch.setattr(snapbridge, "hook_installed", lambda: hook)


def test_decisions(monkeypatch):
    _env(monkeypatch, owned=False, local_hook=False, have=None)
    assert snapbridge.setup_needed() == ("install", "missing")
    _env(monkeypatch, owned=False, local_hook=True, have=(0, 8, 0))
    assert snapbridge.setup_needed() == ("install", "outdated")
    _env(monkeypatch, owned=False, local_hook=True, have=(0, 11, 0))
    assert snapbridge.setup_needed() is None
    _env(monkeypatch, owned=False, local_hook=False, have=(0, 11, 0), hook=False)
    assert snapbridge.setup_needed() == ("install", "no-hook")
    _env(monkeypatch, owned=True, local_hook=True, have=(0, 11, 0))
    assert snapbridge.setup_needed() == ("legacy-clean", "old")
    _env(monkeypatch, owned=True, local_hook=False, have=(0, 11, 0))
    assert snapbridge.setup_needed() is None


def test_timeshift_open_cmd(monkeypatch):
    has = lambda *names: (lambda n, **k: "/usr/bin/" + n if n in names else None)
    monkeypatch.setattr(snapbridge.shutil, "which", has("timeshift-gtk", "pkexec"))
    assert snapbridge.timeshift_open_cmd()[0] == "pkexec"
    monkeypatch.setattr(snapbridge.shutil, "which", has("timeshift-gtk", "pkexec", "timeshift-launcher"))
    assert snapbridge.timeshift_open_cmd() == ["timeshift-launcher"]
    monkeypatch.setattr(snapbridge.shutil, "which", has())
    assert snapbridge.timeshift_open_cmd() is None
