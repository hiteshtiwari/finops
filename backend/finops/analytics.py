"""Cost aggregation, comparison and hike detection.

Any dimension may be a built-in column or a tag written as "tag:<key>" (case-insensitive key),
e.g. "tag:costcenter". Rows without that tag are grouped as "Unassigned".
"""
import json

import pandas as pd

from . import config, db

DIMENSIONS = ["subscription_name", "service", "resource_group", "meter_category",
              "vertical", "tenant"]
FILTERABLE = DIMENSIONS + ["subscription_id"]
TAG = "tag:"


def _valid(name: str, allowed: list[str]) -> bool:
    return name in allowed or (name.startswith(TAG) and len(name) > len(TAG))


def _check_dims(dims):
    bad = [d for d in dims if not _valid(d, DIMENSIONS)]
    if bad:
        raise ValueError(f"Unknown dimension(s) {bad}; choose from {DIMENSIONS} or 'tag:<key>'")


def _expand_tags(df: pd.DataFrame, names) -> pd.DataFrame:
    """Add a column per requested 'tag:<key>' name, parsed from the tags JSON."""
    wanted = [n for n in dict.fromkeys(names) if n.startswith(TAG)]
    if not wanted or df.empty:
        return df
    parsed = {s: {k.lower(): str(v) for k, v in json.loads(s or "{}").items()} for s in df["tags"].unique()}
    df = df.copy()
    for n in wanted:
        key = n[len(TAG):].lower()
        df[n] = df["tags"].map(lambda s, key=key: parsed[s].get(key) or config.UNASSIGNED)
    return df


def _frame(start=None, end=None, dims=(), filters=None, currency="local") -> pd.DataFrame:
    filters = {k: v for k, v in (filters or {}).items() if v not in (None, "", [])}
    for k in filters:
        if not _valid(k, FILTERABLE):
            raise ValueError(f"Cannot filter on '{k}'; choose from {FILTERABLE} or 'tag:<key>'")
    df = _expand_tags(db.load(start, end), list(dims) + list(filters))
    df = _apply_currency(df, currency)
    for k, v in filters.items():
        df = df[df[k].isin(v if isinstance(v, list) else [v])]
    return df


def _apply_currency(df: pd.DataFrame, currency: str) -> pd.DataFrame:
    """'local' keeps the billing currency in `cost`; 'usd' swaps in the USD amount.
    Rows lacking a USD amount fall back to `cost` only when already billed in USD."""
    if currency not in ("local", "usd"):
        raise ValueError("currency must be 'local' or 'usd'")
    if currency == "usd" and not df.empty:
        df = df.copy()
        df["cost"] = df["cost_usd"].fillna(df["cost"].where(df["currency"] == "USD", 0.0))
    return df


def dimension_values() -> dict:
    df = db.load()
    out = {d: sorted(df[d].replace("", pd.NA).dropna().unique().tolist()) for d in DIMENSIONS}
    tags: dict[str, set] = {}
    display: dict[str, str] = {}
    for s in df["tags"].unique() if len(df) else []:
        for k, v in json.loads(s or "{}").items():
            display.setdefault(k.lower(), k)
            tags.setdefault(k.lower(), set()).add(str(v))
    out["tags"] = {display[k]: sorted(v) for k, v in sorted(tags.items())}
    out["currencies"] = sorted(df["currency"].unique().tolist()) if len(df) else []
    out["has_usd"] = bool(len(df) and df["cost_usd"].notna().any())
    out["date_range"] = [df["date"].min(), df["date"].max()] if len(df) else [None, None]
    return out


def timeseries(start=None, end=None, group_by=None, filters=None, top_n=8, currency="local",
               granularity="day") -> list[dict]:
    """Cost over time. `date` in the result is the first day of the bucket (weeks start Monday)."""
    if granularity not in ("day", "week", "month"):
        raise ValueError("granularity must be 'day', 'week' or 'month'")
    if group_by:
        _check_dims([group_by])
    df = _frame(start, end, [group_by] if group_by else [], filters, currency)
    if df.empty:
        return []
    if granularity != "day":
        dates = pd.to_datetime(df["date"])
        offset = dates.dt.day_of_week if granularity == "week" else dates.dt.day - 1
        df = df.assign(date=(dates - pd.to_timedelta(offset, unit="D")).dt.strftime("%Y-%m-%d"))
    if not group_by:
        return df.groupby("date", as_index=False)["cost"].sum().round({"cost": 2}).to_dict("records")
    top = df.groupby(group_by)["cost"].sum().nlargest(top_n).index
    df = df.assign(**{group_by: df[group_by].where(df[group_by].isin(top), "Other")})
    p = df.pivot_table(index="date", columns=group_by, values="cost", aggfunc="sum", fill_value=0).round(2)
    return p.reset_index().to_dict("records")


