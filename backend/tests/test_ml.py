from datetime import timedelta

import numpy as np
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.geo import PORT_REF, destination_point
from app.ml import arrival, train
from app.models import PortCall, Vessel
from app.services import lifecycle
from app.services.presenters import port_call_out

from .conftest import T0, make_vessel, move


def track(mmsi: int, start: float, speed: float, hours_under_way: float, stop_hours: float = 2.0) -> list[list[float]]:
    """A ship sailing north at a steady speed, then stopped; one row per 10 minutes."""
    rows = []
    steps = int(hours_under_way * 6)
    for i in range(steps + int(stop_hours * 6) + 1):
        lat = 10.0 + min(i, steps) * speed / 6 / 60
        rows.append([mmsi, start + i * 600, lat, 80.0, speed if i < steps else 0.1, 0.0, 0.0, 200.0])
    return rows


def test_a_stop_after_sailing_is_one_voyage_with_the_right_time_left():
    rows = np.array(track(1, 0.0, 12.0, 5.0))
    [(leg, stop)] = list(train.voyages(rows))
    assert stop[1] == 5 * 3600 and len(leg) == 30
    first_features, _, actual_h, dist = next(train.samples(leg, stop))
    assert actual_h == pytest.approx(5.0) and dist == pytest.approx(60 * 1.05, rel=0.01)
    assert len(first_features) == len(arrival.FEATURES)


def test_a_silent_gap_or_a_short_stop_is_not_an_arrival():
    rows = np.array(track(1, 0.0, 12.0, 5.0, stop_hours=0.5))
    assert list(train.voyages(rows)) == []
    gap = np.array(track(1, 0.0, 12.0, 5.0))
    gap[15:, 1] += 4 * 3600  # four silent hours in the middle: the voyage restarts after them
    [(leg, _)] = list(train.voyages(gap))
    assert len(leg) == 15


def test_voyages_are_split_between_train_and_test_by_arrival():
    rows = np.array(track(1, 0.0, 12.0, 5.0) + track(2, 10 * 86400, 12.0, 5.0))
    data = train.build(rows, test_from=5 * 86400)
    assert (data["train"]["voyages"], data["test"]["voyages"]) == (1, 1)


@pytest.fixture
def model_file(tmp_path, monkeypatch):
    """A tiny model trained on ships that all take longer than the formula says."""
    import joblib

    rows = []
    for i in range(40):
        speed = 8.0 + i % 8
        rows += track(i, i * 86400.0, speed, 4.0 + i % 5)
    model = train.fit(train.build(np.array(rows), test_from=30 * 86400), min_samples_leaf=5, max_iter=30)
    path = tmp_path / "model.joblib"
    joblib.dump(model, path)
    monkeypatch.setattr(get_settings(), "ml_model_path", str(path))
    return model


def ship(**over) -> Vessel:
    lat, lon = destination_point(*PORT_REF, 270, 30)
    values = {"category": "cargo", "lat": lat, "lon": lon, "sog": 12.0, "cog": 90.0, "length_m": 200.0, "position_at": T0}
    return Vessel(**(values | over))


def test_predicts_only_for_situations_like_the_training_data(model_file):
    result = arrival.predict(ship(), [12.0] * 6, T0)
    assert result.note is None and T0 < result.lower <= result.eta <= result.upper
    far_lat, far_lon = destination_point(*PORT_REF, 270, 2000)
    for vessel, words in ((ship(position_at=T0 - timedelta(hours=2)), "old"), (ship(sog=0.1), "not under way"),
                          (ship(lat=far_lat, lon=far_lon), "range"), (ship(category="passenger"), "cargo")):
        refused = arrival.predict(vessel, [], T0)
        assert refused.eta is None and words in refused.note


def test_without_a_model_the_call_says_so_and_formula_results_are_unchanged(db, ingestor, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "ml_model_path", str(tmp_path / "missing.joblib"))
    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", 6.9, 78.9, T0, sog=12.0)
    lifecycle.run_cycle(db, now=T0)
    call = db.scalar(select(PortCall))
    out = port_call_out(call, T0)
    assert out.eta is not None and out.eta_ml is None and out.eta_ml_note == "No ML model installed"


def test_the_ml_estimate_is_stored_beside_the_formula_and_never_moves_berthing(db, ingestor, model_file, monkeypatch):
    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", 6.95, 79.35, T0, sog=12.0)
    lifecycle.run_cycle(db, now=T0)
    call = db.scalar(select(PortCall))
    out = port_call_out(call, T0)
    assert out.eta_ml.label == "EXPERIMENTAL ML ESTIMATE" and out.eta is not None
    berth_with_ml = call.berth_time_predicted
    monkeypatch.setattr(get_settings(), "ml_model_path", "missing.joblib")
    lifecycle.run_cycle(db, now=T0)
    assert call.berth_time_predicted == berth_with_ml and call.ml_eta_predicted is None
