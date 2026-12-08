# Command-Line Interface (CLI)

Installing EVDSChat provides the `evdschat` command (plus `evdschat-mcp-login` as an alias for TCMB sign-in).

## Command Summary

| Command | Purpose |
| --- | --- |
| `evdschat app [--port N] [--host ADDR]` | Launch the Streamlit dashboard (`Search` · `Notebook` top nav; binds to `127.0.0.1` by default) |
| `evdschat notebook [--port N] [--host ADDR]` | Launch directly in the Jupyter-style Research Notebook window |
| `evdschat setup` | Interactive setup wizard for `EVDS_API_KEY`, AI provider/key, and TCMB login |
| `evdschat login` | Sign in to TCMB series discovery (EVDS MCP OAuth 2.0 PKCE) |
| `evdschat status` | Show resolved settings folder and check keys, TCMB, and `demetrapy`/Java (exit code `1` if incomplete) |
| `evdschat update --series CODE ... --start YYYY-MM-DD` | Export one or more EVDS series (1–12) directly to CSV via `evdspy` |
| `evdschat refresh-saved --start YYYY-MM-DD` | Recalculate every saved indicator plan (ideal for cron / schedulers) |
| `evdschat prune-runs --keep N [--dry-run]` | Clean up older cached run directories under `data/indicator_runs/` |

---

## Exporting Raw EVDS Series (`evdschat update`)

Fetch fresh observations (bypassing cache to capture historical revisions) and write `evds_data.csv` + `evds_summary.csv` into `data/` (or `--output`):

```bash
# Manufacturing capacity utilization (total & investment goods)
evdschat update --series TP.KKO2.IS.TOP TP.KKO2.IS.INVE --start 2010-01-01

# Custom end date and output folder
evdschat update --series TP.KKO2.IS.TOP --start 2020-01-01 --end 2025-12-31 --output ./exports
```

- `evds_data.csv` preserves native EVDS periods and columns.
- `evds_summary.csv` reports code, description, observation count, latest/previous non-missing dates and values, and absolute change.
- Responses are validated before replacing existing CSV files; failed runs leave prior exports intact and exit nonzero.

---

## Scheduled Refreshes (`refresh-saved` & `prune-runs`)

Keep your saved dashboard indicators fresh automatically without making any AI API calls:

```bash
# Recalculate every saved plan from 2015 onward
evdschat refresh-saved --start 2015-01-01

# Preview cleanup, keeping the 3 newest runs per indicator
evdschat prune-runs --keep 3 --dry-run

# Execute cleanup
evdschat prune-runs --keep 3
```

Example `crontab` entry (weekdays at 07:00):

```cron
0 7 * * 1-5 evdschat refresh-saved --start 2015-01-01
0 8 * * 0   evdschat prune-runs --keep 5
```

When you next open `evdschat app`, saved indicators and pinned Macro Monitor cards load the latest refreshed runs instantly from disk.
