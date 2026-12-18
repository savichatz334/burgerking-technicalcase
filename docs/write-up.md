# Governed sales reporting with Claude: design write-up

## Problem

With 200+ stores and several channels, the same question gets different answers from different reports. The goal is one governed definition of each sales metric, used by reports and by Claude.

## Status

| Area | State |
|---|---|
| Synthetic data, star schema, measures, tests | Built |
| Region roles and manager users (all 12 regions) and country roles (all 4 countries) | Defined |
| Claude integration (Part 2): MCP server on the local model, automated checks pass | Built |
| Server connected to Claude, demo questions answered | Done |
| Publishing to Fabric | Not yet done |

## Design decisions

**Star schema at order-line grain.** One fact table with four dimensions keeps filters predictable and supports every required metric, including average ticket.

**Metrics live in the model.** All logic is in named DAX measures. Reports and Claude ask for a measure and never re-derive it, so they cannot disagree.

**Model as code.** The model is saved as a Power BI project (TMDL), so definitions can be reviewed and versioned.

**Explicit sales rules.** Sales exclude tax. Refunded lines are left out of gross sales and also subtracted in net sales. Fiscal year starts 1 September.

**Same-store rule.** A store qualifies for a period if it opened at least 13 months before the period starts. The same stores are used for both years. This keeps new openings from inflating growth.

**Budget stays at its own grain.** Attainment is shown only for whole months at store level or above. Otherwise it is blank. A blank is better than an allocated number nobody can defend. Stores without a budget are left out of the numerator.

**Tests.** Uniqueness, referential integrity and reconciliation run as one DAX query. They were checked against deliberately bad data: 5 duplicate lines and 5 unknown stores were both detected. A second suite recomputes every metric, period and split from the CSV files in plain Python and compares it with the server's answers (198 checks). It found two bugs, both fixed: a February comparison stated 28 Feb as the prior-year end while the model used 29 Feb, and a comparison reaching back before the data started showed growth against a partial year (+194% instead of a refusal).

## Claude integration

- **MCP server** between Claude and the model, with typed tools: list metrics, list dimensions, query a metric, explain a metric.
- **No free-form queries.** Claude picks from allowed metrics, dimensions, filters and periods. The server builds the DAX.
- **Row-level security** uses the model's own roles. The user is set in the server configuration, so Claude cannot change the region. This is a stand-in for real sign-in.
- **Limits** on rows, date range, group-by dimensions, query rate and run time. Calls are logged.
- **Periods** are relative to the latest date in the data; "last week" is the last complete Monday-Sunday week.
- **Unanswerable questions** get an explicit "not available", with the list of available metrics.
- **Transparency:** every answer states the metric definition, the actual period dates, filters and region scope.

## Trade-offs

| Choice | Gain | Cost |
|---|---|---|
| Import mode over Direct Lake | Works without Fabric capacity, simple to run | Data needs refreshing; less like production |
| Typed tools over generated queries | Answers match official numbers, safer | Claude can only answer what is exposed |
| Static region roles | Simple to test and explain | One role per region to maintain |
| Calendar-date prior year | Matches month totals | Weekdays do not line up in short periods |
| Blank budget below month grain | No invented numbers | No daily budget tracking |

## Known limitations

- Data is synthetic. Budgets were generated from actual sales, so attainment close to 100% says nothing about performance.
- No store closure or refurbishment dates, so the same-store rule cannot exclude them.
- Data starts January 2024, so the first fiscal year is partial and has no prior year; comparisons reaching before January 2024 are refused.
- Refunds are dated on the original sale, not the day of the refund.
- All amounts are in EUR for every country. Real stores would trade in NOK, SEK, DKK and EUR, and would need converting at an agreed rate before amounts are added across countries.

## With more time

1. Publish to Fabric with a Lakehouse and Direct Lake.
2. One dynamic security role using a user-to-region table.
3. A set of questions with known answers, to check Claude after every change.
4. Run the model tests automatically on each change, and version the metric definitions.
5. A store lifecycle table (closures, refurbishments) and weekday-aligned comparison.
6. A central, tamper-proof audit store for the hosted server, instead of a local log file.
