# Sales semantic model

Model: `Burgerking_casestudy.pbip` (Power BI project, TMDL, Import mode). Data: synthetic, from `generate_data.py` (seed 42).

## 1. Star schema

```
            dim_date            dim_product
               | 1                  | 1
               | *                  | *
dim_store 1--* fact_sales *--1 dim_channel
    | 1
    | *
 budget_sales        (month is linked to dim_date inside the measures)
```

## 2. Grain and keys

| Table | Grain (one row per) | Key | Rows |
|---|---|---|---|
| fact_sales | order line | order_line_id | 1,679,479 |
| dim_store | store | store_id | 200 |
| dim_product | product | product_id | 55 |
| dim_channel | sales channel | channel_id | 4 |
| dim_date | calendar day, Jan 2024 to Nov 2026 | date | 1,065 |
| budget_sales | store per month | (month, store_id) | 6,215 |

`order_id` groups order lines and is used to count orders.

## 3. Relationships

All are many-to-one with single-direction filtering.

| From (many) | To (one) |
|---|---|
| fact_sales[date] | dim_date[date] |
| fact_sales[store_id] | dim_store[store_id] |
| fact_sales[product_id] | dim_product[product_id] |
| fact_sales[channel_id] | dim_channel[channel_id] |
| budget_sales[store_id] | dim_store[store_id] |

`budget_sales[month]` has no relationship to `dim_date`. The budget measures apply the link with `TREATAS` on `dim_date[month_start]` (calculated column: first day of the month).

## 4. Business rules

