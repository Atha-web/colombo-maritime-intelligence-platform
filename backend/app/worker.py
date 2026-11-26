"""Background runtime: data feed + batched writer + lifecycle engine + maintenance.

Run standalone (`python -m app.worker`, used by docker-compose) or embedded in the API process
(EMBEDDED_WORKER=true, the default for local development).
"""
from __future__ import annotations

import asyncio
import logging
import signal

from app.config import get_settings
from app.db import init_db, session_scope
from app.models import DataSource
from app.services import kpler, lifecycle, slpa
from app.services.feed import FeedWriter
from app.services.ingest import record_source, utcnow

log = logging.getLogger("worker")


def configure_logging() -> None:
    logging.basicConfig(level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _ensure_sources() -> None:
    s = get_settings()
    with session_scope() as db:
        if s.feed_mode == "aisstream":
            if db.get(DataSource, "AISstream") is None:
                record_source(db, "AISstream", "ais_stream", status="connecting" if s.aisstream_api_key else "not_configured")
        # A poller that isn't running must not look healthy: show leftover rows of switched-off sources as not configured.
        for name, running in (("VesselAPI", bool(s.vesselapi_key and s.vesselapi_poll_enabled)),
                              ("MarineTraffic", bool(s.marinetraffic_key and s.marinetraffic_poll_enabled)),
                              ("VesselFinder", bool(s.vesselfinder_key and s.vesselfinder_poll_enabled)),
                              (kpler.SOURCE, bool(s.kpler_api_key and s.kpler_poll_enabled))):
            row = db.get(DataSource, name)
            if row is not None and not running:
                row.status = "not_configured"
        if db.get(DataSource, slpa.SOURCE) is None:
            record_source(db, slpa.SOURCE, "port_schedule", status="not_configured")
        stale = db.get(DataSource, "SLPA schedule import")   # row of the removed CSV importer
        if stale is not None:
            db.delete(stale)


def _backfill_lk_port() -> None:
    """Tag vessels stored before the lk_port column existed (cheap: only rows with a destination and no tag)."""
    from sqlalchemy import select

    from app.classify import parse_srilanka_destination
    from app.models import Vessel

    with session_scope() as db:
        n = 0
        for v in db.scalars(select(Vessel).where(Vessel.destination.like("%L%"), Vessel.lk_port.is_(None))):
            port = parse_srilanka_destination(v.destination)
            if port:
                v.lk_port, n = port, n + 1
        if n:
            log.info("Tagged %d vessel(s) with a Sri Lankan destination", n)


def _lifecycle_cycle() -> dict[str, int]:
    with session_scope() as db:
        promoted = slpa.promote_scheduled(db) + kpler.promote_scheduled(db)   # scheduled ships AIS has now reported
        result = lifecycle.run_cycle(db)
        return {**result, "promoted": promoted}


def _prune() -> int:
    with session_scope() as db:
        return lifecycle.prune(db)


async def _lifecycle_loop(stop: asyncio.Event) -> None:
    interval = get_settings().lifecycle_interval_s
    last_prune = utcnow()
    while not stop.is_set():
        try:
            result = await asyncio.to_thread(_lifecycle_cycle)
            log.debug("lifecycle cycle: %s", result)
            if (utcnow() - last_prune).total_seconds() > 3600:
                removed = await asyncio.to_thread(_prune)
                last_prune = utcnow()
                if removed:
                    log.info("pruned %d old positions", removed)
        except Exception:  # noqa: BLE001
            log.exception("lifecycle cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass


def _slpa_sync(allow_fetch: bool) -> None:
    """One SLPA pass. The watch folder is checked every time; the website only when `allow_fetch` (rate-limited)."""
    s = get_settings()
    url = s.slpa_programme_url if allow_fetch else ""
    try:
        with session_scope() as db:
            res = slpa.sync(db, watch_dir=s.slpa_watch_dir, url=url, agent=s.slpa_user_agent)
        for name, r in res.items():
            log.info("%s: rows=%d new=%d updated=%d unmatched=%d", name, r.rows, r.imported, r.updated, len(r.unmatched))
    except slpa.RobotsDisallowed as exc:
        log.warning("SLPA fetch skipped: %s", exc)
        with session_scope() as db:
            record_source(db, slpa.SOURCE, "port_schedule", error=str(exc), status="blocked_by_robots")
    except Exception as exc:  # noqa: BLE001
        log.exception("SLPA programme sync failed")
        with session_scope() as db:
            record_source(db, slpa.SOURCE, "port_schedule", error=f"{type(exc).__name__}: {exc}")


async def _slpa_loop(stop: asyncio.Event) -> None:
    s = get_settings()
    if not (s.slpa_watch_dir or (s.slpa_programme_url and s.slpa_user_agent)):
        return
    loop = asyncio.get_running_loop()
    next_fetch = 0.0
    while not stop.is_set():
        fetch_due = loop.time() >= next_fetch
        if fetch_due:
            next_fetch = loop.time() + s.slpa_poll_minutes * 60
        await asyncio.to_thread(_slpa_sync, fetch_due)
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except TimeoutError:
            pass


def _kpler_sync() -> None:
    s = get_settings()
    try:
        with session_scope() as db:
            res = kpler.sync(db, key=s.kpler_api_key, unlocode=s.kpler_port_unlocode, max_pages=s.kpler_max_pages,
                             monthly_budget=s.kpler_monthly_budget)
        if res:
            log.info("Kpler calls: %d new=%d updated=%d awaiting=%d", res.calls, res.imported, res.updated, res.awaiting)
    except Exception as exc:  # noqa: BLE001 - keep polling; never log the URL or key
        detail = f"HTTP {exc.code} from Kpler" if hasattr(exc, "code") else str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__} from Kpler"
        log.warning("Kpler sync failed: %s", detail)
        with session_scope() as db:
            record_source(db, kpler.SOURCE, kpler.KIND, error=detail, status="degraded")


async def _kpler_loop(stop: asyncio.Event) -> None:
    s = get_settings()
    while not stop.is_set():
        await asyncio.to_thread(_kpler_sync)
        try:
            await asyncio.wait_for(stop.wait(), timeout=s.kpler_poll_minutes * 60)
        except TimeoutError:
            pass


def _retrain() -> None:
    from app.db import SessionLocal
    from app.ml import train

    with SessionLocal() as db:
        res = train.train(db)
    log.info("ETA model retrain: deployed=%s reason=%s calls=%s samples=%s", res.deployed, res.reason, res.calls, res.samples)


async def _retrain_loop(stop: asyncio.Event) -> None:
    hours = get_settings().ml_retrain_hours
    if hours <= 0:
        return
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=hours * 3600)
        except TimeoutError:
            try:
                await asyncio.to_thread(_retrain)
            except Exception:  # noqa: BLE001
                log.exception("ETA model retrain failed")


