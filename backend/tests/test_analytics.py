import pytest

from finops import analytics as a
from finops import db

from .conftest import make_rows


def test_breakdown_sums_by_service(seeded):
    rows = {r["service"]: r["cost"] for r in a.breakdown("service")}
    assert rows["Storage"] == 2100          # 21 days x 100
    assert rows["AKS"] == 20 * 1000 + 5000


def test_currency_usd_uses_usd_column(seeded):
    local = {r["service"]: r["cost"] for r in a.breakdown("service")}
    usd = {r["service"]: r["cost"] for r in a.breakdown("service", currency="usd")}
    assert usd["Storage"] == pytest.approx(local["Storage"] * 0.01)


def test_invalid_inputs_raise_value_error(seeded):
    with pytest.raises(ValueError):
        a.breakdown("not_a_dimension")
    with pytest.raises(ValueError):
        a.breakdown("service", currency="eur")
    with pytest.raises(ValueError):
        a.timeseries(granularity="year")


def test_weeks_start_on_monday_and_months_on_the_first(seeded):
    weeks = [r["date"] for r in a.timeseries(granularity="week")]
    assert weeks == ["2026-11-16", "2026-11-23", "2026-11-30"]
    assert [r["date"] for r in a.timeseries(granularity="month")] == ["2026-11-01", "2026-12-01"]
    assert sum(r["cost"] for r in a.timeseries(granularity="week")) == sum(r["cost"] for r in a.timeseries())


def test_tag_dimension_and_filter_are_case_insensitive(seeded):
    assert a.breakdown("tag:team")[0]["tag:team"] == "payments"
    assert a.breakdown("tag:nope")[0]["tag:nope"] == "Unassigned"
    only = a.breakdown("service", filters={"tag:TEAM": "payments"})
    assert {r["service"] for r in only} == {"AKS", "Storage"}
    assert a.breakdown("service", filters={"tag:team": "other"}) == []
    assert "Team" in a.dimension_values()["tags"]


def test_hike_detected_with_enough_history(seeded):
    res = a.detect_hikes(["service"], as_of="2026-12-06", min_abs=100)
    hit = {h["service"]: h for h in res["hikes"]}
    assert set(hit) == {"AKS"}
    assert hit["AKS"]["dod_delta"] == 4000
    assert hit["AKS"]["wow_pct"] == 400


def test_no_hike_when_baseline_predates_the_data(tmp_db):
    # Only 2 days of data: week-over-week has no baseline, so it must not count as "new spend".
    db.replace_rows(make_rows(2, {"AKS": lambda d: 500}, start="2026-12-05"), "query")
    assert a.detect_hikes(["service"], as_of="2026-12-06", min_abs=1)["hikes"] == []


def test_compare_periods(seeded):
    rows = {r["service"]: r for r in a.compare_periods(
        "service", "2026-11-16", "2026-11-22", "2026-11-30", "2026-12-06")}
    assert rows["AKS"]["baseline"] == 7000 and rows["AKS"]["current"] == 11000
    assert rows["Storage"]["delta"] == 0


def test_export_rows_override_query_rows_for_the_same_day(tmp_db):
    q = make_rows(1, {"AKS": lambda d: 100}, start="2026-12-01")
    e = make_rows(1, {"AKS": lambda d: 60, "AKS2": lambda d: 40}, start="2026-12-01")
    db.replace_rows(q, "query")
    db.replace_rows(e, "export")
    assert sum(r["cost"] for r in a.breakdown("service")) == 100   # not 200: no double counting
    assert {r["service"] for r in a.breakdown("service")} == {"AKS", "AKS2"}


def test_ingest_is_idempotent(tmp_db):
    df = make_rows(3, {"AKS": lambda d: 10}, start="2026-12-01")
    db.replace_rows(df, "query")
    db.replace_rows(df, "query")
    assert sum(r["cost"] for r in a.breakdown("service")) == 30
