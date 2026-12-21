from datetime import UTC, datetime

from finops import db, scheduler

from .conftest import make_rows


def test_next_run_is_today_if_still_ahead_otherwise_tomorrow():
    now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
    assert scheduler._next_run(now, "08:30") == datetime(2026, 12, 14, 8, 30, tzinfo=UTC)
    later = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    assert scheduler._next_run(later, "08:30") == datetime(2026, 12, 15, 8, 30, tzinfo=UTC)


def test_empty_database_counts_as_behind(tmp_db):
    assert scheduler._is_behind() is True


def test_backup_is_a_readable_copy_and_old_ones_are_pruned(tmp_db, tmp_path):
    db.replace_rows(make_rows(2, {"AKS": lambda d: 10}, start="2026-12-01"), "query")
    dest = tmp_path / "bk"
    for i in range(4):
        (dest).mkdir(exist_ok=True)
        (dest / f"finops-2000010{i}-000000.db").write_bytes(b"old")
    path = db.backup(str(dest), keep=3)
    import sqlite3
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM cost_daily").fetchone()[0] == 2
    assert len(list(dest.glob("finops-*.db"))) == 3
