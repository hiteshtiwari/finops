"""Synthetic data for offline development/testing of the dashboard and hike logic.
Stored with source='mock'; clear with `python -m finops.cli clear-mock`."""
import random
from datetime import date, timedelta

import pandas as pd

from . import db

SUBS = [("00000000-0000-0000-0000-000000000001", "prod-retail"),
        ("00000000-0000-0000-0000-000000000002", "prod-banking"),
        ("00000000-0000-0000-0000-000000000003", "shared-platform")]
SERVICES = {"Virtual Machines": 300, "Azure SQL Database": 180, "Storage": 90,
            "Azure Kubernetes Service": 220, "Azure Cosmos DB": 140, "Bandwidth": 40}
VERTICALS = {"prod-retail": "Retail", "prod-banking": "Banking", "shared-platform": "Platform"}
TENANTS = {"Retail": ["acme", "globex"], "Banking": ["initech"], "Platform": ["internal"]}


def seed(days: int = 60) -> int:
    rnd = random.Random(7)
    today = date.today()
    rows = []
    for i in range(days, 0, -1):
        d = today - timedelta(days=i)
        for sid, sname in SUBS:
            v = VERTICALS[sname]
            for tn in TENANTS[v]:
                for svc, base in SERVICES.items():
                    cost = base / len(TENANTS[v]) * rnd.uniform(0.9, 1.1)
                    if d.weekday() >= 5:
                        cost *= 0.8
                    if i <= 3 and v == "Retail" and svc == "Azure Kubernetes Service":
                        cost *= 2.4  # injected hike
                    rows.append((d.isoformat(), sid, sname, svc, f"rg-{tn}-{svc[:3].lower()}",
                                 svc, "", "", v, tn, round(cost, 2), "USD"))
    df = pd.DataFrame(rows, columns=["date", "subscription_id", "subscription_name", "service",
                                     "resource_group", "meter_category", "meter_name", "resource_id",
                                     "vertical", "tenant", "cost", "currency"])
    return db.replace_rows(df, "mock")
