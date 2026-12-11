"""Day 7 - housekeeping: documents left in 'processing' by a restart are marked failed."""
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import update

from app.db import Document, SessionLocal

log = logging.getLogger("maintenance")

STALE_MESSAGE = "Processing was interrupted. Please upload the file again."
SWEEP_INTERVAL_SECONDS = 300
STALE_AFTER_MINUTES = 15

_started = False
_lock = threading.Lock()


def sweep_stale_documents(max_age_minutes: float = STALE_AFTER_MINUTES) -> int:
    """Mark documents still 'processing' after max_age_minutes as failed. Returns how many."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
    with SessionLocal() as db:
        result = db.execute(
            update(Document)
            .where(Document.status == "processing", Document.created_at < cutoff)
            .values(status="failed", error=STALE_MESSAGE)
        )
        db.commit()
        return int(result.rowcount or 0)


def _loop() -> None:
    while True:
        time.sleep(SWEEP_INTERVAL_SECONDS)
        try:
            count = sweep_stale_documents()
            if count:
                log.warning("Marked %d stuck document(s) as failed", count)
        except Exception:  # noqa: BLE001 - housekeeping must never crash the server
            log.exception("Stale document sweep failed")


def start_maintenance() -> None:
    """Call once at startup. Runs one sweep right away, then every few minutes in the background.

    At startup nothing can still be processing (the previous process is gone), so every
    'processing' document is stale. This assumes a single server instance, as deployed.
    """
    global _started
    with _lock:
        if _started:
            return
        _started = True
    try:
        count = sweep_stale_documents(0)
        if count:
            log.warning("Startup: marked %d interrupted document(s) as failed", count)
    except Exception:  # noqa: BLE001
        log.exception("Startup sweep failed")
    threading.Thread(target=_loop, name="maintenance", daemon=True).start()
