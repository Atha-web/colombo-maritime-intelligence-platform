"""Train and test the experimental arrival model.

    python -m app.ml.train <folder of extracted CSVs> --test-from 2025-06-06 --source "..."

CSV rows (no header): mmsi, unix_time, lat, lon, sog, cog, is_tanker, length_m; about one row per ship per 10 minutes.

"Arrivals" are inferred: a ship under way that then stays stopped for an hour or more. They are not port records
(a stop may be an anchorage), and the destination is only known afterwards.
"""
from __future__ import annotations

import argparse
import csv
import json
from array import array
from datetime import datetime, timezone
from math import exp, log, nan
from pathlib import Path

import numpy as np

from app.config import get_settings
from app.eta import MIN_USABLE_SPEED_KN, formula_hours, underway_speed
from app.geo import ROUTE_FACTOR, bearing_deg, haversine_nm
from app.ml.arrival import FEATURES, course_off, features

STOP_SOG = 0.8
STOP_MIN_S = 3600
STOP_RADIUS_NM = 0.5
MAX_GAP_S = 3600           # a longer silence ends a voyage: we cannot know what happened in it
MIN_VOYAGE_S = 3600
MIN_VOYAGE_NM = 10.0
SAMPLE_EVERY_S = 1800
MIN_REMAINING_H = 0.5
MAX_REMAINING_H = 72.0
MIN_SAMPLE_NM = 2.0


def load(folder: Path) -> np.ndarray:
    """All rows as an (n, 8) array sorted by ship then time. array.array keeps memory low while reading."""
    flat = array("d")
    for path in sorted(folder.glob("*.csv")):
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.reader(f):
                flat.extend(float(x) if x else nan for x in r)
    rows = np.frombuffer(flat, dtype=np.float64).reshape(-1, 8)
    return rows[np.lexsort((rows[:, 1], rows[:, 0]))]


def voyages(track: np.ndarray):
    """Split one ship's rows into (moving_rows, stop_row): the approach and the first row of the stop that ended it."""
    n, i, start = len(track), 0, 0
    while i < n:
        if i > start and track[i, 1] - track[i - 1, 1] > MAX_GAP_S:
            start = i
        if track[i, 4] > STOP_SOG:
            i += 1
            continue
        j = i
        while (j + 1 < n and track[j + 1, 4] <= STOP_SOG and track[j + 1, 1] - track[j, 1] <= MAX_GAP_S
               and haversine_nm(track[i, 2], track[i, 3], track[j + 1, 2], track[j + 1, 3]) <= STOP_RADIUS_NM):
            j += 1
        if track[j, 1] - track[i, 1] >= STOP_MIN_S:
            leg, stop = track[start:i], track[i]
            if (len(leg) and stop[1] - leg[-1, 1] <= MAX_GAP_S and stop[1] - leg[0, 1] >= MIN_VOYAGE_S
                    and haversine_nm(leg[0, 2], leg[0, 3], stop[2], stop[3]) >= MIN_VOYAGE_NM):
                yield leg, stop
            start = j + 1
        i = j + 1  # a short stop stays inside the current voyage


def samples(leg: np.ndarray, stop: np.ndarray):
    """Moments along one voyage as (features, formula_hours, actual_hours, distance_nm)."""
    last = None
    for k, row in enumerate(leg):
        _, t, lat, lon, sog, cog, tanker, length = row
        if last is not None and t - last < SAMPLE_EVERY_S:
            continue
        actual = (stop[1] - t) / 3600
        if sog < MIN_USABLE_SPEED_KN or not MIN_REMAINING_H <= actual <= MAX_REMAINING_H:
            continue
        dist = haversine_nm(lat, lon, stop[2], stop[3]) * ROUTE_FACTOR  # same distance rule as the app
        if dist < MIN_SAMPLE_NM:
            continue
        recent = [float(s) for s in leg[:k + 1, 4][leg[:k + 1, 1] >= t - 3 * 3600]]
        speed, usable = underway_speed(float(sog), recent)
        x = features(dist, float(sog), speed, usable, course_off(float(cog), bearing_deg(lat, lon, stop[2], stop[3])),
                     bool(tanker), None if np.isnan(length) else float(length))
        last = t
        yield x, formula_hours(dist, speed), actual, dist


