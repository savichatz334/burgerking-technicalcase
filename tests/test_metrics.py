"""Checks every governed metric against an independent calculation from the CSV files the model loads.

The reference below is plain Python, written from the business rules in docs/model.md, and shares no
code with the DAX measures. Needs the model open in Power BI Desktop, refreshed from the same files.
Run: python tests/test_metrics.py
"""
import calendar
import csv
import datetime as dt
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp_server"))
from engine import Engine, PowerBI  # noqa: E402

D = dt.date.fromisoformat
DAY = dt.timedelta(days=1)
failed = []


def check(name, ok, detail=""):
    print("{}  {}  {}".format("PASS" if ok else "FAIL", name, detail))
    if not ok:
        failed.append(name)


def close(a, b):
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= max(0.005, 1e-9 * abs(b))


# ---------------------------------------------------------------- reference data, straight from the CSV files
folder = re.search(r'expression DataFolder = "([^"]+)"',
                   (ROOT / "Burgerking_casestudy.SemanticModel/definition/expressions.tmdl")
                   .read_text(encoding="utf-8")).group(1)


def read(name):
    with open(Path(folder) / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


STORES = {int(r["store_id"]): dict(r, open_date=D(r["open_date"])) for r in read("dim_store.csv")}
PRODUCTS = {int(r["product_id"]): r for r in read("dim_product.csv")}
CHANNELS = {int(r["channel_id"]): r["name"] for r in read("dim_channel.csv")}
BUDGET = defaultdict(float)                           # (month start, store) -> budget
for r in read("budget_sales.csv"):
    BUDGET[(D(r["month"]), int(r["store_id"]))] += float(r["budget_net_sales"])
LINES = defaultdict(list)                             # "YYYY-MM-DD" -> order lines
with open(Path(folder) / "fact_sales.csv", newline="", encoding="utf-8") as f:
    rows = csv.reader(f)
    next(rows)
    for order, _, day, store, product, channel, qty, gross, disc, _tax, refund in rows:
        LINES[day].append((int(order), int(store), int(product), int(channel), int(qty), float(gross),
                           float(disc), refund == "1"))
FIRST, LAST = D(min(LINES)), D(max(LINES))

BY = {"region": lambda day, line: STORES[line[1]]["region"],
      "country": lambda day, line: STORES[line[1]]["country"],
      "store": lambda day, line: STORES[line[1]]["name"],
      "channel": lambda day, line: CHANNELS[line[3]],
      "category": lambda day, line: PRODUCTS[line[2]]["category"],
      "month": lambda day, line: day[:8] + "01"}
ANY_STORE = lambda store: True  # noqa: E731


def totals(start, end, keep=ANY_STORE, by=None):
    """Sales per group: refunded lines count only as refunds; an order counts if it has a non-refunded line."""
    out = defaultdict(lambda: {"gross": 0.0, "disc": 0.0, "refunds": 0.0, "units": 0, "orders": set()})
    day = start
    while day <= end:
        key = day.isoformat()
        for line in LINES.get(key, ()):
            order, store, _, _, qty, gross, disc, refunded = line
            if not keep(store):
                continue
            t = out[BY[by](key, line) if by else None]
            if refunded:
                t["refunds"] += gross - disc
            else:
                t["gross"] += gross
                t["disc"] += disc
                t["units"] += qty
                t["orders"].add(order)
        day += DAY
    return out


def net(t):
    return t["gross"] - t["disc"] - t["refunds"]


def basic(metric, t):
    orders = len(t["orders"])
    return {"net_sales": net(t), "gross_sales": t["gross"], "discounts": t["disc"], "refunds": t["refunds"],
            "units_sold": t["units"], "orders": orders,
            "average_ticket": net(t) / orders if orders else None}[metric]


def month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def prior_dates(start, end):
    """Same calendar dates a year earlier; a period ending on a month's last day compares with the whole month."""
    def back(d):
        return d.replace(year=d.year - 1, day=min(d.day, calendar.monthrange(d.year - 1, d.month)[1]))
    return back(start), (month_end(back(end.replace(day=1))) if end == month_end(end) else back(end))


def months_back(d, n):
    """EDATE: the same day n months earlier, or that month's last day."""
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return dt.date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def same_store(start, end, keep=ANY_STORE):
    """Same-store rule: only stores opened at least 13 months before the period start, in both years."""
    cutoff = months_back(start, 13)
    mature = lambda s: keep(s) and STORES[s]["open_date"] <= cutoff  # noqa: E731
    now = net(totals(start, end, mature)[None])
    before = net(totals(*prior_dates(start, end), mature)[None])
    return {"value": (now - before) / before, "Net Sales Same-Store": now, "Net Sales Same-Store PY": before,
            "Same-Store Count": sum(1 for s in STORES if mature(s))}


def budget(start, end, keep=ANY_STORE):
    """Budget is per store and month: compare it with the sales of stores that have a budget in those months."""
    months = {m for m, s in BUDGET if start <= m <= end}
    planned = sum(v for (m, s), v in BUDGET.items() if m in months and keep(s))
    budgeted = {s for m, s in BUDGET if m in months and keep(s)}
    sales = net(totals(start, end, lambda s: s in budgeted)[None])
    return {"budget_net_sales": planned, "budget_attainment": sales / planned, "budget_variance": sales - planned,
            "Net Sales Budgeted Stores": sales, "Budget Net Sales": planned}


BASIC = ["net_sales", "gross_sales", "discounts", "refunds", "units_sold", "orders", "average_ticket"]
BUDGET_METRICS = ["budget_net_sales", "budget_attainment", "budget_variance"]


def expected(metric, start, end, keep=ANY_STORE):
    if metric in BASIC:
        return {"value": basic(metric, totals(start, end, keep)[None])}
    if metric == "same_store_sales_growth":
        return same_store(start, end, keep)
    b = budget(start, end, keep)
    return {"value": b[metric], **({"Net Sales Budgeted Stores": b["Net Sales Budgeted Stores"],
                                    "Budget Net Sales": b["Budget Net Sales"]} if metric == "budget_attainment" else {})}


# ---------------------------------------------------------------- the server under test
backend = PowerBI()
users = {u: Engine(u, backend) for u in ("admin", "oslo_manager", "sweden_country_manager")}
KEEP = {"admin": ANY_STORE,
        "oslo_manager": lambda s: STORES[s]["region"] == "Oslo",
        "sweden_country_manager": lambda s: STORES[s]["country"] == "Sweden"}


def q(user, **args):
    users[user].calls = []  # these checks are not about the per-minute limit
    return users[user].call("query_metric", args)


def matches(row, want):
    return all(close(row.get(k), v) for k, v in want.items())


def show(row, want):
    return "got {} want {}".format({k: row.get(k) for k in want}, want)


# 1. Periods: the dates behind last_week / last_month / MTD / QTD / YTD, for awkward "as of" dates
class Stub:
    def __init__(self, last):
        self.last = last

    def run(self, dax, role):
        return [{"first": "2024-01-01", "last": self.last}]


PERIODS = {  # as of: (last_week, last_month, mtd, qtd, ytd)
    "2026-11-30": (("2026-11-23", "2026-11-29"), ("2026-11-01", "2026-11-30"), ("2026-11-01", "2026-11-30"),
                   ("2026-10-01", "2026-11-30"), ("2026-09-01", "2026-11-30")),
    "2026-11-18": (("2026-11-09", "2026-11-15"), ("2026-10-01", "2026-10-31"), ("2026-11-01", "2026-11-18"),
                   ("2026-10-01", "2026-11-18"), ("2026-09-01", "2026-11-18")),
    "2026-08-31": (("2026-08-24", "2026-08-30"), ("2026-08-01", "2026-08-31"), ("2026-08-01", "2026-08-31"),
                   ("2026-07-01", "2026-08-31"), ("2025-09-01", "2026-08-31")),
    "2026-09-01": (("2026-08-24", "2026-08-30"), ("2026-08-01", "2026-08-31"), ("2026-09-01", "2026-09-01"),
                   ("2026-07-01", "2026-09-01"), ("2026-09-01", "2026-09-01")),
    "2026-01-04": (("2025-12-29", "2026-01-04"), ("2025-12-01", "2025-12-31"), ("2026-01-01", "2026-01-04"),
                   ("2026-01-01", "2026-01-04"), ("2025-09-01", "2026-01-04")),
    "2025-03-01": (("2025-02-17", "2025-02-23"), ("2025-02-01", "2025-02-28"), ("2025-03-01", "2025-03-01"),
                   ("2025-01-01", "2025-03-01"), ("2024-09-01", "2025-03-01")),
}
for as_of, wanted in PERIODS.items():
    stub = Engine("admin", Stub(as_of))
    got = tuple(tuple(str(d) for d in stub._period(p, None, None)[:2])
                for p in ("last_week", "last_month", "mtd", "qtd", "ytd"))
    check("period dates as of " + as_of, got == wanted, "" if got == wanted else str(got))
r = Engine("admin", Stub("2024-02-29")).call("query_metric", {"metric": "net_sales", "period": "ytd"})
check("YTD before the data starts is refused", r["status"] == "no_data", r.get("message", ""))

# 2. Every metric, every period, against the reference
as_of = LAST
RANGES = {p: (D(x[0]), D(x[1])) for p, x in zip(("last_week", "last_month", "mtd", "qtd", "ytd"),
                                                  PERIODS[str(as_of)])}
CUSTOM = {"mid-month range": (D("2026-10-10"), D("2026-11-17")), "FY2026": (D("2025-09-01"), D("2026-08-31")),
          "leap February": (D("2024-02-01"), D("2024-02-29"))}
for metric in BASIC + ["same_store_sales_growth"] + BUDGET_METRICS:
    for label, (start, end) in list(RANGES.items()) + list(CUSTOM.items()):
        whole_months = start.day == 1 and end == month_end(end)
        if metric in BUDGET_METRICS and not whole_months:
            continue
        if metric == "same_store_sales_growth" and prior_dates(start, end)[0] < FIRST:
            continue
        args = {"period": label} if label in RANGES else {"period": "custom", "start_date": str(start),
                                                          "end_date": str(end)}
        r = q("admin", metric=metric, **args)
        want = expected(metric, start, end)
        ok = r["status"] == "ok" and r["period"]["start"] == str(start) and r["period"]["end"] == str(end)
        check("{} {}".format(metric, label), ok and matches(r["rows"][0], want),
              "" if ok and matches(r["rows"][0], want) else show(r.get("rows", [{}])[0], want))

# 3. Net sales = gross - discounts - refunds, and average ticket = net / orders, in the server's own numbers
for label in RANGES:
    v = {m: q("admin", metric=m, period=label)["rows"][0]["value"] for m in BASIC}
    check("server identities hold for " + label,
          close(v["net_sales"], v["gross_sales"] - v["discounts"] - v["refunds"])
          and close(v["average_ticket"], v["net_sales"] / v["orders"]))

# 4. Prior-year comparison: values and the dates it states
for label, (start, end) in list(RANGES.items()) + [("February 2025", (D("2025-02-01"), D("2025-02-28"))),
                                                    ("15-28 Feb 2025", (D("2025-02-15"), D("2025-02-28")))]:
    args = {"period": label} if label in RANGES else {"period": "custom", "start_date": str(start),
                                                      "end_date": str(end)}
    r = q("admin", metric="net_sales", compare_to="prior_year", **args)
    ps, pe = prior_dates(start, end)
    now, before = net(totals(start, end)[None]), net(totals(ps, pe)[None])
    row = r["rows"][0]
    ok = close(row["prior_year"], before) and close(row["change_vs_prior_year"], (now - before) / before)
    check("prior year " + label, ok, "" if ok else show(row, {"prior_year": before}))
    ok = r["comparison_period"]["start"] == str(ps) and r["comparison_period"]["end"] == str(pe)
    check("prior-year dates stated for " + label, ok,
          "" if ok else "{} want {} to {}".format(r["comparison_period"], ps, pe))
r = q("admin", metric="net_sales", period="custom", start_date="2024-12-15", end_date="2025-01-15",
      compare_to="prior_year")
check("comparison with a partly missing prior year is refused", r["status"] == "no_data", r.get("message", ""))
r = q("admin", metric="same_store_sales_growth", period="custom", start_date="2024-03-01", end_date="2024-03-31")
check("same-store growth without a prior year is refused", r["status"] == "no_data", r.get("message", ""))

# 5. Splits: every row against the reference
start, end = RANGES["ytd"]
for dim in ("region", "country", "channel", "category", "month"):
    groups = totals(start, end, by=dim)
    for metric in BASIC:
        r = q("admin", metric=metric, period="ytd", group_by=[dim])
        col = {"store": "name", "channel": "name", "month": "month_start"}.get(dim, dim)
        got = {row[col]: row["value"] for row in r["rows"]}
        bad = [k for k in groups if not close(got.get(k), basic(metric, groups[k]))]
        check("{} by {}".format(metric, dim), not bad and len(got) == len(groups), ", ".join(map(str, bad[:5])))
for dim in ("region", "month"):
    r = q("admin", metric="same_store_sales_growth", period="ytd", group_by=[dim])
    bad = []
    for row in r["rows"]:
        if dim == "month":
            m = D(row["month_start"])
            want = same_store(m, min(month_end(m), end))
        else:
            want = same_store(start, end, lambda s, g=row["region"]: STORES[s]["region"] == g)
        if not matches(row, want):
            bad.append("{} {}".format(row.get(dim, row.get("month_start")), show(row, want)))
    check("same-store growth by " + dim, not bad and r["rows"], "; ".join(bad[:2]))
for dim in ("region", "store", "month"):
    r = q("admin", metric="budget_attainment", period="ytd", group_by=[dim])
    bad = []
    for row in r["rows"]:
        if dim == "month":
            m = D(row["month_start"])
            want = budget(m, month_end(m))
        else:
            col = "name" if dim == "store" else dim
            want = budget(start, end, lambda s, g=row[col], c=col: STORES[s][c] == g)
        want = {k: want[k] for k in ("Net Sales Budgeted Stores", "Budget Net Sales", "budget_attainment")}
        want["value"] = want.pop("budget_attainment")
        if not matches(row, want):
            bad.append("{} {}".format(row.get(col if dim != "month" else "month_start"), show(row, want)))
    check("budget attainment by " + dim, not bad and r["rows"], "; ".join(bad[:2]))

# 6. Restricted users: the same metrics, limited to what they can see
for user in ("oslo_manager", "sweden_country_manager"):
    for metric in BASIC + ["same_store_sales_growth"] + BUDGET_METRICS:
        for label in ("ytd", "last_month"):
            start, end = RANGES[label]
            r = q(user, metric=metric, period=label)
            want = expected(metric, start, end, KEEP[user])
            check("{} {} {}".format(user, metric, label), r["status"] == "ok" and matches(r["rows"][0], want),
                  "" if r["status"] == "ok" and matches(r["rows"][0], want) else show(r.get("rows", [{}])[0], want))

# 7. The model's own MTD / QTD / YTD measures agree with the reference on any day
for day in ("2026-11-30", "2026-10-15", "2026-08-31", "2026-09-01", "2026-01-04"):
    d = D(day)
    got = backend.run("EVALUATE CALCULATETABLE(ROW(\"mtd\", [Net Sales MTD], \"qtd\", [Net Sales QTD], "
                      "\"ytd\", [Net Sales YTD]), dim_date[date] = DATE({},{},{}))".format(d.year, d.month, d.day),
                      None)[0]
    fy = dt.date(d.year if d.month >= 9 else d.year - 1, 9, 1)
    want = {"mtd": net(totals(d.replace(day=1), d)[None]),
            "qtd": net(totals(dt.date(d.year, 3 * ((d.month - 1) // 3) + 1, 1), d)[None]),
            "ytd": net(totals(fy, d)[None])}
    check("model MTD / QTD / YTD measures on " + day, matches(got, want), "" if matches(got, want) else show(got, want))

print("\n{} failed".format(len(failed)))
sys.exit(1 if failed else 0)
