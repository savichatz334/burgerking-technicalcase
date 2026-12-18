"""Synthetic data generator for the sales semantic-model case.

Usage:  python generate_data.py [--out data] [--stores 200] [--seed 42] [--dirty]

Writes CSVs matching the case schema:
  fact_sales, dim_store, dim_product, dim_channel, dim_date, budget_sales
--dirty injects a few orphan keys and duplicate lines so your tests have something to catch.
All amounts are in EUR, for every country.
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

START, END = "2024-01-01", "2026-11-30"


def build_dims(rng, n_stores):
    # --- dim_store: Nordic regions, mixed open dates, ~30% franchise ---
    regions = {
        "Norway": ["Oslo", "Bergen", "Trondheim", "Stavanger"],
        "Sweden": ["Stockholm", "Gothenburg", "Malmo", "Uppsala"],
        "Denmark": ["Copenhagen", "Aarhus"],
        "Finland": ["Helsinki", "Tampere"],
    }
    rows, sid = [], 1
    cities = [(c, city) for c, cs in regions.items() for city in cs]
    suffixes = ["C", "North", "South", "East", "West", "Mall", "Airport", "Station"]
    names = set()
    while len(rows) < n_stores:
        country, city = cities[rng.integers(len(cities))]
        name = f"{city} {suffixes[rng.integers(len(suffixes))]}"
        if name in names:
            name = f"{name} {len(rows)}"
        names.add(name)
        # ~75% mature stores, ~25% opened during the data window (needed for same-store tests)
        if rng.random() < 0.75:
            open_date = pd.Timestamp("2018-01-01") + pd.Timedelta(days=int(rng.integers(0, 2200)))
        else:
            open_date = pd.Timestamp("2024-03-01") + pd.Timedelta(days=int(rng.integers(0, 600)))
        rows.append((sid, name, city, country, open_date.date(), int(rng.random() < 0.3)))
        sid += 1
    dim_store = pd.DataFrame(rows, columns=["store_id", "name", "region", "country", "open_date", "franchise_flag"])
    dim_store.loc[0, ["name", "region", "country", "open_date"]] = ["Oslo C", "Oslo", "Norway", pd.Timestamp("2019-05-01").date()]

    # --- dim_product ---
    cats = {
        "Burgers": ["Beef", "Chicken", "Plant-based"],
        "Sides": ["Fries", "Onion rings", "Salads"],
        "Drinks": ["Soft drinks", "Shakes", "Coffee"],
        "Desserts": ["Ice cream", "Pies"],
    }
    prods, pid = [], 1
    for cat, subs in cats.items():
        for sub in subs:
            for k in range(1, 6):
                price = {"Burgers": 79, "Sides": 35, "Drinks": 29, "Desserts": 32}[cat] * rng.uniform(0.7, 1.4)
                prods.append((pid, f"{sub} {k}", cat, sub, int(rng.random() > 0.08), round(price, 2)))
                pid += 1
    dim_product = pd.DataFrame(prods, columns=["product_id", "name", "category", "subcategory", "is_active", "unit_price"])

    dim_channel = pd.DataFrame({"channel_id": [1, 2, 3, 4], "name": ["dine-in", "delivery", "app", "kiosk"]})

    # --- dim_date: fiscal year starts 1 Sept ---
    d = pd.date_range(START, END, freq="D")
    holidays = {(1, 1), (5, 1), (5, 17), (12, 24), (12, 25), (12, 26), (12, 31)}
    dim_date = pd.DataFrame({
        "date": d.date,
        "week": d.isocalendar().week.values,
        "month": d.month,
        "quarter": d.quarter,
        "fiscal_year": np.where(d.month >= 9, d.year + 1, d.year),
        "is_holiday": [int((x.month, x.day) in holidays) for x in d],
    })
    return dim_store, dim_product, dim_channel, dim_date


def build_fact(rng, dim_store, dim_product, dim_date, orders_per_day):
    dates = pd.to_datetime(dim_date["date"])
    sd = dim_store.assign(open_date=pd.to_datetime(dim_store["open_date"]))
    sd["size"] = rng.lognormal(0, 0.35, len(sd))
    grid = sd[["store_id", "open_date", "size"]].merge(pd.DataFrame({"date": dates}), how="cross")
    grid = grid[grid["date"] >= grid["open_date"]].copy()

    # seasonality: weekend bump, December bump, mild growth over time
    dow = grid["date"].dt.dayofweek.values
    season = 1 + 0.2 * (dow >= 4) + 0.15 * (grid["date"].dt.month.values == 12)
    growth = 1 + 0.05 * ((grid["date"] - pd.Timestamp(START)).dt.days.values / 365)
    lam = orders_per_day * grid["size"].values * season * growth
    grid["n_orders"] = rng.poisson(lam)
    orders = grid.loc[grid.index.repeat(grid["n_orders"]), ["store_id", "date"]].reset_index(drop=True)
    orders["order_id"] = np.arange(1, len(orders) + 1)
    orders["channel_id"] = rng.choice([1, 2, 3, 4], len(orders), p=[0.35, 0.25, 0.25, 0.15])
    orders["n_lines"] = 1 + rng.poisson(1.3, len(orders))

    lines = orders.loc[orders.index.repeat(orders["n_lines"])].drop(columns="n_lines").reset_index(drop=True)
    n = len(lines)
    lines["order_line_id"] = np.arange(1, n + 1)
    active = dim_product[dim_product["is_active"] == 1]
    pick = active.iloc[rng.integers(0, len(active), n)]
    lines["product_id"] = pick["product_id"].values
    lines["quantity"] = rng.choice([1, 2, 3], n, p=[0.75, 0.2, 0.05])
    lines["gross_amount"] = (pick["unit_price"].values * lines["quantity"]).round(2)
    disc_rate = np.where(rng.random(n) < 0.2, rng.choice([0.1, 0.15, 0.25, 0.5], n), 0.0)
    lines["discount_amount"] = (lines["gross_amount"] * disc_rate).round(2)
    lines["tax_amount"] = ((lines["gross_amount"] - lines["discount_amount"]) * 0.12).round(2)
    lines["refund_flag"] = (rng.random(n) < 0.02).astype(int)
    lines["date"] = lines["date"].dt.date
    return lines[["order_id", "order_line_id", "date", "store_id", "product_id", "channel_id",
                  "quantity", "gross_amount", "discount_amount", "tax_amount", "refund_flag"]]


def build_budget(rng, fact, dim_store):
    f = fact.copy()
    f["month"] = pd.to_datetime(f["date"]).dt.to_period("M").dt.to_timestamp().dt.date
    sign = np.where(f["refund_flag"] == 1, -1, 1)
    f["net"] = (f["gross_amount"] - f["discount_amount"]) * sign
    m = f.groupby(["month", "store_id"], as_index=False)["net"].sum()
    m["budget_net_sales"] = (m["net"] * rng.uniform(0.9, 1.12, len(m))).round(0)
    # ~5% of stores have no budget (tests the "missing budget" path)
    no_budget = rng.choice(dim_store["store_id"].values, int(len(dim_store) * 0.05), replace=False)
    return m.loc[~m["store_id"].isin(no_budget), ["month", "store_id", "budget_net_sales"]]


def inject_dirt(rng, fact):
    fact = fact.copy()
    idx = rng.choice(fact.index, 5, replace=False)
    fact.loc[idx, "store_id"] = 99999            # orphan store keys
    dupes = fact.sample(5, random_state=1)       # duplicate order_line_id
    return pd.concat([fact, dupes], ignore_index=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    ap.add_argument("--stores", type=int, default=200)
    ap.add_argument("--orders-per-day", type=float, default=3.0, help="avg orders per store per day")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--dirty", action="store_true")
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    dim_store, dim_product, dim_channel, dim_date = build_dims(rng, a.stores)
    fact = build_fact(rng, dim_store, dim_product, dim_date, a.orders_per_day)
    budget = build_budget(rng, fact, dim_store)
    if a.dirty:
        fact = inject_dirt(rng, fact)

    tables = {"fact_sales": fact, "dim_store": dim_store,
              "dim_product": dim_product.drop(columns="unit_price"),
              "dim_channel": dim_channel, "dim_date": dim_date, "budget_sales": budget}
    for name, df in tables.items():
        df.to_csv(out / f"{name}.csv", index=False)
        print(f"{name:14s} {len(df):>10,} rows")


if __name__ == "__main__":
    main()
