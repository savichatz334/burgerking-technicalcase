# Governed sales reporting with Claude

| Folder / file | Contents |
|---|---|
| `generate_data.py` | Synthetic data generator |
| `Burgerking_casestudy.pbip` | Power BI project: semantic model (TMDL) with measures, region and country roles, and test queries, and a one-page check report |
| `mcp_server/` | MCP server exposing the model to Claude |
| `claude_plugin/`, `.claude-plugin/` | Claude Code plugin: the sales server as one connector with a picker for which user to connect as |
| `tests/test_server.py` | End-to-end checks of the server: access, refusals, limits, the MCP protocol |
| `tests/test_metrics.py` | Every metric, period and split checked against an independent calculation from the CSV files |
| `docs/` | Model document, design write-up, architecture diagram (SVG, PNG, PDF) |
| `requirements.txt` | Python packages |

## Set up the data and model

See section 10 of [docs/model.md](docs/model.md).

## Run the Claude integration

Needs Windows, 64-bit Python (tested with 3.8), and Power BI Desktop with `Burgerking_casestudy.pbip` **open**. Install the packages:

    py -3.8-64 -m pip install --user -r requirements.txt

Test:

    py -3.8-64 tests/test_server.py
    py -3.8-64 tests/test_metrics.py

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

Add one entry per region manager the same way, for example `"sales-bergen"` with `"SALES_USER": "bergen_manager"`. Every region has a manager user in `mcp_server/users.json` (`aarhus_manager`, `bergen_manager`, ... `uppsala_manager`), each mapped to its region role in the model. Each country also has a manager (`denmark_country_manager`, `finland_country_manager`, `norway_country_manager`, `sweden_country_manager`) who sees all of that country's regions (see section 8 of [docs/model.md](docs/model.md)).

Enable only one entry in a conversation, so it is clear whose access is used.

### Claude Code plugin with a user picker

The repository is also a Claude Code plugin marketplace. The `burgerking-sales` plugin runs the same server as one connector and asks which user to connect as, offering every user in `users.json` (admin, the 12 region managers and the 4 country managers):

    claude plugin marketplace add C:\path\to\BurgerKing
    claude plugin install burgerking-sales@burgerking-case

Then in Claude Code run `/plugin configure burgerking-sales@burgerking-case` and set **Connect as**, **Path to server.py** and **Python** (the 64-bit Python with pythonnet). **Connect as** has no default, so the plugin does not connect until a user is chosen; admin is never picked by accident. To switch user, change **Connect as** and start a new session.

**One identity per session.** Claude Code also shows the `sales-*` entries from Claude Desktop's config. Use either the plugin or one of those entries, never both: with two connections, Claude can answer from the one with wider access. The server cannot see other connections, so this is enforced by whoever configures Claude, not by the server. The plugin files are in `claude_plugin/burgerking-sales` and `.claude-plugin/marketplace.json`.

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
