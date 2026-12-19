import json

import pytest

from pachul_snap import config, settings


@pytest.fixture(autouse=True)
def _paths(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "c.conf")
    monkeypatch.setattr(settings, "TIMESHIFT_JSON", tmp_path / "timeshift.json")
    monkeypatch.setattr(settings, "CRON_DIR", tmp_path)


def test_rules_roundtrip_and_validation():
    settings.save({"rules": {"mode": "always", "keep": 3}})
    cfg = config.load_config()
    assert (cfg.mode, cfg.keep) == ("always", 3)
    for bad in ({"mode": "x"}, {"keep": -1}, {"critical": "x"}):
        with pytest.raises(ValueError):
            settings.save({"rules": bad})


def test_timeshift_schedule_keeps_other_keys_and_writes_cron(tmp_path):
    settings.TIMESHIFT_JSON.write_text(json.dumps({"backup_device_uuid": "abc", "exclude": ["/x"]}))
    settings._save_timeshift({"schedule": {"daily": True}, "count": {"daily": 4}})
    data = json.loads(settings.TIMESHIFT_JSON.read_text())
    assert data["exclude"] == ["/x"] and data["count_daily"] == "4"
    assert (tmp_path / "timeshift-hourly").exists()
    settings._save_timeshift({"schedule": {"daily": False}})
    assert not (tmp_path / "timeshift-hourly").exists()
