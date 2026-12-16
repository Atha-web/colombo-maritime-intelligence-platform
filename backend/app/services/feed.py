"""Buffered, batched database writer used by streaming providers.

Provider coroutines call `submit()` (cheap, non-blocking); a background task flushes the buffer once
a second in a worker thread so database writes never stall the WebSocket reader (PRD NFR: 95% of
messages persisted within 10 s).
"""
from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque

from app.db import session_scope
from app.services.ingest import Ingestor, PositionUpdate, StaticUpdate, record_source

log = logging.getLogger(__name__)
MAX_BUFFER = 100_000
MAX_FLUSH_FAILURES = 3   # a batch that fails this many times in a row is dropped, so one bad row cannot stall the feed


class FeedWriter:
    def __init__(self, source: str, kind: str, ingestor: Ingestor | None = None) -> None:
        self.source, self.kind = source, kind
        self.ingestor = ingestor or Ingestor()
        self._positions: deque[PositionUpdate] = deque(maxlen=MAX_BUFFER)
        self._statics: deque[StaticUpdate] = deque(maxlen=MAX_BUFFER)
        self.rejected = 0
        self._reasons: Counter[str] = Counter()
        self._pending_error: tuple[str, str | None] | None = None
        self._pending_status: str | None = None
        self._failures = 0

    def submit(self, update: PositionUpdate | StaticUpdate) -> None:
        (self._positions if isinstance(update, PositionUpdate) else self._statics).append(update)

    def reject(self, reason: str) -> None:
        """Count a record dropped before storage, with the reason (shown on the status page)."""
        self.rejected += 1
        self._reasons[reason] += 1

    def note_error(self, message: str, status: str | None = None) -> None:
        self._pending_error = (message, status)

    def note_status(self, status: str) -> None:
        self._pending_status = status

    def flush(self) -> tuple[int, int]:
        """Write everything buffered so far. Safe to call from a worker thread."""
        statics = [self._statics.popleft() for _ in range(len(self._statics))]
        positions = [self._positions.popleft() for _ in range(len(self._positions))]
        rejected, self.rejected = self.rejected, 0
        reasons, self._reasons = self._reasons, Counter()
        error, self._pending_error = self._pending_error, None
        status, self._pending_status = self._pending_status, None
        if not (statics or positions or rejected or error or status):
            return 0, 0
        try:
            with session_scope() as db:
                a, r = self.ingestor.apply_static(db, statics, reasons=reasons)
                b, s = self.ingestor.apply_positions(db, positions, reasons=reasons)
                ok, bad = a + b, r + s + rejected
                if reasons:
                    log.info("%s rejected %d record(s): %s", self.source, sum(reasons.values()), dict(reasons))
                record_source(db, self.source, self.kind, ok=ok, rejected=bad, reasons=dict(reasons),
                              error=error[0] if error else None, status=error[1] if error else status)
        except Exception:
            self._failures += 1
            if self._failures >= MAX_FLUSH_FAILURES:
                log.exception("%s: dropping %d update(s) after %d failed writes", self.source, len(statics) + len(positions), self._failures)
                self._failures = 0
                return 0, 0
            # The write rolled back: put the batch back so the next flush retries it instead of losing it.
            self._statics.extendleft(reversed(statics))
            self._positions.extendleft(reversed(positions))
            self.rejected += rejected
            self._reasons.update(reasons)
            self._pending_error = self._pending_error or error
            self._pending_status = self._pending_status or status
            raise
        self._failures = 0
        return ok, bad

    async def run(self, stop: asyncio.Event, interval: float = 1.0) -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.flush)
            except Exception:  # noqa: BLE001 - keep the writer alive across transient DB errors
                log.exception("Feed flush failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except TimeoutError:
                pass
        await asyncio.to_thread(self.flush)
