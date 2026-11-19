"""Train, evaluate and register the learned ETA model.

Approach: the physical baseline (route distance / speed) is kept as the backbone and a gradient-boosting
model learns the *log-ratio* between the true remaining time and the baseline's. Two quantile models
give an 80% interval. Training data are real completed Colombo calls collected by this platform
(positions before the inferred arrival). A model is only deployed when, on held-out voyages, it is
clearly more accurate than the baseline and its interval is reasonably calibrated.

Run:  python -m app.ml.train            (needs scikit-learn; see requirements.txt)
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.ml.features import FEATURES, feature_row
from app.models import PortCall, Position, Vessel
from app.services.ingest import utcnow

log = logging.getLogger(__name__)

LOOKBACK = timedelta(hours=72)
MIN_GAP = timedelta(minutes=15)
MIN_REMAINING_H = 0.25
MIN_DISTANCE_NM = 5.0
MIN_IMPROVEMENT = 0.05   # model must cut holdout MAE by at least 5%
COVERAGE_RANGE = (0.65, 0.95)  # empirical coverage of the nominal 80% interval


@dataclass
class TrainResult:
    deployed: bool
    reason: str
    version: str | None = None
    calls: int = 0
    samples: int = 0
    metrics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def build_dataset(db: Session) -> tuple[list[list[float]], list[float], list[int], list[float], list[float]]:
    """X, y (log ratio), call ids, baseline hours, actual hours."""
    calls = db.scalars(select(PortCall).where(PortCall.arrival_actual.is_not(None),
                                              PortCall.status.in_(("anchorage", "berthed", "departing", "departed")))).all()
    X: list[list[float]] = []
    y: list[float] = []
    groups: list[int] = []
    base_h: list[float] = []
    act_h: list[float] = []
    for call in calls:
        v = db.get(Vessel, call.vessel_id)
        if v is None:
            continue
        end = call.arrival_actual
        pos = db.execute(select(Position.observed_at, Position.lat, Position.lon, Position.sog, Position.cog)
                         .where(Position.vessel_id == v.id, Position.observed_at >= end - LOOKBACK,
                                Position.observed_at < end).order_by(Position.observed_at)).all()
        last_kept = None
        for i, p in enumerate(pos):
            if last_kept is not None and p.observed_at - last_kept < MIN_GAP:
                continue
            actual = (end - p.observed_at).total_seconds() / 3600
            if actual < MIN_REMAINING_H:
                continue
            window = [q.sog for q in pos[:i + 1] if q.sog is not None and p.observed_at - q.observed_at <= timedelta(hours=3)]
            fr = feature_row(p.lat, p.lon, p.sog, p.cog, window[-40:], v.category, v.length_m, v.draught_m, p.observed_at)
            if fr is None or fr[0][0] < MIN_DISTANCE_NM:
                continue
            row, bh = fr
            X.append(row)
            y.append(max(-1.5, min(1.5, math.log(actual / bh))))
            groups.append(call.id)
            base_h.append(bh)
            act_h.append(actual)
            last_kept = p.observed_at
    return X, y, groups, base_h, act_h


def _fit(X, y, loss: str = "squared_error", quantile: float | None = None):
    from sklearn.ensemble import HistGradientBoostingRegressor

    kw = dict(max_iter=200, learning_rate=0.06, max_depth=4, min_samples_leaf=20, l2_regularization=1.0, random_state=0)
    if quantile is not None:
        return HistGradientBoostingRegressor(loss="quantile", quantile=quantile, **kw).fit(X, y)
    return HistGradientBoostingRegressor(loss=loss, **kw).fit(X, y)


def _mae(pred: list[float], actual: list[float]) -> float:
    return sum(abs(p - a) for p, a in zip(pred, actual)) / len(actual)


def train(db: Session, model_dir: str | None = None, min_calls: int | None = None, min_samples: int = 400,
          now: datetime | None = None) -> TrainResult:
    try:
        import joblib
        import numpy as np
    except ImportError:
        return TrainResult(False, "scikit-learn is not installed")

    settings = get_settings()
    now = now or utcnow()
    min_calls = settings.ml_min_calls if min_calls is None else min_calls
    X, y, groups, base_h, act_h = build_dataset(db)
    n_calls = len(set(groups))
    if n_calls < min_calls or len(X) < min_samples:
        return TrainResult(False, f"Not enough history: {n_calls} of {min_calls} completed calls, "
                                  f"{len(X)} of {min_samples} samples.", calls=n_calls, samples=len(X))

    Xa, ya = np.array(X), np.array(y)
    # Deterministic split BY CALL so no voyage appears in both sets (prevents leakage).
    hold = np.array([g % 4 == 0 for g in groups])
    if hold.sum() < 50 or (~hold).sum() < 100:
        return TrainResult(False, "Too few samples to hold out a validation set.", calls=n_calls, samples=len(X))
    mid, lo, hi = _fit(Xa[~hold], ya[~hold]), _fit(Xa[~hold], ya[~hold], quantile=0.1), _fit(Xa[~hold], ya[~hold], quantile=0.9)

    bh, ah = np.array(base_h)[hold], np.array(act_h)[hold]
    pred_h = bh * np.exp(mid.predict(Xa[hold]))
    lo_h, hi_h = bh * np.exp(lo.predict(Xa[hold])), bh * np.exp(hi.predict(Xa[hold]))
    mae_base, mae_model = _mae(list(bh), list(ah)), _mae(list(pred_h), list(ah))
    coverage = float(np.mean((ah >= np.minimum(lo_h, hi_h)) & (ah <= np.maximum(lo_h, hi_h))))
    metrics = {"holdout_samples": int(hold.sum()), "mae_baseline_h": round(mae_base, 3), "mae_model_h": round(mae_model, 3),
               "improvement": round(1 - mae_model / mae_base, 3) if mae_base else 0.0, "interval_coverage": round(coverage, 3)}

    if mae_model > mae_base * (1 - MIN_IMPROVEMENT):
        return TrainResult(False, "The learned model is not clearly better than the physical baseline, so it was not deployed.",
                           calls=n_calls, samples=len(X), metrics=metrics)
    if not (COVERAGE_RANGE[0] <= coverage <= COVERAGE_RANGE[1]):
        return TrainResult(False, f"Model intervals are poorly calibrated (coverage {coverage:.0%}); not deployed.",
                           calls=n_calls, samples=len(X), metrics=metrics)

    # Refit on everything for the deployed artefact.
    final = {"mid": _fit(Xa, ya), "lo": _fit(Xa, ya, quantile=0.1), "hi": _fit(Xa, ya, quantile=0.9)}
    version = now.strftime("%Y%m%d%H%M")
    out = Path(model_dir or settings.model_dir)
    out.mkdir(parents=True, exist_ok=True)
    info = {"version": version, "trained_at": now.isoformat(), "calls": n_calls, "samples": len(X), "features": FEATURES,
            "metrics": metrics}
    joblib.dump({**final, "info": info}, out / f"eta-{version}.joblib")
    (out / "current.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    log.info("Deployed ETA model %s: %s", version, metrics)
    return TrainResult(True, "Deployed", version=version, calls=n_calls, samples=len(X), metrics=metrics)


def main() -> int:
    from app.db import SessionLocal, init_db

    logging.basicConfig(level="INFO")
    init_db()
    with SessionLocal() as db:
        res = train(db)
    print(json.dumps(res.to_dict(), indent=2))
    return 0 if res.deployed else 1


if __name__ == "__main__":
    raise SystemExit(main())
