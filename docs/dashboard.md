# Interactive Dashboard

Launch the Streamlit dashboard locally (bound to `127.0.0.1` by default):

```bash
evdschat app          # opens on Search (top nav switches between Search and Notebook)
evdschat notebook     # opens directly in the Jupyter-style Research Notebook window
# Custom port:
evdschat app --port 8502
```

## 1. Search-First Home Screen

The home page opens with a clean search composer, one-click macroeconomic examples, a date-range picker (`5Y`, `10Y`, `2010+`, `2000+`, or custom dates), and a top-bar **`Formula playground`** button for direct zero-AI EVDS formula work.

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

### Follow-Up Refinements & Handoff to Formula Playground

Below every result sits a follow-up bar with one-click suggestions (**In USD**, **Quarterly**, **Inflation-adjusted**, **Seasonally adjusted**, **Year-on-year change**, **Last 5 years**). Follow-ups first re-plan using the result's **already verified sources** (no new MCP discovery calls), searching TCMB again only if a new input series (like an exchange rate or CPI index) is needed.

Want to remix an AI-discovered formula yourself with **zero extra AI calls**? Click **`Open in playground`** in the top-right action bar of any calculated result card — EVDSChat copies the verified formula(s), target frequency, and any `agg=` downsampling rules straight into the front-and-center **Formula playground**.

## 3. Free Formula Playground (Zero AI)

Click **`Formula playground`** right under the search box to open a front-and-center monospace formula editor immediately below the search bar — **no AI key or TCMB MCP login needed**, only `EVDS_API_KEY`:

<div class="evds-shot">
  <img src="_static/ui-playground.svg" alt="EVDSChat Formula Playground with starter snippets, function chips, and live chart">
</div>
<p class="evds-shot-caption">Front-and-center Formula Playground: write single expressions or multi-line blocks with <code>#</code> comments, insert function templates in one click, and plot or export immediately.</p>

- **Starter snippets**: One-click templates (**KKO (raw vs SA)**, **Tourism YoY**, **KKO spread**, **Annual sum vs mean**) fill the editor and target frequency so you can run an example right away.
- **Interactive function helpers**: Click `+ series()`, `+ lag()`, `+ pct_change()`, `+ rolling_mean()`, `+ rolling_sum()`, `+ rebase()`, `+ real()`, `+ sa()`, or `+ trend()` to append a template line, or open **`Functions & syntax`** for the full quick-reference table.
- **Instant outputs**: Click **Run formula** to fetch EVDS metadata and observations locally and inspect **KPI cards**, an interactive **Chart** (**Values** or **Indexed (100)**, auto-indexing when plotting >2 distinct units), the **Data** table with **CSV / Excel** downloads, and **Details** (resolved units, aggregations, canonical formulas, and warnings).

## 4. Jupyter-Style Research Notebook (`evdschat notebook`)

Switch to **Notebook** in the top navigation bar (or launch directly with `evdschat notebook`) to build multi-step economic research briefs cell by cell:

- **4 sequential cell types:**
  - **Question · AI** — ask a natural-language question, inspect KPIs/chart/sources, refine in place, or **Convert to Formula cell** to turn it into an editable zero-AI cell below.
  - **Formula · Zero AI** — write EVDS DSL expressions with per-cell ready `+ function()` chips, a **Snippets** popover, CSV/Excel downloads, and zero AI/MCP dependency.
  - **Note (Markdown)** — add headings and commentary between charts with Edit / Render toggle.
  - **Saved indicator** — embed any saved indicator from your library (loads cached runs automatically or recalculates live).
- **Cell chaining (`From earlier cells:`):** Every executed Question, Formula, or Saved cell exports its named series downstream. Click an upstream variable chip in any later Formula cell — or reference it directly by name (e.g. `real_rate = series("TP.APIFON4", agg="mean") - cpi_yoy`) — and click **Run all** to execute top-to-bottom.
- **Save, reload & export:** Save and reopen notebooks locally (`data/notebooks/*.evdsnb.json`), share and open (upload) existing `.evdsnb.json` files from the **Notebooks** menu, or export clean, idiomatic **Jupyter `.ipynb`** notebooks (using real `evdschat` Python DSL expressions and `.frame.plot()`) and **Markdown reports (`.md`)**.

## 5. Macro Monitor, Compare & Saved Library

<div class="evds-shot">
  <img src="_static/ui-monitor.svg" alt="EVDSChat Macro Monitor, Compare Indicators and Saved Library">
</div>

- **Macro Monitor**: Click **Save & pin** on any indicator to pin a compact live KPI + sparkline card at the top of your workspace.
- **Compare Indicators**: Put up to 6 saved indicators on one chart in **Values** mode (up to two units on dual axes) or **Indexed (100)** mode (rebased to 100 at their first common period).
- **Saved Indicators**: Stored locally in `data/indicators.sqlite3`. Each row reloads its latest cached run instantly (`O(1)` lookup, zero downloads); click **Recalculate** or **Refresh all** to fetch fresh observations including historical revisions. Use **Export** / **Import** to share JSON definitions (formulas and verified plans only — never keys or observations).

## 6. Reports, Workbooks & Standalone Code Exports

Click **Download** on any result card to generate artifacts on demand:

| Export | Description |
| --- | --- |
| **Methodology report (HTML)** | Self-contained printable page with question thread, latest value, formula, sources, assumptions, checks, and observations (print to PDF from your browser) |
| **Excel workbook (`.xlsx`)** | Multi-sheet workbook: Indicator, Methodology, Sources, Aligned inputs, and one raw sheet per source series |
| **Standalone Python (`.py`)** | Clean, human-readable Python script using `evdspy`, `pandas`, and `demetrapy` — runs independently without `evdschat` |
| **Jupyter notebook (`.ipynb`)** | Executable notebook version of the exact same reproducible calculation |
| **CSV / Source ZIP** | Calculated CSV, aligned-inputs CSV, and a ZIP of raw source CSVs with `definition.json` & `research.json` |
