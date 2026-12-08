---
html_theme.sidebar_secondary.remove: true
---

<div class="evds-hero">
  <span class="evds-hero-eyebrow">CBRT EVDS · Local Calculation Engine · Python DSL</span>
  <h1>EVDS<span class="evds-hero-accent">Chat</span></h1>
  <p>
    Ask about the Turkish economy in plain language — or write concise, reproducible formulas in Python.
    EVDSChat discovers verified CBRT EVDS series through TCMB's official MCP server, plans alignment and currency
    conversion with your chosen AI provider, then downloads observations via <strong>evdspy</strong> and calculates
    everything <strong>locally</strong> (including JDemetra+ seasonal adjustment powered by <strong>demetrapy</strong>).
  </p>
  <div class="evds-pill-row">
    <span class="evds-pill">Search-first Dashboard</span>
    <span class="evds-pill">Research Notebook</span>
    <span class="evds-pill">Free Formula Playground</span>
    <span class="evds-pill">Zero-AI Python DSL</span>
    <span class="evds-pill">Powered by evdspy &amp; demetrapy</span>
    <span class="evds-pill">OpenAI · Gemini · Claude · Mistral</span>
  </div>
</div>

<div class="evds-shot">
  <img src="_static/ui-home.svg" alt="EVDSChat search-first dashboard home screen">
</div>
<p class="evds-shot-caption">Search-first Streamlit dashboard — ask any macroeconomic question or open the local formula editor.</p>

## Why EVDSChat?

::::{grid} 1 2 2 2
:gutter: 3

:::{grid-item-card} Search Dashboard, Notebook & Formula Playground
:link: dashboard
:link-type: doc

Ask in plain Turkish or English, refine results in place, open the front-and-center **Formula Playground**, or switch to the Jupyter-style **Research Notebook** (`evdschat notebook`) to chain sequential AI Question, Formula, Note, and Saved-indicator cells and export clean `.ipynb` notebooks.
:::

:::{grid-item-card} Python Formula DSL (`evdschat.calc`)
:link: dsl
:link-type: doc

Run the exact same safe AST formula syntax directly in Python scripts and notebooks — **no AI key required**.
Write single expressions, multi-line blocks with `#` comments, or composable Python builders (`series`, `lag`, `pct_change`, `sa`, `trend`).
:::

:::{grid-item-card} Official JDemetra+ Seasonal Adjustment
:link: seasonal
:link-type: doc

Powered under the hood by **[demetrapy](https://github.com/SermetPekin/demetrapy)** (`TRAMO/SEATS` and `X-13`) with
built-in Turkish working-day, national-holiday, and Ramazan/Kurban Bayramı moving-holiday calendar regressors.
:::

:::{grid-item-card} Powered by `evdspy` & Local Guarantees
:link: ecosystem
:link-type: doc

Every observation and metadata query runs through **[evdspy](https://github.com/SermetPekin/evdspy)** (`evdspy>=2.4.1`).
Observations and API keys never leave your machine; missing periods are never fabricated or interpolated.
:::

::::

## Quick Taste

::::{tab-set}

:::{tab-item} Launch the Dashboard
```bash
pipx install evdschat
evdschat app
```
Opens the local dashboard at `http://127.0.0.1:8501` and walks you through connecting your EVDS API key, AI provider, and TCMB series catalog.
:::

:::{tab-item} Python Formula Block (No AI Key)
```python
import evdschat

res = evdschat.calc(
    """
    _de_tourists = series("TP.TURIZMYZSY.GK378331476")   # Quarterly: Germany tourist arrivals
    _kko_total   = series("TP.KKO2.IS.TOP", agg="mean")  # Monthly -> quarterly mean
    de_yoy       = pct_change(_de_tourists, 4)           # 4-quarter YoY %
    kko_sa       = sa(_kko_total)                        # TRAMO/SEATS via demetrapy
    """,
    start="2020-01-01",
    end="2025-12-31",
)
print(res.df.tail())
```
:::

:::{tab-item} Python Builders
```python
from evdschat import calc, pct_change, rolling_mean, sa, series

fr_sa_qoq = pct_change(sa(series("TP.TURIZMYZSY.GK378331474")), 1)
auto_4q   = rolling_mean(series("TP.KKO2.IS.29", agg="mean"), 4)
res = calc({"France SA QoQ": fr_sa_qoq, "Auto 4Q Avg": auto_4q}, start="2020-01-01")
```
:::

:::{tab-item} Natural Language in Python
```python
import evdschat

outcome = evdschat.ask("Annual consumer price inflation", start="2020-01-01")
print(outcome.proposal.formula)
print(outcome.calculation.output_frame().tail())
```
:::

::::

## Live Result Preview

<div class="evds-shot">
  <img src="_static/ui-result.svg" alt="EVDSChat calculated indicator card with seasonal adjustment overlay">
</div>
<p class="evds-shot-caption">Every answer card shows verified EVDS sources, KPI deltas, interactive charts (with raw vs. seasonally adjusted overlay), diagnostics, and one-click exports.</p>

```{toctree}
:maxdepth: 2
:hidden:
:caption: Getting Started

quickstart
dashboard
```

```{toctree}
:maxdepth: 2
:hidden:
:caption: Python & Analysis

dsl
seasonal
cli
```

```{toctree}
:maxdepth: 2
:hidden:
:caption: Architecture & Trust

ecosystem
security
```
