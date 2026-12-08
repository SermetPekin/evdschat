# EVDSChat

[![CI](https://github.com/SermetPekin/evdschat/actions/workflows/ci.yml/badge.svg?1)](https://github.com/SermetPekin/evdschat/actions/workflows/ci.yml?1)
[![Publish to PyPI](https://github.com/SermetPekin/evdschat/actions/workflows/pub.yml/badge.svg)](https://github.com/SermetPekin/evdschat/actions/workflows/pub.yml)
[![PyPI version](https://img.shields.io/pypi/v/evdschat?color=0F766E)](https://pypi.org/project/evdschat/)
[![Python versions](https://img.shields.io/pypi/pyversions/evdschat)](https://pypi.org/project/evdschat/)
[![Downloads](https://img.shields.io/pypi/dm/evdschat?color=0F766E)](https://pypi.org/project/evdschat/)
[![Documentation Status](https://readthedocs.org/projects/evdschat/badge/?version=latest)](https://evdschat.readthedocs.io/en/latest/?badge=latest)
[![License: GPL v3+](https://img.shields.io/github/license/SermetPekin/evdschat)](https://github.com/SermetPekin/evdschat/blob/main/LICENSE)

Ask about the Turkish economy in plain language — or write concise, reproducible formulas in Python. EVDSChat finds the right CBRT EVDS series through TCMB's official MCP server, lets an AI model plan the calculation (sources, currency conversion, frequency alignment), then downloads observations via **[evdspy](https://github.com/SermetPekin/evdspy)** and calculates everything **locally** (including JDemetra+ seasonal adjustment via **[demetrapy](https://github.com/SermetPekin/demetrapy)**) — with the sources, assumptions and checks shown next to every number.

- Search-first dashboard with follow-up refinements ("in USD", "quarterly", "real terms", "seasonally adjusted")
- Jupyter-style **Research Notebook** window (`evdschat notebook` or top nav **Notebook**): sequential AI Question, zero-AI Formula, Note, and Saved-indicator cells with upstream variable chaining, local save/load (`.evdsnb.json`), and idiomatic `.ipynb` / Markdown export
- Zero-AI Python formula DSL (`evdschat.calc`) + natural-language `evdschat.ask`
- Local JDemetra+ seasonal adjustment (`TRAMO/SEATS` & `X-13`) with Turkish Bayram moving-holiday calendar
- Saved indicator library & pinned Macro Monitor: recalculate, edit, delete, import/export
- Compare indicators on one chart (original units or indexed to 100)
- Shareable outputs: printable methodology report, Excel workbook, CSV/ZIP, chart PNG, standalone `.py` & `.ipynb`
- CLI for CSV exports and scheduled refreshes

![EVDSChat search-first dashboard](https://raw.githubusercontent.com/SermetPekin/evdschat/main/docs/_static/ui-home.png)

![EVDSChat Formula Playground with clickable function chips and live chart](https://raw.githubusercontent.com/SermetPekin/evdschat/main/docs/_static/ui-playground.png)

![EVDSChat local calculation result with JDemetra+ seasonal adjustment overlay](https://raw.githubusercontent.com/SermetPekin/evdschat/main/docs/_static/ui-result.png)

## Install

Requires Python 3.11 or newer. [pipx](https://pipx.pypa.io/) keeps the app in its own environment:

```bash
pipx install evdschat          # or: python -m pip install evdschat
evdschat app                   # opens the dashboard (guides you through first-run setup)
# Or configure in a terminal first:
evdschat setup                 # store API keys, connect TCMB discovery
```

First-run setup (in the app's Setup dialog or `evdschat setup`) asks for:

- an **EVDS API key** — register at [CBRT EVDS](https://evds3.tcmb.gov.tr/login);
- an **AI provider & API key** — choose **OpenAI**, **Google Gemini**, **Anthropic Claude**, or **Mistral**; searches call that provider's API and may incur charges;
- a one-time **TCMB sign-in** for series discovery (a TCMB page opens in your browser).

Keys are written only to a local `.env` with owner-only permissions (`0600`) and are
only editable from the browser when accessed on `127.0.0.1` / `localhost` (never echoed back
into the UI). Check the configuration any time with `evdschat status`.

### Where settings and data live

| What | Location |
| --- | --- |
| `.env` (keys, model) | settings folder |
| `.evds-mcp/` (TCMB OAuth tokens) | settings folder |
| `data/` (saved indicators, calculation runs, CSV exports) | settings folder |

The settings folder is, in order: `EVDSCHAT_HOME` if set; the current directory
if it already contains a `.env` or `.evds-mcp/` (development checkouts); otherwise
`~/.evdschat`.

### Commands

```text
evdschat app [--port N] [--host ADDR]        dashboard (Search · Notebook top nav, listens on 127.0.0.1)
evdschat notebook [--port N] [--host ADDR]   open directly in the Jupyter-style Research Notebook window
evdschat setup                               keys + TCMB sign-in
evdschat login                               TCMB sign-in only
evdschat status                              what is configured (exit code 1 if incomplete)
evdschat update --series CODE1 CODE2 --start 2020-01-01   export specified EVDS series to CSV
evdschat refresh-saved --start 2015-01-01   recalculate every saved indicator
```

`refresh-saved` is meant for cron or other schedulers; each run is stored under
`data/indicator_runs/`, and the dashboard shows the latest run without downloading again.
Example (weekdays at 07:00): `0 7 * * 1-5 evdschat refresh-saved --start 2015-01-01`.

### Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp .env.example .env        # or run: evdschat setup
evdschat app
```

The dashboard lives in `src/evdschat/app/dashboard.py`; its theme sits next to it
in `src/evdschat/app/.streamlit/config.toml` so installed copies keep the look.
An existing environment variable takes precedence over `.env`. No API key argument is
passed to evdspy, avoiding its explicit-key file-saving behavior.

## Dashboard

Open the local URL printed by Streamlit (normally `http://localhost:8501`).
The home page is search-first for any CBRT EVDS indicator: enter an economic
question in the query bar, pick a date range (using the calendar button under
the search box), and click **Search** (or press Enter).

- EVDSChat discovers matching EVDS series via TCMB's official MCP server, plans
  frequency alignment and currency conversion, downloads native observations via
  `evdspy`, and calculates locally.
- Results display interactive charts, summary metrics, calculated observations,
  assumptions, source evidence, and downloads (HTML/Markdown report, Excel, CSV,
  ZIP, standalone Python script, and Jupyter notebook).
- Follow-up refinements update the active result in place (for example, switching
  currency, frequency, real terms, year-on-year change, or seasonal adjustment).
- No fabricated values are shown before a successful fetch. Stored credentials are
  never echoed back into the dashboard; first-run Setup only writes `.env` when
  running locally on `127.0.0.1` / `localhost`.

## Formula playground, formula editor and AI assistance

Install the updated dependencies with `python -m pip install -e .`, then restart
Streamlit.

- **Research Notebook** (switch to **Notebook** in the top bar or run `evdschat notebook`): a Jupyter-style sequential workspace where you mix **AI Question** cells, zero-AI **Formula** cells (with per-cell `+ function()` buttons and starter snippets), **Markdown Note** cells, and **Saved indicator** cells. Later Formula cells can chain directly off named outputs from earlier cells, run sequentially with **Run all**, save/reload locally (`data/notebooks/*.evdsnb.json`), and export to clean, idiomatic EVDSChat Python DSL **Jupyter `.ipynb`** notebooks or **Markdown reports**.
- **Formula playground** (launched directly from the **`Formula playground`** button under the search box, or via **`Open in playground`** on any AI result card) gives you a front-and-center monospace code box with starter snippets, clickable `+ series()` / `+ lag()` / `+ pct_change()` / `+ rolling_mean()` / `+ rolling_sum()` / `+ rebase()` / `+ real()` / `+ sa()` / `+ trend()` insert chips, a **`Functions & syntax`** reference popover, KPI cards, an interactive chart (Values or Indexed-to-100), and CSV/Excel downloads — **zero AI calls**, only `EVDS_API_KEY`.
- **Write your own formula** builds a saved indicator plan directly from any EVDS
  ticker formula with **no AI key required**.

To enable AI suggestions, configure your provider in the in-app **Setup & AI settings**
dialog (or locally in `.env` — never overwrite an existing `.env` or paste keys into prompts):

```dotenv
AI_PROVIDER=openai          # openai | gemini | anthropic | mistral
OPENAI_API_KEY=your-local-key
OPENAI_MODEL=gpt-6-luna
```

Supported providers (`AI_PROVIDER`):
- `openai` (`OPENAI_API_KEY`, `OPENAI_MODEL`, default `gpt-6-luna`)
- `gemini` (`GEMINI_API_KEY`, `GEMINI_MODEL`, default `gemini-3.8-flash`)
- `anthropic` (`ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`, default `claude-sonnet-4-6`)
- `mistral` (`MISTRAL_API_KEY`, `MISTRAL_MODEL`, default `mistral-large-latest`)

Existing environment settings take precedence over `.env`. Unit tests mock all provider APIs and incur no model charges.
EVDS observation retrieval continues through evdspy. Series discovery now uses
the official EVDS MCP server through a local authenticated client.
The [official EVDS MCP guide](https://evds3.tcmb.gov.tr/igmevdsms-dis/documents/showDocument?docId=27)
describes a separate OAuth-authenticated service, not OpenAI authentication.

### Connect EVDS MCP and discover series

From this project directory, run:

```bash
evdschat login
```

This opens TCMB's official OAuth authorization page. Enter your EVDS API key
**on that page only**. Login uses PKCE and a state-checked loopback callback on
`127.0.0.1:3039`, with a three-minute timeout. OAuth tokens and client registration
are stored locally in `.evds-mcp/`, excluded from Git with owner-only permissions
on POSIX. They are never sent to OpenAI. Run login again if authorization expires
and automatic token refresh cannot complete. This login flow is intended for a
local dashboard, not a remotely hosted multi-user deployment.

In the assistant panel, describe the indicator, consent to sending the prompt
and public metadata, leave **Automatically discover missing inputs with EVDS MCP**
and **Automatically download, align and calculate** enabled, select the analysis
date range under the search box, and click **Search**. The app researches required inputs, verifies their
metadata, plans alignment/conversion, downloads native observations through
evdspy and calculates locally. There is no approval dialog for individual
searches, model turns or downloads. **Find EVDS series via MCP** remains an
optional discovery-only action.
Explicit dates in your query override the selected date range for that research result.
The search status shows the current step and elapsed time instead of an
indefinite spinner.
OpenAI selects tools and refines its searches; the local app calls TCMB:

`list_categories` → `list_datagroups` → `list_series`

The app checks the actual server schemas and accepts only category IDs,
datagroup codes and series codes returned by preceding discovery calls. It shows
source names, native frequencies, resolved units, metadata origins, and explanations. No MCP
observation requests are allowed in this step. By default, a search allows 32 model
turns and 64 tool calls; a final no-tools turn returns source-verified
candidates with an explicit incomplete-search warning if a limit is reached.
Model API calls are not automatically retried.
Identical MCP requests reuse their responses within one discovery pass.

For longer research sessions, configure `EVDS_MCP_MAX_MODEL_TURNS` (2–128) and
`EVDS_MCP_MAX_TOOL_CALLS` (2–256) locally. More model turns can incur more charges;
these finite budgets prevent runaway loops, not interactive confirmation prompts.

Discovery results remain in the browser session. Only formula inputs chosen from
source-verified metadata are downloaded, separately at native frequency; other
candidates are not fetched. Planning can request further discovery, bounded to
three research/planning passes. Further searches stop if source metadata does
not change, or if the planner reports an engine limitation or a need for user
clarification. Missing facts or unsupported transformations
produce explicit guidance instead of an invented calculation. Any loaded
snapshot remains independent and unchanged.

### Evidence-preserving planning and engine tools

OpenAI receives the relevant original MCP responses (including explanatory text),
source rows, datagroup rows, discovery rationale and the selected requested date
range. Frequency/unit resolution prefers explicit series-row values, then
series-response headers, then datagroup defaults; the origin remains visible.
When MCP leaves unit/frequency blank, the workflow reads `evdspy.get_metadata`
for the verified code directly without downloading observations.
Only allowlisted public metadata is sent to the configured AI provider, with the evidence retained.
Some CPI metadata has no explicit unit field even here. A series name explicitly
identifying an index (including its base, e.g. `Genel Endeks (2003=100)`) is
normalized to `index`, with a distinct metadata origin; monetary units are never
guessed. If the metadata still cannot establish a unit, calculation stops.
Repeated identical evidence is deduplicated, not replaced with a lossy summary.
Oversized planning evidence fails explicitly rather than being silently truncated.

The planner can call four local, read-only tools:

- `inspect_sources`: full source metadata, canonical units/scaling and date bounds.
- `describe_alignment`: alignment rules and complete calendar periods for the
  requested range; these are not observation counts or trading-day estimates.
- `validate_plan`: restricted formula, source provenance, currency dimensions,
  frequency and metadata-coverage checks. Errors go back to OpenAI for revision.
  For stock/GDP ratio requests, targeted request-aware
  checks also reject GDP subtotals and single-quarter denominators when yearly
  GDP is required. Accepted rolling totals must add current GDP and calendar
  lags 1–3 in the denominator. Explicit single-quarter GDP requests remain
  supported. These targeted checks do not certify every economic interpretation.
- `get_series_metadata`: public `get_metadata` metadata for MCP-verified codes;
  results are reused within the request, and observations are never requested.

Each planning pass allows at most eight model turns and twelve executed engine
calls, followed by finalization without tools. Invalid final drafts also return
local validation feedback for correction. Provider/network failures are not
automatically retried. Every accepted final plan is validated locally again.
The engine exposes no filesystem, shell, credential or observation tools to AI.

Plans must disclose source selection/price basis, currency conversion,
stock/flow alignment and material limitations. The preview shows these assumptions
and a compact engine-check history. Static validation does **not** establish
economic appropriateness, and metadata bounds do not prove complete observations;
review the methodology before approving the saved definition.

1. Describe the desired indicator and explicitly consent to sending the prompt
   and public series codes/descriptions to OpenAI.
2. Click **Search**. The automatic workflow returns a locally calculated
   preview and fills the editable name, formula, canonical output unit and
   assumptions. AI does not calculate observations or save approved definitions.
   For an unspecified assets/GDP ratio, it prefers annual nominal GDP,
   December assets and year-end FX, disclosing the stock/flow choices.
   If only quarterly nominal GDP is found, it sums all four quarters into
   calendar-year GDP rather than silently using one quarter. For explicitly
   quarterly output against yearly GDP, it uses a trailing-four-quarter GDP
   total and discloses that rolling annual basis. Multiplying one quarter by
   four is not an annual total; missing quarters are never filled.
   GDP source selection must use total GDP, not `Sektörler Toplamı`/gross value
   added (`GSKD`) or a sector subtotal merely because units and frequency match.
3. Review source definitions, units, aggregations and assumptions. Download
   calculated CSV, aligned-input CSV and native-source ZIP directly from the
   preview. **Validate & preview** recalculates an edited plan explicitly.
   Disabling automatic calculation retains the proposal-only workflow and
   manual previews against the loaded catalog data.
4. Click **Approve & save indicator** to persist the previewed definition locally.
   Plans are saved with their source metadata and aggregation rules.
   **Refresh saved indicator** replays a saved plan over the selected date range
   without another AI request. Legacy/manual definitions without a plan use the
   active loaded snapshot. Ordinary dashboard reruns do not download again.

### Automatic calculation rules

Formulas can use calendar functions at monthly, quarterly or annual targets. Every
`n` counts calendar periods, not rows, and `x` may be any expression:

| Function | Meaning | Output unit |
| --- | --- | --- |
| `lag(x, n)` | value `n` periods earlier (1–120) | unit of `x` |
| `pct_change(x, n)` | `100 * (x / lag(x, n) - 1)` (1–120) | `%` |
| `rolling_mean(x, n)` / `rolling_sum(x, n)` | trailing window of `n` periods (2–120); any missing period leaves the result missing | unit of `x` |
| `rebase(x, "YYYY-MM-DD")` | `100` in the base period | `index` |
| `real(x, cpi, "YYYY-MM-DD")` | `x` in base-period prices; `cpi` must be a verified price index | unit of `x` |

For monthly annual CPI inflation: `pct_change(series("CPI_CODE"), 12)`. A rolling
annual GDP total from quarterly GDP: `rolling_sum(series("GDP_CODE"), 4)`.
The engine fetches the necessary lookback history (and any earlier `rebase`/`real` base period) and clips calculated values
to the requested range. January 2023–December 2025 therefore fetches index levels
from January 2022 and returns only the requested 36 months. Missing historical
months remain missing; no interpolation is used. Native/aligned exports retain
the lookback history. Saved refreshes use the currently selected date range.

Monetary inputs are scaled locally into canonical units before evaluation:
million USD → USD, thousand TL → TRY. Verified USD/EUR/GBP TCMB foreign-exchange
quotes remain TRY per unit of foreign currency. The formula must not repeat these
scaling factors. Currency dimensions are checked for arithmetic and output units;
unknown units and incompatible additions are rejected rather than guessed.

Supported targets are native, monthly, quarterly and annual. Aggregation is
explicit: `none`, `last`, `mean` or `sum`. Lower-frequency observations are never
upsampled or forward-filled. Only complete calendar target periods wholly inside
the requested range are calculated. Unfinished or partially selected periods
are excluded before source-completeness checks, not reported as missing-data
failures. Regular monthly/quarterly sums and means
require all constituent periods with nonmissing values. End-period stocks
require the terminal month/quarter, not an earlier substitute. Daily/weekly
end-period values use the last nonmissing observation within seven calendar days of the target
period end; this conservative freshness rule is not an inferred trading calendar.
Trailing blank daily/weekly rows are ignored for `last`, not filled.
Daily/weekly means require the returned observations to be nonmissing; holidays
are not fabricated. Daily/weekly sums and summing FX levels are unsupported.

Each successful calculation creates a unique directory under
`data/indicator_runs/` with native source CSVs, `aligned_inputs.csv`,
`indicator.csv` and `definition.json` containing the plan, requested range,
retrieval timestamp and warnings. Writes are staged before publishing a complete
run. Failed requests preserve previous successful outputs and show an explicit
error; partial exports are not published, and entirely unavailable calculations
cannot be saved. Automatic research runs also include `research.json` with the
public evidence and discovery rationale, shown in the preview and included in
the source ZIP. Assumptions and engine-check history persist with the saved plan;
older definitions without these fields remain readable.
Saved replay uses the approved source-unit metadata and rules, with fresh
observations including revisions.

Manual example:

```text
series("TP.KKO2.IS.INVE") - series("TP.KKO2.IS.CONS")
```

Supported syntax is numbers, parentheses, `series("CODE")`, `+ - * /` and the calendar
functions above (which need a plan with a monthly, quarterly or annual target).
Only supplied catalog series are allowed, and previews require loaded source
observations. Formulas use a restricted
AST evaluator, never Python `eval`; arbitrary code, attributes, indexing, powers,
other functions, and references to other derived indicators are rejected.
Calculations align by normalized observation period and do not fill missing
values. Zero denominators and numeric overflow become unavailable observations
with explicit warnings. An entirely unavailable preview cannot be saved.
Manual definitions without a calculation plan evaluate against the loaded catalog without
resampling; their output units remain user-reviewed labels. Automatic plans use
the verified-unit and alignment rules above. Editing a plan's formula must retain
its selected input set; request a new AI plan to change sources or frequency.

Definitions are stored transactionally in `data/indicators.sqlite3`, excluded
from Git. Duplicate names are rejected rather than silently overwritten;
change the name to save a revised definition.

OpenAI requests are explicit and may incur charges. No source observations,
source code, private files, credentials, or unrelated chat history are included in
model input. Within-request MCP/tool results and local validation feedback are
included so the AI can reconsider its decisions. Opaque encrypted reasoning state
is passed back to the provider for stateless tool-loop continuity; it is not shown
or persisted as research evidence. The API key is used only for authentication. `store=False` disables
Responses API storage, but does not override OpenAI's applicable retention policy.
There are no automatic retries. Provider failures are shown without raw API
error bodies or credentials, and the manual editor remains available.
Rejected proposals report the specific local validation reason; missing-data
guidance is retained across dashboard reruns and does not replace editor text.

## Follow-up questions

Every automatic result has a follow-up box and suggestions such as **In USD**,
**Quarterly**, **Inflation-adjusted**, **Year-on-year change** and **Last 5 years**.
A follow-up revises the current result in place:

1. The planner receives the original question, the current formula, plan and
   assumptions, and the follow-up, and re-plans using the result's **already verified
   sources** — no new MCP discovery, so it is fast and cheap.
2. If the follow-up needs a series that is not yet verified (an exchange rate for a
   currency change, a CPI index for real values), the planner names it and the app
   searches EVDS, starting from the existing sources.
3. The revised plan passes the same local engine checks and is calculated locally.

A failed or incomplete follow-up leaves the current result unchanged. The thread is
shown above the follow-up box and stored in `research.json` and the reports. A new
search starts a new thread.

## Saved indicators

Saved indicators appear as compact rows showing their latest value. Each row
reloads its most recent matching run from `data/indicator_runs/` without
downloading; **Recalculate** fetches fresh observations (including revisions) for
the selected date range without another AI request. The ⋮ menu edits (name, formula,
unit, description — a plan's formula must keep its sources) or deletes a definition.
**Refresh all**, **Export** (definitions only: formulas, units and verified source plans,
no observations or keys) and **Import** (validated before writing; existing names are
skipped, never overwritten) sit in the section header.

## Compare indicators

**Compare indicators** puts up to six saved indicators (and the current result) on one
chart. **Values** shows original units (at most two different units, on two axes);
**Indexed** sets every indicator to 100 at their first common period. Indicators whose
base value is zero or negative are left out of an indexed view, with a note. Mixed
frequencies are joined on period dates without filling values. The comparison can be
downloaded as CSV.

## Reports and downloads

Every calculated result's **Download** menu offers:

- **Methodology report** — one printable HTML page with the question and follow-ups,
  latest value, formula, sources and units, assumptions, checks and all values. Print
  it to PDF from the browser.
- **Excel workbook** — indicator values, methodology, sources, aligned inputs and one
  sheet per native source series.
- **Methodology (Markdown)**, indicator CSV, aligned-inputs CSV, and a ZIP of native
  source observations with `definition.json`/`research.json`.

Files are generated only when clicked. Every chart also has a **Save as PNG** button.

## Manual update

```bash
# Example: manufacturing capacity utilization (total & investment goods)
evdschat update --series TP.KKO2.IS.TOP TP.KKO2.IS.INVE --start 2010-01-01
evdschat update --series TP.KKO2.IS.TOP --start 2020-01-01 --end 2025-12-31 --output data
# Older form, still supported:
evdschat --series TP.KKO2.IS.TOP --start 2020-01-01
```

The default output folder is `data/` inside the settings folder.

Dates use `YYYY-MM-DD`; the default end is today. Every invocation fetches the
full requested range without cached results, incorporating historical revisions.
Successful runs replace two UTF-8 CSV files in the output directory:

- `evds_data.csv`: the evdspy response, retaining its periods and all columns.
- `evds_summary.csv`: code, description, observation count, latest and previous
  non-missing periods/values, and absolute change.

The summary is also printed to the terminal. Missing observations are not filled.
The previous observation may precede the immediately previous calendar period;
both dates are reported. With only one observation, previous value and change
remain blank. Negative net positions are preserved, and percentage changes are
intentionally omitted because they can mislead for negative or zero balances.
Monthly summary dates represent the **start of the observation month**, not the
release date or the measurement day. Raw periods remain unchanged.

Invalid dates, failed/empty responses, missing series, invalid values and series
without numeric observations fail explicitly with a nonzero exit status.
Response validation happens before replacing existing exports.
Exports are local snapshots, not an incremental database or scheduled job.

## Python usage

Use `evdschat.calc(...)` to evaluate the exact same formula syntax directly from Python — no AI key required, only `EVDS_API_KEY`. It automatically reads `.env`, fetches EVDS metadata, computes calendar lookback windows, aligns frequencies, scales units, and evaluates locally.

**Formula string or multi-line block** (supports `#` comments and `_`-prefixed helper variables):

```python
import evdschat

# Single expression — seasonally adjusted manufacturing capacity utilization
res = evdschat.calc('sa(series("TP.KKO2.IS.TOP"))', start="2020-01-01")
print(res.df.tail())

# Multi-line block -> period-indexed DataFrame with one column per output
# Mixing quarterly tourism with monthly KKO aligns to quarterly using explicit agg="mean"
res = evdschat.calc(
    """
    # Reusable private helpers (omitted from output columns)
    _de_tourists = series("TP.TURIZMYZSY.GK378331476")         # Quarterly: Germany tourist arrivals
    _kko_total   = series("TP.KKO2.IS.TOP", agg="mean")        # Monthly -> quarterly mean
    de_yoy       = pct_change(_de_tourists, 4)                 # 4-quarter YoY %
    kko_sa       = sa(_kko_total)                              # seasonally adjusted (TRAMO/SEATS)
    inv_cons_gap = series("TP.KKO2.IS.INVE", agg="mean") - series("TP.KKO2.IS.CONS", agg="mean")
    """,
    start="2020-01-01",
    end="2025-12-31",
)
print(res["kko_sa"].tail())
```

**Composable Python helpers** (lazy expressions that compile to the same safe AST formula):

```python
from evdschat import calc, pct_change, rolling_mean, sa, series

fr_sa_qoq = pct_change(sa(series("TP.TURIZMYZSY.GK378331474")), 1)  # Quarterly: France tourists SA QoQ %
auto_4q   = rolling_mean(series("TP.KKO2.IS.29", agg="mean"), 4)    # Monthly -> quarterly via agg="mean"
res = calc({"France SA QoQ": fr_sa_qoq, "Auto 4Q Avg": auto_4q}, start="2020-01-01")
```

All formula helpers are exported at the top level: `series`, `lag`, `pct_change`, `rolling_mean`, `rolling_sum`, `rebase`, `real`, `sa`, and `trend`. Pass `data=df` to `calc(...)` to evaluate against a local DataFrame offline.

**Frequency & per-series aggregation (`agg=`):** When all inputs share the same native frequency, no `frequency` or `agg` parameter is needed. When downsampling to a coarser target (e.g. monthly → annual), specify `agg="sum"`, `"mean"`, or `"last"` explicitly per series (or via `calc(..., aggregation=...)`) — `calc(...)` never silently guesses stock vs. flow aggregation:

```python
res = evdschat.calc(
    """
    annual_tourists = series("TP.TURIZMYZSY.GK378331476", agg="sum")  # flow -> sum
    annual_kko      = series("TP.KKO2.IS.TOP", agg="mean")            # rate -> mean
    """,
    frequency="annual",
    start="2020-01-01",
    end="2025-12-31",
)
```

**Natural-language research from Python** (requires AI key + TCMB MCP login):

```python
import evdschat

outcome = evdschat.ask("Annual consumer price inflation", start="2020-01-01")
print(outcome.proposal.formula)          # reuse later in evdschat.calc(...)
print(outcome.calculation.output_frame())
```

**Low-level CSV export / raw EVDS helpers:**

```python
from datetime import date
from evdschat import paths
from evdschat.evds import update

paths.load_env()  # reads <settings folder>/.env
summary = update(
    date(2020, 1, 1),
    date.today(),
    paths.data_dir(),
    codes=("TP.KKO2.IS.TOP", "TP.KKO2.IS.INVE"),
)
```

For separate steps, use `fetch_series`, `normalize_series`, then
`summarize_series` from `evdschat.evds`.

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests use synthetic responses and mock network retrieval; no API key is needed.
AI/MCP tests mock external requests and cover consent, payloads, invalid
proposals, code provenance, search budgets, callback state, token permissions
and formula persistence. Real EVDS updates and AI requests require locally
configured keys for their respective services; live MCP discovery additionally
requires the local OAuth login.
