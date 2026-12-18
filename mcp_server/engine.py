"""Governed query layer: validates a request, builds DAX from the catalog only, runs it under the user's role."""
import datetime as dt
import json
import os
import time
from pathlib import Path

HERE = Path(__file__).parent
CATALOG = json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))
USERS = json.loads((HERE / "users.json").read_text(encoding="utf-8"))
LIMITS = CATALOG["limits"]
AUDIT_LOG = HERE / "audit.log"


class Refused(Exception):
    """A request the governed layer will not answer. The message is shown to the user."""

    def __init__(self, message, status="unsupported"):
        super().__init__(message)
        self.status = status


class PowerBI:
    """Runs DAX against the model open in Power BI Desktop, using its ADOMD library through pythonnet."""

    def __init__(self):
        self.port = None
        self.loaded = False

    def _load(self):
        import clr
        from System.Diagnostics import Process
        running = Process.GetProcessesByName("PBIDesktop")
        if not running:
            raise RuntimeError("Power BI Desktop is not running.")
        folder = Path(running[0].MainModule.FileName).parent
        clr.AddReference(str(folder / "Microsoft.PowerBI.AdomdClient.dll"))
        self.loaded = True

    def _query(self, port, dax, role):
        from System import DateTime, DBNull, Decimal
        from Microsoft.AnalysisServices.AdomdClient import AdomdConnection
        connection = AdomdConnection("Data Source=localhost:{}".format(port)
                                     + (";Roles=" + role if role else ""))
        connection.Open()
        try:
            command = connection.CreateCommand()
            command.CommandText = dax
            command.CommandTimeout = 60
            reader = command.ExecuteReader()
            rows = []
            while reader.Read():
                row = {}
                for i in range(reader.FieldCount):
                    value = reader.GetValue(i)
                    if isinstance(value, DBNull):
                        value = None
                    elif isinstance(value, DateTime):
                        value = value.ToString("yyyy-MM-dd")
                    elif isinstance(value, Decimal):
                        value = Decimal.ToDouble(value)
                    name = reader.GetName(i)  # "dim_store[name]" -> "name", "[value]" -> "value"
                    row[name[name.index("[") + 1:-1]] = value
                rows.append(row)
            reader.Close()
            return rows
        finally:
            connection.Close()

    def _find_port(self):
        """Power BI Desktop picks a new port each start; return the one serving the sales model."""
        roots = [Path(os.environ["USERPROFILE"]) / "Microsoft/Power BI Desktop Store App",
                 Path(os.environ["LOCALAPPDATA"]) / "Microsoft/Power BI Desktop"]
        for root in roots:
            for file in (root / "AnalysisServicesWorkspaces").glob("*/Data/msmdsrv.port.txt"):
                port = file.read_bytes().decode("utf-16-le").strip("﻿ \r\n")
                try:
                    self._query(port, 'EVALUATE ROW("x", [Net Sales])', None)
                    return port
                except Exception:  # stale file or another model
                    continue
        raise RuntimeError("The sales model is not open in Power BI Desktop.")

    def run(self, dax, role):
        try:
            if not self.loaded:
                self._load()
            if not self.port:
                self.port = self._find_port()
            return self._query(self.port, dax, role)
        except Exception as error:
            self.port = None
            raise Refused("The semantic model could not be queried: {}".format(error), "error")


def dax_date(d):
    return "DATE({},{},{})".format(d.year, d.month, d.day)


def dax_string(s):
    return '"' + s.replace('"', '""') + '"'


def year_earlier(d):
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29 February
        return d.replace(year=d.year - 1, day=28)


def comparison_dates(start, end):
    """The dates SAMEPERIODLASTYEAR compares with: one year earlier, and a period that ends on the last day
    of a month compares with the whole of that month (so 1-28 Feb 2025 compares with 1-29 Feb 2024)."""
    next_day = end + dt.timedelta(days=1)
    if next_day.day == 1:
        return year_earlier(start), year_earlier(next_day) - dt.timedelta(days=1)
    return year_earlier(start), year_earlier(end)


