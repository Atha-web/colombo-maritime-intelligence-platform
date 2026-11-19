"""The learned ETA model: trains only on enough real history, deploys only if it beats the baseline.

Voyages here are generated inside the test purely to exercise the training pipeline; nothing is stored in the app.
"""
import random
from datetime import timedelta

import pytest

pytest.importorskip("sklearn")

from app.eta import predict_eta  # noqa: E402
from app.ml import serve, train  # noqa: E402
from app.models import PortCall, Position, Vessel  # noqa: E402

from .conftest import T0  # noqa: E402


def add_voyage(db, i, rng, slowdown: float):
    """A cargo ship approaching along 6.95N. `slowdown` is the speed fraction kept in the last 80 nm."""
    v0 = rng.uniform(12.5, 16.0)
    dist = rng.uniform(250, 420)
    vessel = Vessel(mmsi=f"6360{i:05d}", name=f"V{i}", name_norm=f"V{i}", category="cargo", is_commercial=True,
                    length_m=200.0, draught_m=10.0, created_at=T0, updated_at=T0)
    db.add(vessel)
    db.flush()
    t = T0 + timedelta(hours=i * 90)
    while dist > 0:
        v = v0 * (slowdown if dist < 80 else 1.0) * rng.uniform(0.97, 1.03)
        db.add(Position(vessel_id=vessel.id, lat=6.95, lon=79.72 - dist / 59.5, sog=v, cog=90.0, observed_at=t,
                        received_at=t, source="t"))
        dist -= v * 0.25
        t += timedelta(minutes=15)
    db.add(PortCall(vessel_id=vessel.id, status="departed", opened_at=T0, updated_at=T0, arrival_actual=t))


def seed(db, n, slowdown, seed_=1):
    rng = random.Random(seed_)
    for i in range(n):
        add_voyage(db, i, rng, slowdown)
    db.commit()


def test_not_enough_history_is_not_trained(db, tmp_path):
    seed(db, 5, 0.7)
    res = train.train(db, model_dir=str(tmp_path), min_calls=30)
    assert not res.deployed and "Not enough history" in res.reason and res.calls == 5
    assert not list(tmp_path.iterdir())


def test_model_deploys_when_it_beats_the_baseline(db, tmp_path, monkeypatch):
    seed(db, 48, 0.65)  # ships slow down near port, which the speed-only baseline cannot know
    res = train.train(db, model_dir=str(tmp_path), min_calls=30)
    assert res.deployed, res.reason
    assert res.metrics["mae_model_h"] < res.metrics["mae_baseline_h"] * 0.95
    assert 0.65 <= res.metrics["interval_coverage"] <= 0.95
    assert (tmp_path / "current.json").exists() and list(tmp_path.glob("eta-*.joblib"))

    # Serving: the model moves a baseline ETA later, in the direction the data say is right.
    monkeypatch.setattr(serve.get_settings(), "model_dir", str(tmp_path))
    serve.reset_cache()
    vessel = Vessel(mmsi="636099999", name="LIVE", name_norm="LIVE", category="cargo", is_commercial=True,
                    length_m=200.0, draught_m=10.0, lat=6.95, lon=79.72 - 300 / 59.5, sog=14.0, cog=90.0,
                    position_at=T0, created_at=T0, updated_at=T0)
    base = predict_eta(vessel.lat, vessel.lon, 14.0, T0, [14.0] * 10, now=T0)
    refined = serve.apply_model(base, vessel, [14.0] * 10)
    assert refined.method.startswith("gbm-eta-") and refined.eta > base.eta
    assert refined.lower <= refined.eta <= refined.upper
    serve.reset_cache()


def test_model_is_rejected_when_baseline_is_already_good(db, tmp_path):
    seed(db, 48, 1.0, seed_=7)  # constant speed: nothing for the model to learn
    res = train.train(db, model_dir=str(tmp_path), min_calls=30)
    assert not res.deployed
    assert "not clearly better" in res.reason or "poorly calibrated" in res.reason
    assert not (tmp_path / "current.json").exists()


def test_apply_model_without_a_deployed_model_returns_the_baseline(tmp_path, monkeypatch):
    monkeypatch.setattr(serve.get_settings(), "model_dir", str(tmp_path))
    serve.reset_cache()
    vessel = Vessel(mmsi="636099998", name="X", name_norm="X", category="cargo", lat=7.0, lon=75.0, sog=14.0,
                    position_at=T0, created_at=T0, updated_at=T0)
    base = predict_eta(7.0, 75.0, 14.0, T0, [14.0] * 5, now=T0)
    assert serve.apply_model(base, vessel, [14.0] * 5) is base