async def run_runtime(stop: asyncio.Event) -> None:
    s = get_settings()
    await asyncio.to_thread(_ensure_sources)
    await asyncio.to_thread(_backfill_lk_port)
    tasks: list[asyncio.Task] = [asyncio.create_task(_lifecycle_loop(stop), name="lifecycle"),
                                        asyncio.create_task(_retrain_loop(stop), name="ml-retrain"),
                                        asyncio.create_task(_slpa_loop(stop), name="slpa")]
    if s.feed_mode == "aisstream":
        from app.providers import aisstream

        writer = FeedWriter(aisstream.SOURCE, "ais_stream")
        tasks += [asyncio.create_task(writer.run(stop), name="writer"),
                  asyncio.create_task(aisstream.run(stop, writer), name="aisstream")]
    if s.vesselapi_key and s.vesselapi_poll_enabled:
        from app.providers import vesselapi

        vwriter = FeedWriter(vesselapi.SOURCE, vesselapi.KIND)
        tasks += [asyncio.create_task(vwriter.run(stop), name="vesselapi-writer"),
                  asyncio.create_task(vesselapi.run(stop, vwriter), name="vesselapi")]
    if s.kpler_api_key and s.kpler_poll_enabled:
        tasks.append(asyncio.create_task(_kpler_loop(stop), name="kpler"))
    if s.vesselfinder_key and s.vesselfinder_poll_enabled:
        from app.providers import vesselfinder

        fwriter = FeedWriter(vesselfinder.SOURCE, vesselfinder.KIND)
        tasks += [asyncio.create_task(fwriter.run(stop), name="vesselfinder-writer"),
                  asyncio.create_task(vesselfinder.run(stop, fwriter), name="vesselfinder")]
    if s.marinetraffic_key and s.marinetraffic_poll_enabled:
        from app.providers import marinetraffic

        mwriter = FeedWriter(marinetraffic.SOURCE, marinetraffic.KIND)
        tasks += [asyncio.create_task(mwriter.run(stop), name="marinetraffic-writer"),
                  asyncio.create_task(marinetraffic.run(stop, mwriter), name="marinetraffic")]
    log.info("Runtime started (feed_mode=%s, vesselapi=%s)", s.feed_mode, bool(s.vesselapi_key and s.vesselapi_poll_enabled))
    await stop.wait()
    await asyncio.gather(*tasks, return_exceptions=True)
    log.info("Runtime stopped")


async def _main() -> None:
    configure_logging()
    init_db()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows event loops
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await run_runtime(stop)


if __name__ == "__main__":
    asyncio.run(_main())
