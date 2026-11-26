"""Test configuration. Environment is set BEFORE the app is imported so it binds to a throwaway database."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="cmi-test-")
os.environ.update({
    # TEST_DATABASE_URL runs the suite on PostgreSQL (CI does). The tests drop every table: never point it at real data.
    "DATABASE_URL": os.environ.get("TEST_DATABASE_URL") or "sqlite:///" + _tmp.replace("\\", "/") + "/test.db",
    "EMBEDDED_WORKER": "false",
    "FEED_MODE": "none",
    "APP_ENV": "test",
    "STATIONARY_DWELL_MINUTES": "10",
    "POSITION_MIN_INTERVAL_S": "60",
    "RATE_LIMIT_PER_MINUTE": "100000",
})

from datetime import datetime, timezone  # noqa: E402

import pytest  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app import models  # noqa: E402,F401
from app.services.ingest import Ingestor, PositionUpdate, StaticUpdate  # noqa: E402

T0 = datetime(2026, 11, 19, 6, 0, tzinfo=timezone.utc)


@pytest.fixture()
def db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def ingestor():
    return Ingestor()


def make_vessel(db, ingestor, mmsi="636000001", name="TEST CARRIER", ship_type=70, destination="COLOMBO",
                imo=None, now=T0):
    ingestor.apply_static(db, [StaticUpdate(mmsi=mmsi, source="test", name=name, ship_type=ship_type,
                                            destination=destination, imo=imo)], now=now)
    db.commit()


def move(db, ingestor, mmsi, lat, lon, at, sog=12.0, nav=0):
    """Deliver one position report observed at `at` and received at `at`."""
    ingestor.apply_positions(db, [PositionUpdate(mmsi=mmsi, lat=lat, lon=lon, observed_at=at, source="test",
                                                 sog=sog, cog=90.0, nav_status=nav)], now=at)
    db.commit()
