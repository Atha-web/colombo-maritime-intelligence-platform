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
from app.services import lifecycle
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
        elif s.feed_mode == "simulator":
            record_source(db, "Simulator (DEMO DATA)", "simulator", status="connecting")
        if db.get(DataSource, "SLPA schedule import") is None:
            record_source(db, "SLPA schedule import", "port_schedule", status="not_configured")


def _lifecycle_cycle() -> dict[str, int]:
    with session_scope() as db:
        return lifecycle.run_cycle(db)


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


async def run_runtime(stop: asyncio.Event) -> None:
    s = get_settings()
    await asyncio.to_thread(_ensure_sources)
    tasks: list[asyncio.Task] = [asyncio.create_task(_lifecycle_loop(stop), name="lifecycle")]
    if s.feed_mode == "simulator":
        from app.providers import simulator

        writer = FeedWriter(simulator.SOURCE, "simulator")
        tasks += [asyncio.create_task(writer.run(stop), name="writer"),
                  asyncio.create_task(simulator.run(stop, writer), name="simulator")]
    elif s.feed_mode == "aisstream":
        from app.providers import aisstream

        writer = FeedWriter(aisstream.SOURCE, "ais_stream")
        tasks += [asyncio.create_task(writer.run(stop), name="writer"),
                  asyncio.create_task(aisstream.run(stop, writer), name="aisstream")]
    log.info("Runtime started (feed_mode=%s)", s.feed_mode)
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
