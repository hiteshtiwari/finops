"""Usage: python -m finops.cli <command>
  serve                 run the API + dashboard (production-style, single process)
  daily                 the scheduled job: incremental ingest up to D-1 (+ADF, exports, backup)
  ingest-query [days]   load complete days up to D-1 (incremental; pass days to force a backfill)
  ingest-adf [days]     Data Factory run logs + billed meter cost (for pipeline/activity cost)
  ingest-exports        load export CSVs (local dir or blob container)
  backup [dir]          copy the database to dir (default BACKUP_DIR), keeping the newest BACKUP_KEEP
  seed-mock [days]      load synthetic data for offline testing
  clear-mock            delete synthetic data
  hikes                 print detected hikes (vertical x service)
"""
import json
import logging
import sys

from . import analytics, config, db


def main(argv: list[str]) -> int:
    logging.basicConfig(level=config.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("azure", "urllib3", "msal"):  # the Azure SDK logs full HTTP headers at INFO
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cmd = argv[0] if argv else ""
    arg = argv[1] if len(argv) > 1 else None
    days = int(arg) if arg and arg.isdigit() else None
    if cmd == "serve":
        import uvicorn
        uvicorn.run("finops.api:app", host=config.HOST, port=config.PORT, workers=1,
                    proxy_headers=True, forwarded_allow_ips="*")
    elif cmd == "daily":
        from . import jobs
        print(json.dumps(jobs.run_daily(days), default=str))
    elif cmd == "ingest-query":
        from .ingest import query_api
        print(query_api.run(days), "rows")
    elif cmd == "ingest-adf":
        from .ingest import adf
        print(adf.run(days), "activity runs")
    elif cmd == "ingest-exports":
        from .ingest import exports
        print(exports.run(), "rows")
    elif cmd == "backup":
        dest = arg or config.BACKUP_DIR
        if not dest:
            print("give a directory or set BACKUP_DIR")
            return 1
        print(db.backup(dest, config.BACKUP_KEEP))
    elif cmd == "seed-mock":
        from . import mock
        print(mock.seed(days or 60), "rows")
    elif cmd == "clear-mock":
        with db.connect() as con:
            con.execute("DELETE FROM cost_daily WHERE source='mock'")
    elif cmd == "hikes":
        print(json.dumps(analytics.detect_hikes(["vertical", "service"]), indent=2, default=str))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
