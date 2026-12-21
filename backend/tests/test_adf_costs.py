import pandas as pd
import pytest

from finops import adf_costs, db

F = "/subscriptions/s/resourcegroups/rg/providers/microsoft.datafactory/factories/f1"


def _insert(meters, runs):
    with db.connect() as con:
        pd.DataFrame(meters, columns=["date", "factory_id", "meter", "cost", "cost_usd", "currency"]
                     ).to_sql("adf_meter_cost", con, if_exists="append", index=False)
        for r in runs:
            con.execute("INSERT INTO adf_activity_run VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", r)


def run(i, pipeline, activity, dm=0.0, pa=0.0, day="2026-12-13"):
    return (f"r{i}", day, F, "f1", pipeline, activity, "Copy", "Succeeded", f"{day}T10:00:00Z", 1000, dm, pa, 0, 0)


def test_meter_cost_is_split_by_usage_and_totals_match_the_bill(tmp_db):
    _insert(
        [("2026-12-13", F, "Cloud Data Movement", 90.0, 1.0, "INR"),
         ("2026-12-13", F, "Cloud Orchestration Activity Run", 10.0, 0.1, "INR"),
         ("2026-12-13", F, "Cloud Read Write Operations", 5.0, 0.05, "INR")],
        [run(1, "pA", "copy1", dm=0.2), run(2, "pA", "copy1", dm=0.2), run(3, "pB", "copy2", dm=0.2)])
    by_pipe = {r["pipeline"]: r["cost"] for r in adf_costs.breakdown("pipeline")}
    # data movement 90: pA has 2/3, pB 1/3 ; orchestration 10 by run count: 2/3 and 1/3
    assert by_pipe["pA"] == pytest.approx(60 + 6.67, abs=0.01)
    assert by_pipe["pB"] == pytest.approx(30 + 3.33, abs=0.01)
    assert by_pipe["(unallocated)"] == 5.0            # read/write ops are factory-level
    assert sum(by_pipe.values()) == pytest.approx(105.0, abs=0.01)


def test_usage_meter_without_logged_hours_falls_back_to_run_count(tmp_db):
    _insert([("2026-12-13", F, "Cloud Pipeline Activity", 8.0, 0.08, "INR")],
            [run(1, "pA", "a", dm=0.1), run(2, "pB", "b", dm=0.1)])  # no pa_hours logged anywhere
    by_pipe = {r["pipeline"]: r["cost"] for r in adf_costs.breakdown("pipeline")}
    assert by_pipe == {"pA": 4.0, "pB": 4.0}


def test_days_without_any_runs_stay_unallocated_and_usd_works(tmp_db):
    _insert([("2026-12-10", F, "Cloud Data Movement", 50.0, 0.5, "INR")], [])
    assert adf_costs.breakdown("pipeline")[0]["pipeline"] == "(unallocated)"
    assert adf_costs.breakdown("pipeline", currency="usd")[0]["cost"] == 0.5


def test_unknown_group_by_is_rejected(tmp_db):
    with pytest.raises(ValueError):
        adf_costs.breakdown("nope")
