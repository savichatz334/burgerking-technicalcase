# Governed sales reporting with Claude

| Folder / file | Contents |
|---|---|
| `generate_data.py` | Synthetic data generator |
| `Burgerking_casestudy.pbip` | Power BI project: semantic model (TMDL) with measures, region roles and test queries, and a one-page check report |
| `mcp_server/` | MCP server exposing the model to Claude |
| `tests/test_server.py` | End-to-end checks of the server |
| `docs/` | Model document, design write-up, architecture diagram (SVG, PNG, PDF) |
| `requirements.txt` | Python packages |

## Set up the data and model

See section 10 of [docs/model.md](docs/model.md).

## Run the Claude integration

Needs Windows, 64-bit Python (tested with 3.8), and Power BI Desktop with `Burgerking_casestudy.pbip` **open**. Install the packages:

    py -3.8-64 -m pip install --user -r requirements.txt

Test:

    py -3.8-64 tests/test_server.py

Connect from Claude Desktop (**Settings > Developer > Edit Config**), then restart it. Replace `python` with the full path of the Python that has pythonnet (`py -3.8-64 -c "import sys; print(sys.executable)"` prints it):

    {
      "mcpServers": {
        "sales-admin": {
          "command": "python",
          "args": ["C:\\path\\to\\BurgerKing\\mcp_server\\server.py"],
          "env": {"SALES_USER": "admin"}
        },
        "sales-oslo": {
          "command": "python",
          "args": ["C:\\path\\to\\BurgerKing\\mcp_server\\server.py"],
          "env": {"SALES_USER": "oslo_manager"}
        }
      }
    }

Enable only one of the two in a conversation, so it is clear whose access is used.

## Demo questions

1. What was net sales last week vs. last year in Oslo C?
2. What is year-to-date net sales by region? (ask as admin, then as the Oslo manager)
3. What was Bergen's budget attainment last month? (as the Oslo manager: refused)
4. What is our profit margin? (no governed metric)

## How it is governed

- Claude gets four tools: `list_metrics`, `list_dimensions`, `explain_metric`, `query_metric`. None accepts SQL or DAX.
- DAX is built only from `catalog.json`. Filter values must match values the user can see.
- The user comes from `SALES_USER`, set in the config, never by Claude. It maps to a model role in `users.json`; unknown users are refused.
- Limits are in `catalog.json`: rows, group-by dimensions, date range, filter values, queries per minute.
- Every call is written to `mcp_server/audit.log`.

## Prototype limits

The server connects to the local Power BI Desktop model as its owner and asks for a role. That is how Desktop tests roles; it is not authentication. In production, publish to Fabric and query with the signed-in user's identity.