def breakdown(group_by: str, start=None, end=None, filters=None, limit=25, currency="local") -> list[dict]:
    _check_dims([group_by])
    df = _frame(start, end, [group_by], filters, currency)
    g = df.groupby(group_by, as_index=False)["cost"].sum().sort_values("cost", ascending=False)
    return g.head(limit).round({"cost": 2}).to_dict("records")


def compare_periods(group_by: str, a_start, a_end, b_start, b_end, filters=None, limit=25, currency="local") -> list[dict]:
    """Compare period B (current) against period A (baseline)."""
    _check_dims([group_by])
    df = _frame(min(a_start, b_start), max(a_end, b_end), [group_by], filters, currency)
    a = df[(df.date >= a_start) & (df.date <= a_end)].groupby(group_by)["cost"].sum().rename("baseline")
    b = df[(df.date >= b_start) & (df.date <= b_end)].groupby(group_by)["cost"].sum().rename("current")
    m = pd.concat([a, b], axis=1).fillna(0).reset_index()
    m["delta"] = m["current"] - m["baseline"]
    m["pct"] = (m["delta"] / m["baseline"].where(m["baseline"] > 0)) * 100
    m = m.reindex(m["delta"].abs().sort_values(ascending=False).index).head(limit)
    return m.round(2).astype(object).where(m.notna(), None).to_dict("records")


def detect_hikes(group_by: list[str], filters=None, as_of: str | None = None,
                 min_pct: float | None = None, min_abs: float | None = None,
                 limit: int = 50, currency: str = "local") -> dict:
    """Find groups whose cost jumped.

    Three comparisons per group, relative to `as_of` (default: latest day in data):
      dod : as_of day vs previous day
      wow : as_of day vs same weekday last week
      w7  : last 7 days vs the 7 days before
    A group is a hike when ANY comparison has delta >= min_abs and pct >= min_pct
    (new spend with a zero baseline counts, pct reported as null).
    """
    _check_dims(group_by)
    min_pct = config.HIKE_MIN_PCT if min_pct is None else min_pct
    if min_abs is None:
        min_abs = config.HIKE_MIN_ABS_USD if currency == "usd" else config.HIKE_MIN_ABS
    df = _frame(None, None, group_by, filters, currency)
    if df.empty:
        return {"as_of": None, "hikes": []}
    # Default to the latest *complete* day: today's cost is still accruing.
    complete = df.loc[df["date"] < pd.Timestamp.today().strftime("%Y-%m-%d"), "date"]
    as_of_ts = pd.Timestamp(as_of or (complete.max() if len(complete) else df["date"].max()))
    first_day = db.load()["date"].min()  # a baseline older than this is unknown, not zero
    d = lambda n: (as_of_ts - pd.Timedelta(days=n)).strftime("%Y-%m-%d")  # noqa: E731
    day = df.groupby(["date"] + group_by)["cost"].sum().reset_index()

    def total(lo, hi):
        sel = day[(day.date >= lo) & (day.date <= hi)]
        return sel.groupby(group_by)["cost"].sum()

    t = as_of_ts.strftime("%Y-%m-%d")
    cmp = pd.DataFrame({
        "today": total(t, t), "yesterday": total(d(1), d(1)), "same_day_last_week": total(d(7), d(7)),
        "last_7d": total(d(6), t), "prev_7d": total(d(13), d(7)),
    }).fillna(0)

    pairs = {"dod": ("today", "yesterday"), "wow": ("today", "same_day_last_week"),
             "w7": ("last_7d", "prev_7d")}
    flags = pd.Series(False, index=cmp.index)
    for name, (cur, base) in pairs.items():
        delta = cmp[cur] - cmp[base]
        pct = delta / cmp[base].where(cmp[base] > 0) * 100
        if d({"dod": 1, "wow": 7, "w7": 13}[name]) < first_day:  # not enough history
            delta = pct = pd.Series(float("nan"), index=cmp.index)
        cmp[f"{name}_delta"], cmp[f"{name}_pct"] = delta, pct
        flags |= (delta >= min_abs) & (pct.isna() | (pct >= min_pct))
    hits = cmp[flags].copy()
    hits["worst_delta"] = hits[[f"{n}_delta" for n in pairs]].max(axis=1)
    hits = hits.sort_values("worst_delta", ascending=False).head(limit).reset_index()
    hits = hits.round(2).astype(object).where(hits.notna(), None)
    return {"as_of": t, "thresholds": {"min_pct": min_pct, "min_abs": min_abs},
            "group_by": group_by, "currency": currency, "hikes": hits.to_dict("records")}

