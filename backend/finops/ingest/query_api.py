"""Daily cost via the Azure Cost Management Query API.

The Query API caps the number of groupings, so we group by ServiceName + ResourceId and
look tags up from Azure Resource Manager: resource tags, falling back to the resource group's.
Tags are the *current* tags at ingest time (Azure does not keep tag history), so days that are
not re-pulled keep the tags they had when loaded.
For meter ("activity") detail use the Exports ingester.
"""
import json
import time
from datetime import UTC, date, datetime, timedelta

import pandas as pd
import requests
from azure.identity import ClientSecretCredential

from .. import config, db

ARM = "https://management.azure.com"
QUERY_API = "2023-11-01"


def _credential():
    """Service principal if a client secret is configured; otherwise DefaultAzureCredential, which
    covers a managed identity (App Service / Container Apps) and `az login` on a developer machine.
    With a *system-assigned* managed identity leave the AZURE_* variables unset."""
    if config.AZURE_CLIENT_SECRET:
        return ClientSecretCredential(config.AZURE_TENANT_ID, config.AZURE_CLIENT_ID, config.AZURE_CLIENT_SECRET)
    from azure.identity import DefaultAzureCredential
    return DefaultAzureCredential()


def _session() -> requests.Session:
    token = _credential().get_token("https://management.azure.com/.default").token
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"
    return s


def _get_all(s: requests.Session, url: str, params: dict | None = None) -> list[dict]:
    out = []
    while url:
        r = s.get(url, params=params, timeout=60)
        r.raise_for_status()
        j = r.json()
        out += j.get("value", [])
        url, params = j.get("nextLink"), None
    return out


def list_subscriptions(s: requests.Session) -> list[dict]:
    subs = _get_all(s, f"{ARM}/subscriptions", {"api-version": "2022-12-01"})
    if config.SUBSCRIPTION_IDS:
        subs = [x for x in subs if x["subscriptionId"] in config.SUBSCRIPTION_IDS]
    return [x for x in subs if x.get("state") == "Enabled"]


def resource_group_tags(s: requests.Session, sub_id: str) -> dict[str, dict]:
    rgs = _get_all(
        s,
        f"{ARM}/subscriptions/{sub_id}/resourcegroups",
        {"api-version": "2021-04-01"},
    )
    return {r["name"].lower(): (r.get("tags") or {}) for r in rgs}


def resource_tags(s: requests.Session, sub_id: str) -> dict[str, dict]:
    """Current tags of every resource in the subscription, keyed by lower-case resource id."""
    res = _get_all(s, f"{ARM}/subscriptions/{sub_id}/resources", {"api-version": "2021-04-01"})
    return {r["id"].lower(): (r.get("tags") or {}) for r in res}


def _post_query(s: requests.Session, sub_id: str, body: dict) -> tuple[list, list]:
    url = f"{ARM}/subscriptions/{sub_id}/providers/Microsoft.CostManagement/query"
    params, cols, rows = {"api-version": QUERY_API}, [], []
    while url:
        for _ in range(6):
            r = s.post(url, params=params, json=body, timeout=120)
            if r.status_code == 429:
                time.sleep(int(r.headers.get("x-ms-ratelimit-microsoft.costmanagement-entity-retry-after",
                                              r.headers.get("Retry-After", 10))))
                continue
            r.raise_for_status()
            break
        p = r.json()["properties"]
        cols = [c["name"] for c in p["columns"]]
        rows += p["rows"]
        url, params = p.get("nextLink"), None
    return cols, rows


