"""Azure Data Factory cost by pipeline / activity.

Azure bills ADF per factory and meter (data movement, orchestration runs, ...), never per
pipeline. So we combine two sources:
  1. the *actual billed* cost per factory/day/meter (Cost Management Query API), and
  2. ADF's own run logs: every activity run reports its billable usage.
finops.adf_costs then spreads each meter's real cost across the activities that consumed it.
Needs Reader on the factory (queryPipelineRuns/queryActivityRuns are read-only operations).
ADF keeps run history for 45 days, so older days cannot be backfilled.
"""
import time
from datetime import UTC, date, datetime, timedelta

import pandas as pd

from .. import db
from . import query_api as q

ADF_SERVICE = "Azure Data Factory v2"
API = "2018-06-01"
# activityType in billingReference -> column
BILLING_COLS = {"datamovement": "dm_hours", "pipelineactivity": "pa_hours",
                "externalactivity": "ext_hours", "executedataflow": "df_hours"}


def list_factories(s, sub_id: str) -> list[dict]:
    res = q._get_all(s, f"{q.ARM}/subscriptions/{sub_id}/resources", {"api-version": "2021-04-01"})
    return [r for r in res if r["type"].lower() == "microsoft.datafactory/factories"]


def _post_paged(s, url: str, body: dict) -> list[dict]:
    out, body = [], dict(body)
    while True:
        for _ in range(5):
            r = s.post(url, params={"api-version": API}, json=body, timeout=120)
            if r.status_code == 429:
                time.sleep(int(r.headers.get("Retry-After", 10)))
                continue
            r.raise_for_status()
            break
        j = r.json()
        out += j.get("value", [])
        if not j.get("continuationToken"):
            return out
        body["continuationToken"] = j["continuationToken"]


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_runs(s, factory: dict, start: date, end: date) -> pd.DataFrame:
    lo = datetime(start.year, start.month, start.day, tzinfo=UTC)
    hi = datetime(end.year, end.month, end.day, tzinfo=UTC) + timedelta(days=1, hours=1)
    window = {"lastUpdatedAfter": _iso(lo), "lastUpdatedBefore": _iso(hi)}
    rows = []
    for run in _post_paged(s, q.ARM + factory["id"] + "/queryPipelineRuns", window):
        acts = _post_paged(s, q.ARM + factory["id"] + f"/pipelineruns/{run['runId']}/queryActivityRuns", window)
        for a in acts:
            started = a.get("activityRunStart") or run["runStart"]
            day = started[:10]
            if not (start.isoformat() <= day <= end.isoformat()):
                continue
            ref = (a.get("output") or {}).get("billingReference") or {}
            row = {"dm_hours": 0.0, "pa_hours": 0.0, "ext_hours": 0.0, "df_hours": 0.0}
            col = BILLING_COLS.get(str(ref.get("activityType", "")).lower())
            if col:
                row[col] = float(sum(b.get("duration", 0) for b in ref.get("billableDuration", [])))
            rows.append({
                "activity_run_id": a["activityRunId"], "date": day,
                "factory_id": factory["id"].lower(), "factory_name": factory["name"],
                "pipeline": a.get("pipelineName") or run["pipelineName"],
                "activity": a["activityName"], "activity_type": a.get("activityType", ""),
                "status": a.get("status", ""), "started": started,
                "duration_ms": a.get("durationInMs"), **row,
            })
    return pd.DataFrame(rows)


def fetch_meter_cost(s, sub_id: str, start: date, end: date) -> pd.DataFrame:
    body = {
        "type": "ActualCost", "timeframe": "Custom",
        "timePeriod": {"from": f"{start}T00:00:00Z", "to": f"{end}T23:59:59Z"},
        "dataset": {
            "granularity": "Daily",
            "aggregation": {"c": {"name": "PreTaxCost", "function": "Sum"},
                            "u": {"name": "PreTaxCostUSD", "function": "Sum"}},
            "grouping": [{"type": "Dimension", "name": "ResourceId"}, {"type": "Dimension", "name": "Meter"}],
            "filter": {"dimensions": {"name": "ServiceName", "operator": "In", "values": [ADF_SERVICE]}},
        },
    }
    cols, rows = q._post_query(s, sub_id, body)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=cols)
    return pd.DataFrame({
        "date": pd.to_datetime(df["UsageDate"].astype(str), format="%Y%m%d").dt.strftime("%Y-%m-%d"),
        "factory_id": df["ResourceId"].str.lower(),
        "meter": df["Meter"].fillna("Unknown"),
        "cost": df["PreTaxCost"].astype(float),
        "cost_usd": df["PreTaxCostUSD"].astype(float),
        "currency": df["Currency"] if "Currency" in df else "USD",
    })


def _start_date(end: date) -> date:
    with db.connect() as con:
        last = con.execute("SELECT MAX(date) FROM adf_activity_run").fetchone()[0]
    if not last:
        return end - timedelta(days=q.BACKFILL_DAYS - 1)
    return min(date.fromisoformat(last), end) - timedelta(days=q.LOOKBACK_DAYS - 1)


def run(days: int | None = None) -> int:
    """Load ADF meter costs and activity runs for complete days (up to D-1 UTC)."""
    end = q.last_complete_day()
    start = end - timedelta(days=days - 1) if days else _start_date(end)
    s = q._session()
    total = 0
    for sub in q.list_subscriptions(s):
        factories = list_factories(s, sub["subscriptionId"])
        if not factories:
            continue
        meters = fetch_meter_cost(s, sub["subscriptionId"], start, end)
        runs = [fetch_runs(s, f, start, end) for f in factories]
        runs = pd.concat([r for r in runs if not r.empty], ignore_index=True) if any(not r.empty for r in runs) else pd.DataFrame()
        with db.connect() as con:
            con.execute("DELETE FROM adf_meter_cost WHERE date BETWEEN ? AND ? AND factory_id IN (%s)"
                        % ",".join("?" * len(factories)),
                        [start.isoformat(), end.isoformat()] + [f["id"].lower() for f in factories])
            if not meters.empty:
                meters.to_sql("adf_meter_cost", con, if_exists="append", index=False)
            if not runs.empty:
                con.executemany(
                    "INSERT OR REPLACE INTO adf_activity_run VALUES (%s)" % ",".join(["?"] * len(runs.columns)),
                    runs[["activity_run_id", "date", "factory_id", "factory_name", "pipeline", "activity",
                          "activity_type", "status", "started", "duration_ms", "dm_hours", "pa_hours",
                          "ext_hours", "df_hours"]].itertuples(index=False, name=None))
        total += len(runs)
        print(f"[adf] {sub['displayName']} {start}..{end}: {len(runs)} activity runs, {len(meters)} meter rows")
    return total
