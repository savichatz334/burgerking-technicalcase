"""End-to-end checks against the model open in Power BI Desktop.  Run: python tests/test_server.py"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp_server"))
from engine import USERS, Engine, PowerBI  # noqa: E402

backend = PowerBI()
admin, oslo = Engine("admin", backend), Engine("oslo_manager", backend)
failed = []


def check(name, ok, detail=""):
    print("{}  {}  {}".format("PASS" if ok else "FAIL", name, detail))
    if not ok:
        failed.append(name)


def q(engine, **args):
    return engine.call("query_metric", args)


def value(result):
    return result["rows"][0]["value"]


r = q(admin, metric="net_sales", period="last_week", filters={"store": ["Oslo C"]}, compare_to="prior_year")
check("Oslo C last week vs last year", r["status"] == "ok" and r["rows"][0]["prior_year"],
      "{} {}".format(r.get("period"), r.get("rows")))

total = value(q(admin, metric="net_sales", period="ytd"))
by_region = q(admin, metric="net_sales", period="ytd", group_by=["region"])
check("sum by region equals total", abs(sum(x["value"] for x in by_region["rows"]) - total) < 0.01)
last = by_region["period"]["end"]
official = backend.run('EVALUATE ROW("v", CALCULATE([Net Sales YTD], dim_date[date] = DATE({},{},{})))'.format(
    *map(int, last.split("-"))), None)[0]["v"]
check("ytd equals the model's Net Sales YTD", abs(official - total) < 0.01, "{:,.2f}".format(total))

mine = q(oslo, metric="net_sales", period="ytd", group_by=["region"])
check("regional manager sees own region only", [x["region"] for x in mine["rows"]] == ["Oslo"])
official_oslo = [x["value"] for x in by_region["rows"] if x["region"] == "Oslo"][0]
check("regional total matches admin's Oslo figure", abs(value(q(oslo, metric="net_sales", period="ytd"))
                                                        - official_oslo) < 0.01)
r = q(oslo, metric="net_sales", period="ytd", filters={"region": ["Bergen"]})
check("regional manager cannot ask for another region", r["status"] == "not_accessible", r.get("message", ""))

# currency: amounts are EUR, counts and ratios are not, and the catalog's definitions are the model's own text
from engine import CATALOG  # noqa: E402
r = q(admin, metric="net_sales", period="last_month")
check("amounts are labelled EUR", r.get("unit") == "EUR" and admin.call("list_metrics", {})["currency"] == "EUR")
check("counts are not labelled EUR", q(admin, metric="units_sold", period="last_month").get("unit") == "count")
model_text = {row["n"]: row["d"] for row in backend.run(
    'EVALUATE SELECTCOLUMNS(INFO.MEASURES(), "n", [Name], "d", [Description])', None)}
mismatch = [k for k, m in CATALOG["metrics"].items() if model_text.get(m["measure"]) != m["definition"]]
check("catalog definitions equal the model's descriptions", not mismatch, ", ".join(mismatch))

# a region manager grouping by country gets their region's part of it, clearly marked, never the country total
sthlm = Engine("stockholm_manager", backend)
r = q(sthlm, metric="net_sales", period="ytd", group_by=["country"])
sweden_all = q(admin, metric="net_sales", period="ytd", filters={"country": ["Sweden"]})
sthlm_total = value(q(sthlm, metric="net_sales", period="ytd"))
row = r["rows"][0] if r.get("rows") else {}
check("region manager by country: only their region's value",
      len(r["rows"]) == 1 and abs(row["value"] - sthlm_total) < 0.01 and row["value"] < value(sweden_all) - 0.01,
      "{:,.2f} of Sweden's {:,.2f}".format(row.get("value", 0), value(sweden_all)))
check("region manager by country: row marked partial",
      row.get("covers") == "Stockholm region only, not all of Sweden" and "coverage" in r, row.get("covers", ""))
r = q(Engine("norway_country_manager", backend), metric="net_sales", period="ytd", group_by=["country"])
check("country manager by country: full country, not marked partial", "covers" not in r["rows"][0])
# store, channel and month: each row is exactly admin's figure for Stockholm only, never the company-wide one
for dim in ("store", "channel", "month"):
    mine = q(sthlm, metric="net_sales", period="ytd", group_by=[dim])
    scoped = q(admin, metric="net_sales", period="ytd", group_by=[dim], filters={"region": ["Stockholm"]})
    key = CATALOG["dimensions"][dim]["column"]   # rows use the model's column name, e.g. "name", "month_start"
    got = {x[key]: x["value"] for x in mine["rows"]}
    company_filter = {"store": sorted(got)} if dim == "store" else {}   # 199 stores would hit the 100-row cap
    company = {x[key]: x["value"] for x in
               q(admin, metric="net_sales", period="ytd", group_by=[dim], filters=company_filter)["rows"]}
    want = {x[key]: x["value"] for x in scoped["rows"]}
    check("region manager by {}: same rows as admin filtered to Stockholm".format(dim),
          sorted(got) == sorted(want) and all(abs(got[k] - want[k]) < 0.01 for k in want),
          "{} rows".format(len(got)))
    if dim == "store":   # a store sits wholly in one region, so its row is the full store total
        check("region manager by store: only Stockholm stores, each a full store total",
              len(got) == 12 and all(abs(got[k] - company[k]) < 0.01 for k in got)
              and abs(sum(got.values()) - sthlm_total) < 0.01)
    else:                # a channel or month spans all regions, so the row is Stockholm's part of it
        check("region manager by {}: every row below the company-wide figure".format(dim),
              all(got[k] < company[k] - 0.01 for k in got) and abs(sum(got.values()) - sthlm_total) < 0.01)
    check("region manager by {}: coverage note, no country label".format(dim),
          "coverage" in mine and not any("covers" in x for x in mine["rows"]))
check("admin answers carry no coverage note", "coverage" not in q(admin, metric="net_sales", period="ytd"))

# every region has a manager, and each manager sees exactly their own region, with the admin's figure
admin_by_region = {x["region"]: x["value"] for x in by_region["rows"]}
managers = {u["role"][len("Region_"):]: name for name, u in USERS.items() if (u["role"] or "").startswith("Region_")}
check("every region has a manager", sorted(managers) == sorted(admin_by_region),
      "missing: {}".format(sorted(set(admin_by_region) - set(managers))))
for region, user in sorted(managers.items()):
    r = q(Engine(user, backend), metric="net_sales", period="ytd", group_by=["region"])
    rows = r.get("rows", [])
    check("{} sees only {}".format(user, region),
          [x["region"] for x in rows] == [region] and region in admin_by_region
          and abs(rows[0]["value"] - admin_by_region[region]) < 0.01, r.get("message", ""))

# every country has a manager who sees all of that country's regions and nothing else
admin_by_country = {x["country"]: x["value"] for x in
                    q(admin, metric="net_sales", period="ytd", group_by=["country"])["rows"]}
admin_regions_by_country = {}
for x in q(admin, metric="net_sales", period="ytd", group_by=["country", "region"])["rows"]:
    admin_regions_by_country.setdefault(x["country"], {})[x["region"]] = x["value"]
country_managers = {u["role"][len("Country_"):]: name for name, u in USERS.items()
                    if (u["role"] or "").startswith("Country_")}
check("every country has a manager", sorted(country_managers) == sorted(admin_by_country),
      "missing: {}".format(sorted(set(admin_by_country) - set(country_managers))))
for country, user in sorted(country_managers.items()):
    eng = Engine(user, backend)
    rows = q(eng, metric="net_sales", period="ytd", group_by=["region"]).get("rows", [])
    expected = admin_regions_by_country.get(country, {})
    got = {x["region"]: x["value"] for x in rows}
    check("{} sees exactly {}'s regions".format(user, country),
          sorted(got) == sorted(expected) and all(abs(got[k] - expected[k]) < 0.01 for k in expected),
          "{} regions".format(len(got)))
    total = q(eng, metric="net_sales", period="ytd").get("rows", [{}])[0].get("value")
    check("{} total matches admin's {}".format(user, country),
          total is not None and abs(total - admin_by_country[country]) < 0.01)
    other = next(r for c, regs in sorted(admin_regions_by_country.items()) if c != country for r in regs)
    r = q(eng, metric="net_sales", period="ytd", filters={"region": [other]})
    check("{} refused for {}".format(user, other), r["status"] == "not_accessible", r.get("message", ""))

for metric in ("same_store_sales_growth", "budget_attainment", "average_ticket", "units_sold"):
    r = q(admin, metric=metric, period="last_month")
    check("metric " + metric, r["status"] == "ok" and value(r) is not None, str(r.get("rows")))

check("unknown metric refused", q(admin, metric="profit_margin", period="ytd")["status"] == "unsupported")
check("budget by channel refused",
      q(admin, metric="budget_attainment", period="last_month", group_by=["channel"])["status"] == "unsupported")
check("partial-month budget refused",
      q(admin, metric="budget_attainment", period="last_week")["status"] == "unsupported")
check("date range limit", q(admin, metric="net_sales", period="custom", start_date="2024-01-01",
                            end_date="2026-11-30")["status"] == "limit")
check("injection text rejected", q(admin, metric="net_sales", period="ytd",
                                   filters={"store": ['x"}, ALL(dim_store)) --']})["status"] == "not_accessible")
r = q(admin, metric="net_sales", period="ytd", group_by=["store"])
check("row cap", len(r["rows"]) == 100 and "truncated" in r, r.get("truncated", ""))

# the real server over stdio
messages = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "query_metric", "arguments": {"metric": "orders", "period": "mtd"}}}]
proc = subprocess.run([sys.executable, str(ROOT / "mcp_server" / "server.py")], encoding="utf-8",
                      input="".join(json.dumps(m) + "\n" for m in messages), stdout=subprocess.PIPE,
                      env=dict(os.environ, SALES_USER="oslo_manager"), timeout=180)
replies = [json.loads(line) for line in proc.stdout.splitlines()]
check("MCP protocol", len(replies) == 3 and len(replies[1]["result"]["tools"]) == 4
      and json.loads(replies[2]["result"]["content"][0]["text"])["status"] == "ok")

print("\n{} failed".format(len(failed)))
sys.exit(1 if failed else 0)
