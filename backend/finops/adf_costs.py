"""Attribute billed Data Factory cost to pipelines and activities.

Each billed meter (factory, day) is spread across the activity runs that consumed it, weighted by
the usage ADF logged for that meter:
    data movement meter      -> DIU-hours      (Copy activities)
    pipeline activity meter  -> activity hours
    external activity meter  -> activity hours
    data flow / vCore meter  -> vCore-hours
    orchestration run meter  -> number of activity runs
Any meter we cannot attribute (read/write operations, monitoring, self-hosted, or a day with no
logged usage) is reported as "(unallocated)" so totals still equal the real bill.
"""
import pandas as pd

from . import db

UNALLOCATED = "(unallocated)"
DIMS = ["pipeline", "activity", "activity_type", "meter", "factory_name", "date"]
BASIS_COL = {"dm": "dm_hours", "pa": "pa_hours", "ext": "ext_hours", "df": "df_hours", "runs": "runs"}


def meter_basis(meter: str) -> str | None:
    m = meter.lower()
    if "self hosted" in m or "self-hosted" in m:
        return None
    if "data movement" in m:
        return "dm"
    if "external" in m:
        return "ext"
    if "orchestration" in m:
        return "runs"
    if "pipeline activity" in m:
        return "pa"
    if "data flow" in m or "vcore" in m:
        return "df"
    return None


def _load(start, end):
    with db.connect() as con:
        q = "SELECT * FROM {} WHERE 1=1" + (" AND date >= ?" if start else "") + (" AND date <= ?" if end else "")
        p = [x for x in (start, end) if x]
        return (pd.read_sql_query(q.format("adf_meter_cost"), con, params=p),
                pd.read_sql_query(q.format("adf_activity_run"), con, params=p))


def allocated(start=None, end=None, currency="local") -> pd.DataFrame:
    """One row per date x factory x pipeline x activity x meter with its allocated `cost`."""
    if currency not in ("local", "usd"):
        raise ValueError("currency must be 'local' or 'usd'")
    meters, runs = _load(start, end)
    cols = ["date", "factory_name", "pipeline", "activity", "activity_type", "meter", "cost"]
    if meters.empty:
        return pd.DataFrame(columns=cols)
    if currency == "usd":
        meters["cost"] = meters["cost_usd"].fillna(meters["cost"].where(meters["currency"] == "USD", 0.0))
    meters["basis"] = meters["meter"].map(meter_basis)
    meters["mid"] = range(len(meters))
    names = runs.groupby("factory_id")["factory_name"].first().to_dict()
    fallback_name = meters["factory_id"].str.split("/").str[-1]
    meters["factory_name"] = meters["factory_id"].map(names).where(lambda s: s.notna(), fallback_name)

    runs["runs"] = 1.0
    keys = ["date", "factory_id", "factory_name", "pipeline", "activity", "activity_type"]
    agg = runs.groupby(keys, as_index=False)[list(BASIS_COL.values())].sum()
    long = agg.melt(id_vars=keys, value_vars=list(BASIS_COL.values()), var_name="wcol", value_name="weight")
    long = long[long["weight"] > 0].assign(basis=lambda d: d["wcol"].map({v: k for k, v in BASIS_COL.items()}))

    # A usage meter with no logged usage that day (e.g. the activity-hour meter billed for a Copy
    # whose log only reports DIU-hours) is spread by run count instead of being left unallocated.
    avail = set(zip(long["date"], long["factory_id"], long["basis"], strict=True))
    missing = pd.Series([(d, f, b) not in avail for d, f, b in
                         zip(meters["date"], meters["factory_id"], meters["basis"], strict=True)], index=meters.index)
    fallback = meters["basis"].isin(["pa", "ext", "df"]) & missing
    meters.loc[fallback, "basis"] = "runs"

    m = meters[meters["basis"].notna()].merge(long, on=["date", "factory_id", "basis"], how="left",
                                              suffixes=("", "_run"))
    m["total_w"] = m.groupby("mid")["weight"].transform("sum")
    hit = m[m["weight"].notna() & (m["total_w"] > 0)].copy()
    hit["cost"] = hit["cost"] * hit["weight"] / hit["total_w"]
    out = [hit[["date", "factory_name_run", "pipeline", "activity", "activity_type", "meter", "cost"]]
           .rename(columns={"factory_name_run": "factory_name"})]

    done = set(hit["mid"])
    rest = meters[~meters["mid"].isin(done)].assign(pipeline=UNALLOCATED, activity=UNALLOCATED,
                                                    activity_type="")
    out.append(rest[cols])
    return pd.concat(out, ignore_index=True)[cols]


def breakdown(group_by="pipeline", start=None, end=None, currency="local", limit=50) -> list[dict]:
    if group_by not in DIMS:
        raise ValueError(f"group_by must be one of {DIMS}")
    df = allocated(start, end, currency)
    if df.empty:
        return []
    g = df.groupby(group_by, as_index=False)["cost"].sum()
    _, runs = _load(start, end)
    if group_by in runs.columns:
        g = g.merge(runs.groupby(group_by).size().rename("runs").reset_index(), on=group_by, how="left")
        g["runs"] = g["runs"].fillna(0).astype(int)
        g["cost_per_run"] = (g["cost"] / g["runs"].where(g["runs"] > 0)).round(4)
    total = g["cost"].sum()
    g["share_pct"] = (g["cost"] / total * 100).round(1) if total else 0.0
    g = g.sort_values("cost", ascending=False).head(limit)
    return g.round({"cost": 2}).astype(object).where(g.notna(), None).to_dict("records")


def daily(group_by="pipeline", start=None, end=None, currency="local", top_n=8) -> list[dict]:
    if group_by not in DIMS or group_by == "date":
        raise ValueError(f"group_by must be one of {[d for d in DIMS if d != 'date']}")
    df = allocated(start, end, currency)
    if df.empty:
        return []
    top = df.groupby(group_by)["cost"].sum().nlargest(top_n).index
    df[group_by] = df[group_by].where(df[group_by].isin(top), "Other")
    p = df.pivot_table(index="date", columns=group_by, values="cost", aggfunc="sum", fill_value=0).round(2)
    return p.reset_index().to_dict("records")
