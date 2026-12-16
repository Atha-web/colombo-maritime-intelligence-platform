from sqlalchemy import select

from app import worker
from app.config import get_settings
from app.models import DataSource, Vessel
from app.services.ingest import record_source

from .conftest import make_vessel


def test_switched_off_sources_show_as_not_configured(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "marinetraffic_key", "")
    monkeypatch.setattr(get_settings(), "vesselapi_poll_enabled", False)
    record_source(db, "MarineTraffic", "ais_rest", ok=1, status="connected")
    record_source(db, "VesselAPI", "ais_rest", ok=1, status="connected")             # poller is switched off
    record_source(db, "SLPA schedule import", "port_schedule", status="connected")   # row of the removed importer
    db.commit()
    worker._ensure_sources()
    db.expire_all()
    assert db.get(DataSource, "MarineTraffic").status == "not_configured"
    assert db.get(DataSource, "VesselAPI").status == "not_configured"
    assert db.get(DataSource, "SLPA schedule import") is None
    assert db.get(DataSource, "SLPA Berthing Programme") is not None


def test_backfill_tags_vessels_with_a_sri_lankan_destination(db, ingestor):
    make_vessel(db, ingestor, destination="GALLE")
    v = db.scalar(select(Vessel))
    v.lk_port = None
    db.commit()
    worker._backfill_lk_port()
    db.expire_all()
    assert db.scalar(select(Vessel)).lk_port is not None


def test_kpler_failure_is_recorded_without_the_key(db, monkeypatch):
    from app.services import kpler
    s = get_settings()
    monkeypatch.setattr(s, "kpler_api_key", "SECRETKEY")

    def boom(*a, **k):
        raise RuntimeError("https://api.kpler.com/?key=SECRETKEY")

    monkeypatch.setattr(kpler, "sync", boom)
    worker._kpler_sync()
    db.expire_all()
    row = db.get(DataSource, kpler.SOURCE)
    assert row.status == "degraded" and "SECRETKEY" not in (row.last_error or "")
