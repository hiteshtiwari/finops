"""The daily ingest job, shared by the CLI, the Task Scheduler/cron entry point and the built-in scheduler."""
import logging

from . import config, db

log = logging.getLogger("finops.jobs")


def run_daily(days: int | None = None) -> dict:
    """Incremental load up to D-1: Query API costs, then ADF run logs, then exports if configured.

    The ADF and export steps are best-effort so a failure there never blocks the main cost load.
    """
    from .ingest import adf, query_api

    result = {"query_rows": query_api.run(days)}
    log.info("query ingest: %s rows", result["query_rows"])
    try:
        result["adf_activity_runs"] = adf.run(days)
    except Exception:  # noqa: BLE001
        log.exception("ADF ingest failed (continuing)")
        result["adf_activity_runs"] = None
    if config.EXPORT_LOCAL_DIR or (config.EXPORT_BLOB_CONNECTION_STRING and config.EXPORT_BLOB_CONTAINER):
        try:
            from .ingest import exports
            result["export_rows"] = exports.run()
        except Exception:  # noqa: BLE001
            log.exception("export ingest failed (continuing)")
            result["export_rows"] = None
    if config.BACKUP_DIR:
        try:
            result["backup"] = db.backup(config.BACKUP_DIR, config.BACKUP_KEEP)
        except Exception:  # noqa: BLE001
            log.exception("backup failed")
    return result
