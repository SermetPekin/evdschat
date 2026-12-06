# Interactive Dashboard

Launch the Streamlit dashboard locally (bound to `127.0.0.1` by default):

```bash
evdschat app
# Custom port:
evdschat app --port 8502
```

## 1. Search-First Home Screen

The home page opens with a clean search composer, one-click macroeconomic examples, and a date-range picker (`5Y`, `10Y`, `2010+`, `2000+`, or custom dates).

<div class="evds-shot">
  <img src="_static/ui-home.svg" alt="EVDSChat search composer and example pills">
</div>

When you submit a question:

1. **Discovery (TCMB MCP)**: EVDSChat navigates TCMB's official catalog (`list_categories` → `list_datagroups` → `list_series`) and enriches missing units/frequencies via `evdspy.get_metadata` without downloading observations.
2. **Planning (AI + Local Engine Tools)**: Your configured AI provider calls four read-only local tools (`inspect_sources`, `describe_alignment`, `validate_plan`, `get_series_metadata`) to verify units, frequency alignment, and formula validity.
3. **Local Calculation (`evdspy` + `demetrapy`)**: EVDSChat downloads only the selected series at native frequency, scales monetary/count/physical units canonically, applies calendar alignment and optional JDemetra+ seasonal adjustment, and renders the result card.

## 2. Result Card, Tabs & Follow-Up Refinements

<div class="evds-shot">
  <img src="_static/ui-result.svg" alt="EVDSChat calculated result card with tabs and follow-ups">
</div>

Every calculated indicator card includes:

- **Summary KPIs**: Latest observation, period-over-period change, and year-over-year change.
- **Interactive ECharts plot**: Hover tooltips, zoom, PNG export, and an automatic **Overlay unadjusted raw** toggle whenever seasonal adjustment (`sa()` / `trend()`) is used.
- **Multi-series support**: Ask to compare 2–6 series in one question (e.g., *"Plot USD/TRY and EUR/TRY together"* or *"Compare policy rate and annual CPI inflation"*), rendered with shared charts and dual axes when appropriate.
- **Inspection tabs**:
  - **Chart** — interactive visualization
  - **Data** — calculated observations (plus unadjusted values when seasonally adjusted)
  - **Stats** — deterministic gap-aware macro momentum, YoY, SAAR, acceleration, and historical percentile rank
  - **Seasonality** — on-demand JDemetra+ decomposition (`demetrapy`) with Turkish moving-holiday calendar toggle and diagnostics
  - **Formula & assumptions** — exact AST formula, currency/scaling choices, and stock/flow alignment notes
  - **Sources & Evidence** — verified EVDS metadata table and original TCMB MCP discovery excerpts

### Follow-Up Refinements

Below every result sits a follow-up bar with one-click suggestions (**In USD**, **Quarterly**, **Inflation-adjusted**, **Seasonally adjusted**, **Year-on-year change**, **Last 5 years**). Follow-ups first re-plan using the result's **already verified sources** (no new MCP discovery calls), searching TCMB again only if a new input series (like an exchange rate or CPI index) is needed.

## 3. Macro Monitor, Compare & Saved Library

<div class="evds-shot">
  <img src="_static/ui-monitor.svg" alt="EVDSChat Macro Monitor, Compare Indicators and Saved Library">
</div>

- **Macro Monitor**: Click **Save & pin** on any indicator to pin a compact live KPI + sparkline card at the top of your workspace.
- **Compare Indicators**: Put up to 6 saved indicators on one chart in **Values** mode (up to two units on dual axes) or **Indexed (100)** mode (rebased to 100 at their first common period).
- **Saved Indicators**: Stored locally in `data/indicators.sqlite3`. Each row reloads its latest cached run instantly (`O(1)` lookup, zero downloads); click **Recalculate** or **Refresh all** to fetch fresh observations including historical revisions. Use **Export** / **Import** to share JSON definitions (formulas and verified plans only — never keys or observations).

## 4. Free Formula Playground (Zero AI)

Open **Formula playground · free EVDS box** directly inside the dashboard to write free-form EVDS ticker formulas in a monospace code editor — no AI key or TCMB MCP login needed, only `EVDS_API_KEY`:

- Click starter snippets (**KKO (raw vs SA)**, **Tourism YoY**, **KKO spread**, **Annual sum vs mean**) or type any single expression or multi-line `name = expr` block (`#` comments, `_` helpers, `agg="sum"|"mean"|"last"`).
- Click **Run formula** to fetch EVDS metadata and observations locally and inspect **KPI cards**, an interactive **Chart** (Values or Indexed-to-100), the **Data** table with CSV/Excel downloads, and **Details** (units, aggregations, canonical formulas, and warnings).

## 5. Reports, Workbooks & Standalone Code Exports

Click **Download** on any result card to generate artifacts on demand:

| Export | Description |
| --- | --- |
| **Methodology report (HTML)** | Self-contained printable page with question thread, latest value, formula, sources, assumptions, checks, and observations (print to PDF from your browser) |
| **Excel workbook (`.xlsx`)** | Multi-sheet workbook: Indicator, Methodology, Sources, Aligned inputs, and one raw sheet per source series |
| **Standalone Python (`.py`)** | Clean, human-readable Python script using `evdspy`, `pandas`, and `demetrapy` — runs independently without `evdschat` |
| **Jupyter notebook (`.ipynb`)** | Executable notebook version of the exact same reproducible calculation |
| **CSV / Source ZIP** | Calculated CSV, aligned-inputs CSV, and a ZIP of raw source CSVs with `definition.json` & `research.json` |
