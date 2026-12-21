"""Resource-level detail from Cost Management Exports (daily CSVs).

Reads CSVs from EXPORT_LOCAL_DIR or an Azure Blob container. Column names differ
between EA / MCA / PAYG exports, so we map several known aliases.
"""
import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from .. import config, db

ALIASES = {
    "date": ["Date", "UsageDateTime", "UsageDate"],
    "subscription_id": ["SubscriptionId", "SubscriptionGuid"],
    "subscription_name": ["SubscriptionName"],
    "resource_group": ["ResourceGroup", "ResourceGroupName"],
    "service": ["ServiceName", "ConsumedService", "MeterCategory"],
    "meter_category": ["MeterCategory"],
    "meter_name": ["MeterName"],
    "resource_id": ["ResourceId", "InstanceName", "InstanceId"],
    "tags": ["Tags", "tags"],
    "cost": ["CostInBillingCurrency", "PreTaxCost", "Cost", "CostInUsd"],
    "cost_usd": ["CostInUsd", "CostInUSD", "PreTaxCostUSD"],
    "currency": ["BillingCurrencyCode", "BillingCurrency", "Currency"],
}


def _pick(df: pd.DataFrame, key: str):
    for c in ALIASES[key]:
        if c in df.columns:
            return df[c]
    return None


def _parse_tags(raw) -> dict:
    if not isinstance(raw, str) or not raw.strip():
        return {}
    raw = raw.strip()
    for candidate in (raw, "{" + raw + "}"):
        try:
            return {k: str(v) for k, v in json.loads(candidate).items()}
        except Exception:
            continue
    return {}


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    col = {k: _pick(df, k) for k in ALIASES}
    for required in ("date", "subscription_id", "cost"):
        if col[required] is None:
            raise ValueError(f"Export is missing a '{required}' column; have {list(df.columns)}")
    n = len(df)
    blank = pd.Series([""] * n, index=df.index)
    tags = (col["tags"] if col["tags"] is not None else blank).map(_parse_tags)
    v_key, t_key = config.TAG_VERTICAL.lower(), config.TAG_TENANT.lower()
    out = pd.DataFrame({
        "date": pd.to_datetime(col["date"]).dt.strftime("%Y-%m-%d"),
        "subscription_id": col["subscription_id"].astype(str),
        "subscription_name": (col["subscription_name"] if col["subscription_name"] is not None
                              else col["subscription_id"]).astype(str),
        "service": (col["service"] if col["service"] is not None else blank).fillna("Unknown"),
        "resource_group": (col["resource_group"] if col["resource_group"] is not None else blank).fillna("").str.lower(),
        "meter_category": (col["meter_category"] if col["meter_category"] is not None else blank).fillna(""),
        "meter_name": (col["meter_name"] if col["meter_name"] is not None else blank).fillna(""),
        "resource_id": (col["resource_id"] if col["resource_id"] is not None else blank).fillna("").str.lower(),
        "vertical": tags.map(lambda t: {k.lower(): v for k, v in t.items()}.get(v_key) or config.UNASSIGNED),
        "tenant": tags.map(lambda t: {k.lower(): v for k, v in t.items()}.get(t_key) or config.UNASSIGNED),
        "tags": tags.map(lambda t: json.dumps(t, sort_keys=True)),
        "cost": pd.to_numeric(col["cost"], errors="coerce").fillna(0.0),
        "cost_usd": (pd.to_numeric(col["cost_usd"], errors="coerce") if col["cost_usd"] is not None
                     else pd.Series(float("nan"), index=df.index)),
        "currency": (col["currency"] if col["currency"] is not None else pd.Series(["USD"] * n, index=df.index)),
    })
    keys = ["date", "subscription_id", "subscription_name", "service", "resource_group",
            "meter_category", "meter_name", "resource_id", "vertical", "tenant", "currency", "tags"]
    return out.groupby(keys, as_index=False)[["cost", "cost_usd"]].sum(min_count=1)


def _iter_csvs():
    if config.EXPORT_LOCAL_DIR:
        for p in sorted(Path(config.EXPORT_LOCAL_DIR).rglob("*.csv")):
            yield p.name, p.read_bytes()
    elif config.EXPORT_BLOB_CONNECTION_STRING and config.EXPORT_BLOB_CONTAINER:
        from azure.storage.blob import ContainerClient
        cc = ContainerClient.from_connection_string(
            config.EXPORT_BLOB_CONNECTION_STRING, config.EXPORT_BLOB_CONTAINER)
        for b in cc.list_blobs():
            if b.name.lower().endswith(".csv"):
                yield b.name, cc.download_blob(b.name).readall()
    else:
        raise RuntimeError("Set EXPORT_LOCAL_DIR or EXPORT_BLOB_CONNECTION_STRING+EXPORT_BLOB_CONTAINER")


def run() -> int:
    frames = []
    for i, (name, data) in enumerate(_iter_csvs()):
        f = normalize(pd.read_csv(io.BytesIO(data), low_memory=False))
        f["_file"] = i
        frames.append(f)
        print(f"[export] parsed {name}")
    if not frames:
        return 0
    all_df = pd.concat(frames, ignore_index=True)
    # Month-to-date snapshots overlap and repeat days; keep only the newest file
    # (files iterate in name order, so later = newer) per subscription+day.
    latest = all_df.groupby(["subscription_id", "date"])["_file"].transform("max")
    all_df = all_df[all_df["_file"] == latest].drop(columns="_file")
    today = datetime.now(UTC).date().isoformat()
    all_df = all_df[all_df["date"] < today]  # complete days only (D-1 and older)
    return db.replace_rows(all_df, "export")
