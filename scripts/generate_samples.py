"""Generate the bundled sample datasets (deterministic, seeded).

Run:  python scripts/generate_samples.py
Writes to data/samples/. The anomalies injected here are documented in
data/samples/README.md so the app's anomaly detection can be checked against
known ground truth.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parents[1] / "data" / "samples"
RNG = np.random.default_rng(42)

REGIONS = {
    "North": ["United Kingdom", "Ireland"],
    "South": ["Spain", "Italy"],
    "East": ["Poland", "Germany"],
    "West": ["United States", "Canada"],
}
REGION_WEIGHT = {"North": 0.30, "South": 0.20, "East": 0.22, "West": 0.28}

PRODUCTS = [
    # product, category, list price, unit cost, popularity, yearly trend
    ("Ledger Pro", "Software", 499.0, 120.0, 1.0, 0.10),
    ("Ledger Lite", "Software", 149.0, 30.0, 1.6, 0.05),
    ("InvoiceFlow", "Software", 299.0, 70.0, 1.2, 0.25),
    ("PayrollPlus", "Software", 399.0, 110.0, 0.9, 0.00),
    ("AuditKit", "Services", 1200.0, 650.0, 0.35, -0.05),
    ("Onboarding Pack", "Services", 800.0, 420.0, 0.45, 0.02),
    ("Data Migration", "Services", 2200.0, 1300.0, 0.20, 0.08),
    ("Scanner S1", "Hardware", 260.0, 180.0, 0.60, -0.35),  # underperformer
    ("Card Reader X", "Hardware", 89.0, 52.0, 0.80, -0.30),  # underperformer
    ("Receipt Printer", "Hardware", 180.0, 120.0, 0.50, -0.10),
]
CHANNELS = ["Direct", "Partner", "Online"]
SEGMENTS = ["Enterprise", "Mid-Market", "SMB"]

FIRST = ["Acme", "Globex", "Initech", "Umbrella", "Stark", "Wayne", "Hooli", "Vandelay",
         "Wonka", "Soylent", "Tyrell", "Cyberdyne", "Gringotts", "Monarch", "Oscorp",
         "Pied Piper", "Aperture", "Massive", "Black Mesa", "Nakatomi"]
LAST = ["Ltd", "Group", "Holdings", "Partners", "Labs", "Industries", "Co", "Analytics"]


def make_customers(n: int = 120) -> pd.DataFrame:
    names = set()
    while len(names) < n:
        names.add(f"{RNG.choice(FIRST)} {RNG.choice(LAST)}")
    names = sorted(names)
    regions = RNG.choice(list(REGIONS), size=n, p=list(REGION_WEIGHT.values()))
    rows = []
    for i, (name, region) in enumerate(zip(names, regions, strict=True), start=1):
        rows.append({
            "customer_id": f"C{i:04d}",
            "customer_name": name,
            "segment": RNG.choice(SEGMENTS, p=[0.2, 0.35, 0.45]),
            "region": region,
            "country": RNG.choice(REGIONS[region]),
            "signup_date": (pd.Timestamp("2021-01-01")
                            + pd.Timedelta(days=int(RNG.integers(0, 1000)))).date(),
        })
    return pd.DataFrame(rows)


def make_orders(customers: pd.DataFrame) -> pd.DataFrame:
    dates = pd.date_range("2023-01-01", "2024-12-31", freq="D")
    seg_mult = {"Enterprise": 3.0, "Mid-Market": 1.6, "SMB": 1.0}
    # heavy-tailed customer value: a few big accounts
    cust_w = RNG.pareto(1.6, len(customers)) + 0.3
    cust_w = cust_w / cust_w.sum()
    prod_w = np.array([p[4] for p in PRODUCTS])
    prod_w = prod_w / prod_w.sum()

    rows = []
    order_id = 100000
    for day in dates:
        t = (day - dates[0]).days / 365.0
        season = 1 + 0.18 * np.sin(2 * np.pi * (day.day_of_year - 80) / 365) \
            + (0.25 if day.month in (11, 12) else 0)
        n = RNG.poisson(6.5 * season * (1 + 0.12 * t))
        for _ in range(n):
            c = customers.iloc[RNG.choice(len(customers), p=cust_w)]
            p = PRODUCTS[RNG.choice(len(PRODUCTS), p=prod_w)]
            # product-level trend: shrink demand over time for decliners
            if RNG.random() > max(0.05, 1 + p[5] * t):
                continue
            # West region outage in July 2024 -> most West orders lost
            if c.region == "West" and day.year == 2024 and day.month == 7 and RNG.random() < 0.65:
                continue
            qty = int(max(1, RNG.poisson(2 * seg_mult[c.segment])))
            discount = float(RNG.choice([0, 0, 0, 0.05, 0.10, 0.15]))
            price = p[2] * float(RNG.normal(1.0, 0.03))
            order_id += 1
            rows.append({
                "order_id": f"O{order_id}",
                "order_date": day.date(),
                "customer_id": c.customer_id,
                "customer_name": c.customer_name,
                "region": c.region,
                "country": c.country,
                "product": p[0],
                "category": p[1],
                "channel": RNG.choice(CHANNELS, p=[0.45, 0.25, 0.30]),
                "quantity": qty,
                "unit_price": round(price, 2),
                "discount": discount,
            })
    df = pd.DataFrame(rows)
    df["revenue"] = (df.quantity * df.unit_price * (1 - df.discount)).round(2)

    # --- injected anomalies (ground truth, see data/samples/README.md) ---
    # 1. fat-finger bulk orders: quantity x100
    for oid in ["O100777", "O104321", "O104888"]:
        i = df.index[df.order_id == oid]
        if len(i):
            df.loc[i, "quantity"] = df.loc[i, "quantity"] * 100
            df.loc[i, "revenue"] = (df.loc[i, "quantity"] * df.loc[i, "unit_price"]
                                    * (1 - df.loc[i, "discount"])).round(2)
    # 2. price entered in cents instead of pounds
    i = df.index[df.order_id == "O103000"]
    df.loc[i, "unit_price"] = df.loc[i, "unit_price"] * 100
    df.loc[i, "revenue"] = (df.loc[i, "quantity"] * df.loc[i, "unit_price"]
                            * (1 - df.loc[i, "discount"])).round(2)
    # 3. refunds recorded as negative quantities
    for oid in ["O102500", "O101750"]:
        i = df.index[df.order_id == oid]
        df.loc[i, "quantity"] = -df.loc[i, "quantity"]
        df.loc[i, "revenue"] = -df.loc[i, "revenue"]
    # 4. data-quality issues: missing channel, duplicated rows
    miss = RNG.choice(df.index, size=25, replace=False)
    df.loc[miss, "channel"] = None
    dups = df.sample(6, random_state=7)
    df = pd.concat([df, dups]).sort_values(["order_date", "order_id"]).reset_index(drop=True)
    return df


def make_products() -> pd.DataFrame:
    return pd.DataFrame([
        {"product": p[0], "category": p[1], "list_price": p[2], "unit_cost": p[3]}
        for p in PRODUCTS
    ])


def make_transactions(n: int = 4000) -> pd.DataFrame:
    """Card transactions for a back-office / fraud-review scenario."""
    cats = {"Groceries": 45, "Travel": 320, "Restaurants": 38, "Utilities": 110,
            "Electronics": 240, "Fuel": 60, "Subscriptions": 15}
    accounts = [f"A{i:03d}" for i in range(1, 81)]
    start = pd.Timestamp("2024-09-01")
    rows = []
    for i in range(n):
        cat = RNG.choice(list(cats))
        ts = start + pd.Timedelta(minutes=int(RNG.integers(0, 60 * 24 * 90)))
        rows.append({
            "txn_id": f"T{i + 1:05d}",
            "timestamp": ts,
            "account_id": RNG.choice(accounts),
            "merchant_category": cat,
            "amount": round(float(RNG.lognormal(np.log(cats[cat]), 0.45)), 2),
            "country": RNG.choice(["GB", "GB", "GB", "GB", "IE", "FR", "ES"]),
            "channel": RNG.choice(["card_present", "online", "contactless"], p=[0.35, 0.35, 0.3]),
        })
    df = pd.DataFrame(rows)
    # injected: card-testing burst + large foreign electronics purchases at night
    burst_t = pd.Timestamp("2024-10-14 03:12")
    for k in range(8):
        df.loc[len(df)] = [f"T9{k:04d}", burst_t + pd.Timedelta(minutes=k), "A042",
                           "Subscriptions", 1.00, "NG", "online"]
    for k, amt in enumerate([4890.0, 5120.5, 6999.99]):
        df.loc[len(df)] = [f"T8{k:04d}", pd.Timestamp("2024-11-02 02:40") + pd.Timedelta(hours=k),
                           "A017", "Electronics", amt, "RU", "online"]
    return df.sort_values("timestamp").reset_index(drop=True)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    customers = make_customers()
    orders = make_orders(customers)
    orders.to_csv(OUT / "sales_orders.csv", index=False)
    customers.to_csv(OUT / "customers.csv", index=False)
    make_products().to_csv(OUT / "products.csv", index=False)
    make_transactions().to_csv(OUT / "card_transactions.csv", index=False)
    print(f"orders={len(orders)} customers={len(customers)} -> {OUT}")


if __name__ == "__main__":
    main()
