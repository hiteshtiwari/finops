"""In-process daily ingest for hosts without cron/Task Scheduler (containers, App Service).

Runs jobs.run_daily at SCHEDULE_UTC every day, and once at startup if the data is behind
(catching up after downtime). It assumes ONE running instance: with several, each would ingest.
"""
import logging
import threading
from datetime import UTC, datetime, timedelta

from . import config, db, jobs

log = logging.getLogger("finops.scheduler")
state: dict = {"enabled": False, "last_run": None, "last_status": None, "next_run": None}
_running = threading.Lock()


def _next_run(now: datetime, hhmm: str) -> datetime:
    hour, minute = (int(x) for x in hhmm.split(":"))
    t = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def _is_behind() -> bool:
    from .ingest.query_api import last_complete_day

    with db.connect() as con:
        last = con.execute("SELECT MAX(date) FROM cost_daily WHERE source='query'").fetchone()[0]
    return last is None or last < last_complete_day().isoformat()


def run_once() -> None:
    if not _running.acquire(blocking=False):
        log.warning("ingest already running; skipping")
        return
    try:
        state["last_run"] = datetime.now(UTC).isoformat(timespec="seconds")
        log.info("daily ingest starting")
        jobs.run_daily()
        state["last_status"] = "ok"
    except Exception:  # noqa: BLE001 - keep the scheduler alive
        log.exception("daily ingest failed")
        state["last_status"] = "error"
    finally:
        _running.release()


def _loop(stop: threading.Event) -> None:
    try:
        if _is_behind():
            run_once()
    except Exception:  # noqa: BLE001
        log.exception("startup catch-up check failed")
    while not stop.is_set():
        now = datetime.now(UTC)
        nxt = _next_run(now, config.SCHEDULE_UTC)
        state["next_run"] = nxt.isoformat(timespec="seconds")
        if stop.wait((nxt - now).total_seconds()):
            return
        run_once()


def start() -> tuple[threading.Thread, threading.Event]:
    _next_run(datetime.now(UTC), config.SCHEDULE_UTC)  # validate SCHEDULE_UTC early
    stop = threading.Event()
    thread = threading.Thread(target=_loop, args=(stop,), name="finops-scheduler", daemon=True)
    state["enabled"] = True
    thread.start()
    log.info("scheduler started; daily at %s UTC", config.SCHEDULE_UTC)
    return thread, stop