def fetch_subscription(s, sub: dict, start: date, end: date) -> pd.DataFrame:
    sub_id, sub_name = sub["subscriptionId"], sub["displayName"]
    body = {
        "type": "ActualCost",
        "timeframe": "Custom",
        "timePeriod": {"from": f"{start}T00:00:00Z", "to": f"{end}T23:59:59Z"},
        "dataset": {
            "granularity": "Daily",
            "aggregation": {"totalCost": {"name": "PreTaxCost", "function": "Sum"},
                            "totalCostUSD": {"name": "PreTaxCostUSD", "function": "Sum"}},
            "grouping": [
                {"type": "Dimension", "name": "ServiceName"},
                {"type": "Dimension", "name": "ResourceId"},
            ],
        },
    }
    cols, rows = _post_query(s, sub_id, body)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=cols)
    cost_col = "PreTaxCost" if "PreTaxCost" in df else "Cost"
    rg_tags = resource_group_tags(s, sub_id)
    res_tags = resource_tags(s, sub_id)
    rid = df["ResourceId"].fillna("").str.lower()
    rg = rid.str.extract(r"/resourcegroups/([^/]+)", expand=False).fillna("")

    # Resource tags override resource-group tags. Costs with no matching resource (deleted
    # resources, reservations, marketplace) fall back to their resource group's tags.
    merged = [{**rg_tags.get(g, {}), **res_tags.get(i, {})} for i, g in zip(rid, rg, strict=True)]
    lowered = [{k.lower(): v for k, v in t.items()} for t in merged]

    return pd.DataFrame({
        "date": pd.to_datetime(df["UsageDate"].astype(str), format="%Y%m%d").dt.strftime("%Y-%m-%d"),
        "subscription_id": sub_id,
        "subscription_name": sub_name,
        "service": df["ServiceName"].fillna("Unknown"),
        "resource_group": rg,
        "meter_category": "",
        "meter_name": "",
        "resource_id": rid,
        "vertical": [t.get(config.TAG_VERTICAL.lower()) or config.UNASSIGNED for t in lowered],
        "tenant": [t.get(config.TAG_TENANT.lower()) or config.UNASSIGNED for t in lowered],
        "cost": df[cost_col].astype(float),
        "cost_usd": df["PreTaxCostUSD"].astype(float) if "PreTaxCostUSD" in df else float("nan"),
        "currency": df["Currency"] if "Currency" in df else "USD",
        "tags": [json.dumps(t, sort_keys=True) for t in merged],
    })


BACKFILL_DAYS = 35  # first load for a subscription
LOOKBACK_DAYS = 3   # already-loaded days re-pulled each run, because Azure revises recent costs


def last_complete_day() -> date:
    """D-1 in UTC (Azure usage dates are UTC); today is still accruing."""
    return datetime.now(UTC).date() - timedelta(days=1)


def _start_date(sub_id: str, end: date) -> date:
    with db.connect() as con:
        last = con.execute("SELECT MAX(date) FROM cost_daily WHERE source='query' AND subscription_id=?",
                           (sub_id,)).fetchone()[0]
    if not last:
        return end - timedelta(days=BACKFILL_DAYS - 1)
    return min(date.fromisoformat(last), end) - timedelta(days=LOOKBACK_DAYS - 1)


def run(days: int | None = None) -> int:
    """Load complete days up to D-1.

    Incremental by default: from the last loaded day (minus the lookback) to D-1, so gaps from
    missed runs are filled. Pass `days` to force a backfill of that many days.
    """
    end = last_complete_day()
    with db.connect() as con:  # drop any partial rows for today
        con.execute("DELETE FROM cost_daily WHERE source='query' AND date > ?", (end.isoformat(),))
    s = _session()
    total = 0
    for sub in list_subscriptions(s):
        # Query API allows max 12 months per call; chunk by 31 days to keep payloads small.
        cur = end - timedelta(days=days - 1) if days else _start_date(sub["subscriptionId"], end)
        while cur <= end:
            chunk_end = min(cur + timedelta(days=30), end)
            df = fetch_subscription(s, sub, cur, chunk_end)
            n = db.replace_rows(df, "query")
            total += n
            print(f"[query] {sub['displayName']} {cur}..{chunk_end}: {n} rows")
            cur = chunk_end + timedelta(days=1)
    return total