- **Tax** is excluded from all sales measures. `gross_amount` does not include tax.
- **Currency**: every amount is in EUR, for all four countries (amount columns and measures are formatted in €, and each amount measure's description says so). The MCP server returns `"unit": "EUR"` with amounts, `count` with units and orders, and `fraction` with percentages.
- **Refunds** are flagged lines (`refund_flag = 1`) with positive amounts, dated on the sale date. Gross sales, discounts, units and orders ignore flagged lines. Net sales also subtracts the refunded value.
- **Fiscal year** starts 1 September and is named by the year it ends in.
- **Quarter** (QTD) is the calendar quarter, not the fiscal quarter.
- **Week** in `dim_date` is the ISO week.

## 5. Governed metrics

Each measure also carries its definition as a description in the model. For the metrics Claude can query, that description is the same text as in `mcp_server/catalog.json`.

| Metric | Definition |
|---|---|
| Gross Sales | Sum of gross_amount, non-refunded lines |
| Discounts | Sum of discount_amount, non-refunded lines |
| Refunds | gross_amount minus discount_amount, refunded lines |
| Net Sales | Gross Sales minus Discounts minus Refunds |
| Units Sold | Sum of quantity, non-refunded lines |
| Orders | Distinct order_id, non-refunded lines |
| Average Ticket | Net Sales divided by Orders |
| Net Sales MTD / QTD / YTD | Net Sales to date in the month, calendar quarter, fiscal year |
| Net Sales PY | Net Sales for the same calendar dates one year earlier; a period ending on a month's last day compares with the whole month (1-28 Feb 2025 with 1-29 Feb 2024) |
| Net Sales YoY % | (Net Sales - PY) / PY, all stores |
| Net Sales Same-Store (and PY) | Net Sales (and prior year) for qualifying stores only |
| Same-Store Sales Growth % | (Same-Store - Same-Store PY) / Same-Store PY |
| Same-Store Count | Number of qualifying stores |
| Budget Net Sales | Monthly store budget, see section 7 |
| Net Sales Budgeted Stores | Net Sales of stores that have a budget in the period |
| Budget Attainment % | Net Sales Budgeted Stores / Budget Net Sales |
| Budget Variance | Net Sales Budgeted Stores - Budget Net Sales |

## 6. Same-store rule

A store is **same-store for a period** if its `open_date` is at least **13 months before the first day of that period**. It has then traded through the whole prior-year comparison window. The same set of stores is used for the current and the prior-year figure, and it is re-evaluated for every period.

Limits: the data has no closure or refurbishment dates, so those are not excluded. Dates are compared by calendar date, not weekday. A prior-year comparison or same-store growth whose prior-year dates start before the data does is refused, not shown against a partial year.

## 7. Budget grain

The budget is per month and store; sales are per order line. Budget measures return **blank** when:

- the selected dates do not cover whole months, or
- the view is filtered or split by product or channel.

Attainment counts only sales of stores that have a budget (about 5% of stores have none). Over several months, a store counts as budgeted if it has a budget in any of them; in this data every budgeted store has a budget for every month it trades. No budget is allocated down to days, products or channels.

## 8. Row-level security

| Role | Filter on dim_store | Country | MCP user (`SALES_USER`) |
|---|---|---|---|
| Region_Aarhus | `[region] = "Aarhus"` | Denmark | `aarhus_manager` |
| Region_Copenhagen | `[region] = "Copenhagen"` | Denmark | `copenhagen_manager` |
| Region_Helsinki | `[region] = "Helsinki"` | Finland | `helsinki_manager` |
| Region_Tampere | `[region] = "Tampere"` | Finland | `tampere_manager` |
| Region_Bergen | `[region] = "Bergen"` | Norway | `bergen_manager` |
| Region_Oslo | `[region] = "Oslo"` | Norway | `oslo_manager` |
| Region_Stavanger | `[region] = "Stavanger"` | Norway | `stavanger_manager` |
| Region_Trondheim | `[region] = "Trondheim"` | Norway | `trondheim_manager` |
| Region_Gothenburg | `[region] = "Gothenburg"` | Sweden | `gothenburg_manager` |
| Region_Malmo | `[region] = "Malmo"` | Sweden | `malmo_manager` |
| Region_Stockholm | `[region] = "Stockholm"` | Sweden | `stockholm_manager` |
| Region_Uppsala | `[region] = "Uppsala"` | Sweden | `uppsala_manager` |

Country managers see every region in their country:

| Role | Filter on dim_store | MCP user (`SALES_USER`) |
|---|---|---|
| Country_Denmark | `[country] = "Denmark"` | `denmark_country_manager` |
| Country_Finland | `[country] = "Finland"` | `finland_country_manager` |
| Country_Norway | `[country] = "Norway"` | `norway_country_manager` |
| Country_Sweden | `[country] = "Sweden"` | `sweden_country_manager` |

The filter flows from `dim_store` to both sales and budget. There is no admin role: an unrestricted user is one the calling service runs without a role (for example a workspace admin); its MCP user is `admin`. Every region and every country has one role and one manager user. A restricted user's numbers are always their part of a group, never the group's full total. The MCP server says so in a `coverage` note, and when a region manager groups by country it marks the row too: the Stockholm manager's "Sweden" row reads `"covers": "Stockholm region only, not all of Sweden"`. The MCP server applies exactly one role per user; in Power BI itself a person in two roles would see the union of both.

## 9. Tests

Run `DAXQueries/Query 3.dax` (inside the `.SemanticModel` folder) in DAX query view. Each row should show 0 failures.

- Uniqueness: order_line_id, store_id, product_id
- Referential integrity: store, product, channel and date keys
- Reconciliation: Net Sales summed by store, channel and month equals the total

To show the tests catch errors, run `python generate_data.py --dirty` and refresh. It plants 5 duplicate order lines and 5 unknown store keys, and the two matching tests then report 5 each.

Two Python suites test the MCP server against the open model:

- `tests/test_server.py` (59 checks): each region and country manager sees only their own data, partial totals are labelled, amounts carry EUR, catalog definitions equal the model's descriptions, refusals, limits, and the server over the MCP protocol.
- `tests/test_metrics.py` (198 checks): recomputes every metric from the CSV files in plain Python, from the rules above, sharing no code with the DAX. It covers all 11 metrics for last week, last month, MTD, QTD, YTD, a mid-month range, a fiscal year and a leap-year February; splits by region, country, channel, category, month and store; the Oslo and Sweden managers; prior-year values and the comparison dates stated; the period dates for awkward "as of" days (month end, mid-month, fiscal-year boundaries, a Sunday); and the model's own MTD / QTD / YTD measures.

## 10. Setup

1. `pip install -r requirements.txt`, then `python generate_data.py --out C:\BurgerKing\data`.
2. Open `Burgerking_casestudy.pbip` in Power BI Desktop.
3. All six tables read from the `DataFolder` parameter, default `C:\BurgerKing\data\`. To use another folder, change it in **Transform data > Edit parameters** (keep the trailing `\`).
4. Click **Refresh**.

Auto date/time is off; `dim_date` is marked as the date table.
