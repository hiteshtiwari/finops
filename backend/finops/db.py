import sqlite3
from contextlib import contextmanager
from datetime import UTC

import pandas as pd

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS cost_daily (
    date              TEXT NOT NULL,   -- YYYY-MM-DD
    subscription_id   TEXT NOT NULL,
    subscription_name TEXT NOT NULL,
    service           TEXT NOT NULL,   -- Azure service (ServiceName)
    resource_group    TEXT NOT NULL DEFAULT '',
    meter_category    TEXT NOT NULL DEFAULT '',  -- "activity" level (export source only)
    meter_name        TEXT NOT NULL DEFAULT '',
    resource_id       TEXT NOT NULL DEFAULT '',
    vertical          TEXT NOT NULL,
    tenant            TEXT NOT NULL,
    cost              REAL NOT NULL,   -- in billing currency
    cost_usd          REAL,            -- same cost in USD (NULL if the source did not provide it)
    currency         TEXT NOT NULL DEFAULT 'USD',
    source            TEXT NOT NULL,   -- 'query' | 'export' | 'mock'
    tags              TEXT NOT NULL DEFAULT '{}'  -- all tags as JSON (RG tags for 'query', resource tags for 'export')
);
CREATE INDEX IF NOT EXISTS ix_cost_date ON cost_daily(date);
CREATE INDEX IF NOT EXISTS ix_cost_sub ON cost_daily(subscription_id, date);

-- Data Factory: one row per activity run (from ADF's own run logs) ...
CREATE TABLE IF NOT EXISTS adf_activity_run (
    activity_run_id TEXT PRIMARY KEY,
    date            TEXT NOT NULL,   -- UTC day the activity started
    factory_id      TEXT NOT NULL,
    factory_name    TEXT NOT NULL,
    pipeline        TEXT NOT NULL,
    activity        TEXT NOT NULL,
    activity_type   TEXT NOT NULL,   -- Copy, Lookup, ExecuteDataFlow, ...
    status          TEXT NOT NULL,
    started         TEXT NOT NULL,
    duration_ms     INTEGER,
    dm_hours        REAL NOT NULL DEFAULT 0,   -- billable DIU-hours (data movement)
    pa_hours        REAL NOT NULL DEFAULT 0,   -- billable hours, pipeline activities
    ext_hours       REAL NOT NULL DEFAULT 0,   -- billable hours, external activities
    df_hours        REAL NOT NULL DEFAULT 0    -- billable vCore-hours, data flows
);
CREATE INDEX IF NOT EXISTS ix_adf_run_date ON adf_activity_run(date);
-- ... and the actual billed ADF cost per factory, day and meter (from Cost Management).
CREATE TABLE IF NOT EXISTS adf_meter_cost (
    date       TEXT NOT NULL,
    factory_id TEXT NOT NULL,
    meter      TEXT NOT NULL,
    cost       REAL NOT NULL,
    cost_usd   REAL,
    currency   TEXT NOT NULL DEFAULT 'USD'
);
CREATE INDEX IF NOT EXISTS ix_adf_meter_date ON adf_meter_cost(date);

-- Prefer detailed export rows over query rows for the same subscription+day.
CREATE VIEW IF NOT EXISTS cost_v AS
SELECT * FROM cost_daily c
WHERE c.source <> 'query'
   OR NOT EXISTS (SELECT 1 FROM cost_daily e
                  WHERE e.source = 'export'
                    AND e.subscription_id = c.subscription_id
                    AND e.date = c.date);
"""


@contextmanager
def connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH, timeout=30)  # wait for a concurrent writer instead of failing
    con.executescript(SCHEMA)
    have = [r[1] for r in con.execute("PRAGMA table_info(cost_daily)")]
    if "tags" not in have:
        con.execute("ALTER TABLE cost_daily ADD COLUMN tags TEXT NOT NULL DEFAULT '{}'")
    if "cost_usd" not in have:
        con.execute("ALTER TABLE cost_daily ADD COLUMN cost_usd REAL")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def backup(dest_dir: str, keep: int = 7) -> str:
    """Consistent online copy of the database into dest_dir, keeping the newest `keep` files."""
    from datetime import datetime
    from pathlib import Path

    out = Path(dest_dir)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"finops-{datetime.now(UTC):%Y%m%d-%H%M%S}.db"
    with connect() as src:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    for old in sorted(out.glob("finops-*.db"))[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return str(target)


def replace_rows(df: pd.DataFrame, source: str) -> int:
    """Idempotently replace rows for (source, subscription, date range) with df."""
    if df.empty:
        return 0
    df = df.copy()
    df["source"] = source
    with connect() as con:
        for sub, g in df.groupby("subscription_id"):
            con.execute(
                "DELETE FROM cost_daily WHERE source=? AND subscription_id=? AND date BETWEEN ? AND ?",
                (source, sub, g["date"].min(), g["date"].max()),
            )
        df.to_sql("cost_daily", con, if_exists="append", index=False)
    return len(df)


def load(start: str | None = None, end: str | None = None) -> pd.DataFrame:
    sql, params = "SELECT * FROM cost_v WHERE 1=1", []
    if start:
        sql += " AND date >= ?"
        params.append(start)
    if end:
        sql += " AND date <= ?"
        params.append(end)
    with connect() as con:
        return pd.read_sql_query(sql, con, params=params)
