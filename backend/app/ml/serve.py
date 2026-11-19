"""Load the deployed ETA model and apply it on top of the physical baseline."""
from __future__ import annotations

import json
import logging
import math
import threading
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from app.config import get_settings
from app.eta import EtaResult
from app.ml.features import feature_row
from app.models import Vessel

log = logging.getLogger(__name__)
_lock = threading.Lock()
_cache: dict = {"version": None, "bundle": None, "checked": 0.0}


def model_info(model_dir: str | None = None) -> dict | None:
    path = Path(model_dir or get_settings().model_dir) / "current.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _bundle():
    """Return the current model bundle, reloading when a newer version is registered."""
    import time

    with _lock:
        now = time.monotonic()
        if now - _cache["checked"] < 60 and _cache["version"] is not None:
            return _cache["bundle"]
        _cache["checked"] = now
        info = model_info()
        if info is None:
            _cache.update(version=None, bundle=None)
            return None
        if info["version"] != _cache["version"]:
            try:
                import joblib

                _cache["bundle"] = joblib.load(Path(get_settings().model_dir) / f"eta-{info['version']}.joblib")
                _cache["version"] = info["version"]
                log.info("Loaded ETA model %s", info["version"])
            except Exception:  # noqa: BLE001 - a broken artefact must never break serving; fall back to the baseline
                log.exception("Could not load ETA model; using the physical baseline")
                _cache.update(version=None, bundle=None)
        return _cache["bundle"]


def reset_cache() -> None:
    with _lock:
        _cache.update(version=None, bundle=None, checked=0.0)


def apply_model(result: EtaResult, v: Vessel, recent_sogs: list[float]) -> EtaResult:
    """Refine a baseline ETA with the learned model if one is deployed; otherwise return it unchanged."""
    if not result.available or result.position_at is None or v.lat is None:
        return result
    bundle = _bundle()
    if bundle is None:
        return result
    try:
        fr = feature_row(v.lat, v.lon, v.sog, v.cog, recent_sogs, v.category, v.length_m, v.draught_m, result.position_at)
        if fr is None:
            return result
        row, base_h = fr
        mid = base_h * math.exp(float(bundle["mid"].predict([row])[0]))
        lo = base_h * math.exp(float(bundle["lo"].predict([row])[0]))
        hi = base_h * math.exp(float(bundle["hi"].predict([row])[0]))
        lo, hi = min(lo, mid), max(hi, mid)
        t0 = result.position_at
        now = result.generated_at or t0
        return replace(result, method=f"gbm-eta-{bundle['info']['version']}", eta=max(t0 + timedelta(hours=mid), now),
                       lower=max(t0 + timedelta(hours=lo), now), upper=max(t0 + timedelta(hours=hi), now))
    except Exception:  # noqa: BLE001
        log.exception("ML ETA failed; using the physical baseline")
        return result

