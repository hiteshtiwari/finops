import json

import pandas as pd
import pytest

from finops import config, db


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    """An empty, isolated database; never touches the real data file."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    return config.DB_PATH


def make_rows(days, services, start="2026-11-16", tags=None, usd_rate=0.01):
    """services: {name: lambda date -> cost}. Dates are consecutive from `start`."""
    rows = []
    for d in pd.date_range(start, periods=days):
        for svc, fn in services.items():
            cost = float(fn(d))
            rows.append(dict(date=d.strftime("%Y-%m-%d"), subscription_id="sub1", subscription_name="prod",
                             service=svc, resource_group="rg", meter_category="", meter_name="", resource_id="",
                             vertical="Retail", tenant="acme", cost=cost, cost_usd=cost * usd_rate,
                             currency="INR", tags=json.dumps(tags or {})))
    return pd.DataFrame(rows)


@pytest.fixture()
def seeded(tmp_db):
    """21 days from Mon 2026-11-16 to Sun 2026-12-06; AKS jumps 5x on the last day."""
    df = make_rows(21, {
        "AKS": lambda d: 1000 if d < pd.Timestamp("2026-12-06") else 5000,
        "Storage": lambda d: 100,
    }, tags={"Team": "payments", "CostCenter": "CC1"})
    db.replace_rows(df, "query")
    return df