class Engine:
    def __init__(self, user, backend=None):
        if user not in USERS:  # fail closed
            raise ValueError("Unknown user '{}'. Set SALES_USER to a user in users.json.".format(user))
        self.user = user
        self.role = USERS[user]["role"]
        self.scope = USERS[user]["scope"]
        self.backend = backend or PowerBI()
        self.calls = []

    def _run(self, dax):
        return self.backend.run(dax, self.role)

    def data_range(self):
        row = self._run('EVALUATE ROW("first", MIN(fact_sales[date]), "last", MAX(fact_sales[date]))')[0]
        if not row["first"]:
            raise Refused("No sales are visible to you.", "no_data")
        return dt.date.fromisoformat(row["first"]), dt.date.fromisoformat(row["last"])

    def values(self, dimension):
        d = CATALOG["dimensions"][dimension]
        rows = self._run("EVALUATE DISTINCT({}[{}])".format(d["table"], d["column"]))
        return sorted(v for r in rows for v in r.values() if v)

    def list_metrics(self):
        return {"catalog_version": CATALOG["version"], "periods": CATALOG["periods"], "limits": LIMITS,
                "currency": CATALOG["currency"],
                "metrics": {k: {"definition": v["definition"], "unit": v["unit"],
                                "supports_prior_year": bool(v.get("compare"))}
                            for k, v in CATALOG["metrics"].items()}}

    def explain_metric(self, metric):
        m = self._metric(metric)
        return {"metric": metric, "model_measure": m["measure"], "definition": m["definition"], "unit": m["unit"],
                "budget_grain_only": bool(m.get("budget")), "catalog_version": CATALOG["version"]}

    def list_dimensions(self, dimension=None):
        if dimension is None:
            return {"dimensions": list(CATALOG["dimensions"]), "access_scope": self.scope}
        if dimension not in CATALOG["dimensions"] or CATALOG["dimensions"][dimension].get("group_only"):
            raise Refused("No value list for '{}'.".format(dimension))
        return {"dimension": dimension, "values": self.values(dimension), "access_scope": self.scope}

    def _metric(self, metric):
        if metric not in CATALOG["metrics"]:
            raise Refused("No governed metric called '{}'. Available: {}.".format(
                metric, ", ".join(CATALOG["metrics"])))
        return CATALOG["metrics"][metric]

    def _period(self, period, start, end):
        first, last = self.data_range()
        as_of = min(dt.date.today(), last)
        if period not in CATALOG["periods"]:
            raise Refused("Unknown period. Use one of: " + ", ".join(CATALOG["periods"]))
        if period == "custom":
            try:
                start, end = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
            except (TypeError, ValueError):
                raise Refused("A custom period needs start_date and end_date as YYYY-MM-DD.", "invalid")
        elif period == "last_week":  # last complete Monday-Sunday week
            end = as_of - dt.timedelta(days=(as_of.weekday() + 1) % 7)
            start = end - dt.timedelta(days=6)
        elif period == "last_month":  # last complete month
            next_day = as_of + dt.timedelta(days=1)
            end = as_of if next_day.day == 1 else as_of.replace(day=1) - dt.timedelta(days=1)
            start = end.replace(day=1)
        else:
            end = as_of
            if period == "mtd":
                start = as_of.replace(day=1)
            elif period == "qtd":
                start = dt.date(as_of.year, 3 * ((as_of.month - 1) // 3) + 1, 1)
            else:  # fiscal year starts 1 September
                start = dt.date(as_of.year if as_of.month >= 9 else as_of.year - 1, 9, 1)
        if start > end:
            raise Refused("start_date is after end_date.", "invalid")
        if (end - start).days + 1 > LIMITS["max_days"]:
            raise Refused("Date range exceeds the limit of {} days.".format(LIMITS["max_days"]), "limit")
        if start < first or end > last:
            raise Refused("Data covers {} to {} only.".format(first, last), "no_data")
        return start, end, as_of, first

    def query_metric(self, metric, period, group_by=None, filters=None, compare_to=None,
                     start_date=None, end_date=None):
        now = time.time()
        self.calls = [t for t in self.calls if now - t < 60]
        if len(self.calls) >= LIMITS["max_queries_per_minute"]:
            raise Refused("Query limit reached. Try again in a minute.", "limit")
        self.calls.append(now)

        m = self._metric(metric)
        group_by, filters = group_by or [], filters or {}
        if not isinstance(group_by, list) or not isinstance(filters, dict):
            raise Refused("group_by must be a list and filters an object.", "invalid")
        if len(group_by) > LIMITS["max_group_by"]:
            raise Refused("At most {} group_by dimensions.".format(LIMITS["max_group_by"]), "limit")
        for name in list(group_by) + list(filters):
            if name not in CATALOG["dimensions"]:
                raise Refused("No dimension '{}'. Available: {}.".format(name, ", ".join(CATALOG["dimensions"])))
            if m.get("budget") and name not in CATALOG["budget_dimensions"]:
                raise Refused("Budget exists per store and month only, so it cannot be split or filtered by "
                              "{}.".format(name))
        if compare_to not in (None, "prior_year"):
            raise Refused("compare_to only supports 'prior_year'.")
        if compare_to and not m.get("compare"):
            raise Refused("There is no governed prior-year comparison for {}.".format(metric))

        start, end, as_of, first = self._period(period, start_date, end_date)
        prior_start, prior_end = comparison_dates(start, end)
        if (compare_to or m.get("prior_year")) and prior_start < first:
            # a growth rate against a partly missing prior year would be wrong, not just incomplete
            raise Refused("A prior-year comparison for {} to {} needs data from {} to {}, but data starts on {}."
                          .format(start, end, prior_start, prior_end, first), "no_data")
        if m.get("budget"):
            if start.day != 1 or (end + dt.timedelta(days=1)).day != 1:
                raise Refused("Budget metrics need whole months. {} to {} is a partial month.".format(start, end))

        args = []
        for name in group_by:
            d = CATALOG["dimensions"][name]
            args.append("{}[{}]".format(d["table"], d["column"]))
        args.append("FILTER(ALL(dim_date[date]), dim_date[date] >= {} && dim_date[date] <= {})".format(
            dax_date(start), dax_date(end)))
        applied = {}
        for name, wanted in filters.items():
            d = CATALOG["dimensions"][name]
            if d.get("group_only"):
                raise Refused("Use period or start_date/end_date to filter by date.", "invalid")
            wanted = wanted if isinstance(wanted, list) else [wanted]
            if not wanted or len(wanted) > LIMITS["max_filter_values"]:
                raise Refused("Give 1 to {} values per filter.".format(LIMITS["max_filter_values"]), "limit")
            # only values that exist, and are visible to this user, ever reach the query
            known = {v.lower(): v for v in self.values(name)}
            matched = []
            for value in wanted:
                if str(value).lower() not in known:
                    raise Refused("'{}' is not a {} you can see. Your access: {}.".format(value, name, self.scope),
                                  "not_accessible")
                matched.append(known[str(value).lower()])
            applied[name] = matched
            args.append("TREATAS({{{}}}, {}[{}])".format(
                ", ".join(dax_string(v) for v in matched), d["table"], d["column"]))

        measures = [("value", m["measure"])]
        measures += [(x, x) for x in m.get("extra", [])]
        if compare_to:
            measures += [("prior_year", "Net Sales PY"), ("change_vs_prior_year", "Net Sales YoY %")]
        args += ['"{}", [{}]'.format(alias, measure) for alias, measure in measures]

        rows = self._run("EVALUATE SUMMARIZECOLUMNS({})".format(", ".join(args)))
        time_keys = [k for k in ("month_start", "date") if any(k in r for r in rows)]
        if time_keys:
            rows.sort(key=lambda r: r[time_keys[0]])
        else:
            rows.sort(key=lambda r: r.get("value") or 0, reverse=True)
        total_rows = len(rows)

        result = {
            "status": "ok" if rows else "no_data",
            "metric": metric,
            "definition": m["definition"],
            "unit": m["unit"],
            "period": {"requested": period, "start": str(start), "end": str(end), "data_as_of": str(as_of)},
            "filters": applied,
            "group_by": group_by,
            "access_scope": self.scope,
            "source": "Power BI semantic model, measure [{}], catalog {}".format(m["measure"], CATALOG["version"]),
            "rows": rows[:LIMITS["max_rows"]],
        }
        if compare_to:
            result["comparison_period"] = {"start": str(prior_start), "end": str(prior_end),
                                           "basis": "same calendar dates one year earlier"}
        if self.role:
            # A restricted user's numbers are their part of each group, never the group's full total.
            result["coverage"] = ("Values include only data within your access ({}). A group such as a country, "
                                  "channel or month shows your part of it, not its full total.".format(self.scope))
            level = self.role.split("_")[0].lower()          # Region_Oslo -> region, Country_Norway -> country
            broader = {"region": ["country"]}.get(level, [])
            for dim in [g for g in group_by if g in broader]:
                for row in result["rows"]:
                    row["covers"] = "{}, not all of {}".format(self.scope, row.get(dim))
        if total_rows > LIMITS["max_rows"]:
            result["truncated"] = "Showing {} of {} rows.".format(LIMITS["max_rows"], total_rows)
        return result

    def call(self, tool, arguments):
        """Single entry point: runs a tool, turns refusals into structured answers and writes the audit log."""
        try:
            if tool not in ("list_metrics", "list_dimensions", "explain_metric", "query_metric"):
                raise Refused("Unknown tool.")
            result = getattr(self, tool)(**arguments)
        except Refused as e:
            result = {"status": e.status, "message": str(e)}
            if e.status == "unsupported":
                result["available_metrics"] = list(CATALOG["metrics"])
        except TypeError:
            result = {"status": "invalid", "message": "Missing or unknown argument."}
        with AUDIT_LOG.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"time": dt.datetime.now().isoformat(timespec="seconds"), "user": self.user,
                                  "tool": tool, "arguments": arguments,
                                  "status": result.get("status", "ok"),
                                  "rows": len(result.get("rows", []))}) + "\n")
        return result
