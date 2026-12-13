"""End-to-end checks against the model open in Power BI Desktop.  Run: python tests/test_server.py"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp_server"))
from engine import Engine, PowerBI  # noqa: E402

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