def build(rows: np.ndarray, test_from: float) -> dict[str, dict[str, list]]:
    """Whole voyages go to train or test, split by arrival time, so no voyage appears in both."""
    out = {part: {"x": [], "formula": [], "actual": [], "dist": [], "voyages": 0} for part in ("train", "test")}
    edges = np.flatnonzero(np.diff(rows[:, 0])) + 1
    for track in np.split(rows, edges):
        for leg, stop in voyages(track):
            part = out["test" if stop[1] >= test_from else "train"]
            found = False
            for x, formula, actual, dist in samples(leg, stop):
                part["x"].append(x)
                part["formula"].append(formula)
                part["actual"].append(actual)
                part["dist"].append(dist)
                found = True
            part["voyages"] += found
    return out


def _errors(pred: np.ndarray, actual: np.ndarray) -> dict[str, float]:
    err = np.abs(pred - actual)
    return {"mean_h": round(float(err.mean()), 3), "median_h": round(float(np.median(err)), 3),
            "p90_h": round(float(np.percentile(err, 90)), 3)}


def fit(data: dict, *, min_samples_leaf: int = 100, max_iter: int = 300) -> dict:
    from sklearn.ensemble import HistGradientBoostingRegressor

    tr, te = data["train"], data["test"]
    x = np.array(tr["x"])
    y = np.log(np.clip(np.array(tr["actual"]) / np.array(tr["formula"]), 0.2, 8.0))  # clip training outliers only
    common = {"learning_rate": 0.05, "max_iter": max_iter, "max_leaf_nodes": 31, "min_samples_leaf": min_samples_leaf,
              "early_stopping": False, "random_state": 0}
    model = {"mid": HistGradientBoostingRegressor(loss="absolute_error", **common).fit(x, y)}
    for name, q in (("low", 0.1), ("high", 0.9)):
        model[name] = HistGradientBoostingRegressor(loss="quantile", quantile=q, **common).fit(x, y)

    tx, actual, formula, dist = (np.array(te[k]) for k in ("x", "actual", "formula", "dist"))
    ratio = {k: np.array([exp(p) for p in model[k].predict(tx)]) for k in ("mid", "low", "high")}
    ml = formula * ratio["mid"]
    low, high = formula * np.minimum(ratio["low"], ratio["mid"]), formula * np.maximum(ratio["high"], ratio["mid"])
    bands = {}
    for a, b in ((0, 25), (25, 100), (100, 300), (300, 1e9)):
        mask = (dist >= a) & (dist < b)
        if mask.any():
            bands[f"{a}-{int(b) if b < 1e9 else 'up'} nm"] = {
                "samples": int(mask.sum()), "formula": _errors(formula[mask], actual[mask]), "ml": _errors(ml[mask], actual[mask])}
    train_dist = np.array(tr["dist"])
    model["meta"] = {
        "features": FEATURES,
        # Outside this span there are too few training samples to say anything.
        "distance_range_nm": [float(np.ceil(train_dist.min())), float(np.floor(np.percentile(train_dist, 95)))],
        "train": {"voyages": tr["voyages"], "samples": len(tr["x"])},
        "test": {"voyages": te["voyages"], "samples": len(te["x"]),
                 "formula": _errors(formula, actual), "ml": _errors(ml, actual),
                 "range_10_90_contains_actual": round(float(((actual >= low) & (actual <= high)).mean()), 3),
                 "ml_closer_share": round(float((np.abs(ml - actual) < np.abs(formula - actual)).mean()), 3),
                 "by_distance": bands,
                 "median_log_ratio": round(log(float(np.median(actual / formula))), 3)},
    }
    return model


def main() -> None:
    import joblib

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("--test-from", required=True, help="arrivals on or after this UTC date are held out (YYYY-MM-DD)")
    ap.add_argument("--source", required=True, help="where the data came from; stored with the model")
    ap.add_argument("--out", type=Path, default=Path(get_settings().ml_model_path))
    args = ap.parse_args()
    test_from = datetime.strptime(args.test_from, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    rows = load(args.folder)
    print(f"{len(rows):,} rows")
    data = build(rows, test_from)
    del rows
    model = fit(data)
    model["meta"] |= {"source": args.source, "test_from": args.test_from, "trained_at": datetime.now(timezone.utc).isoformat()}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, args.out, compress=3)
    args.out.with_suffix(".json").write_text(json.dumps(model["meta"], indent=2), encoding="utf-8")
    print(json.dumps(model["meta"], indent=2))


if __name__ == "__main__":
    main()
