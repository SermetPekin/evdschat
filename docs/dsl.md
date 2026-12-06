# Python Formula DSL & API

EVDSChat exposes its safe local formula engine directly to Python through **`evdschat.calc(...)`**, composable lazy expression builders, and **`evdschat.ask(...)`**.

:::{note}
**Zero AI key required for `evdschat.calc(...)` and the dashboard Formula Playground.**
Only `EVDS_API_KEY` is needed (automatically loaded from `.env` via `paths.load_env()`). Pass `data=df` to evaluate formulas completely offline against a local pandas DataFrame, or click **`Formula playground`** in `evdschat app` to run the exact same syntax interactively with live charts and CSV/Excel export (see {doc}`dashboard`).
:::

## Three Ways to Write Formulas

### 1. Single Formula String

```python
import evdschat

# Seasonally adjusted manufacturing capacity utilization (TRAMO/SEATS via demetrapy)
res = evdschat.calc('sa(series("TP.KKO2.IS.TOP"))', start="2020-01-01")
print(res.df.tail())
```

### 2. Multi-Line Formula Block

Multi-line blocks are parsed strictly via Python's `ast` (never `eval`). They support `#` comments, blank lines, variable reuse across lines, and `_`-prefixed private helpers (omitted from the returned output columns):

```python
import evdschat

res = evdschat.calc(
    """
    # Private helpers (not included in output columns)
    _de_tourists = series("TP.TURIZMYZSY.GK378331476")         # Quarterly: Germany tourist arrivals
    _kko_total   = series("TP.KKO2.IS.TOP", agg="mean")        # Monthly -> quarterly mean

    # Output columns (aligned at quarterly frequency)
    de_yoy       = pct_change(_de_tourists, 4)
    kko_sa       = sa(_kko_total)
    inv_cons_gap = series("TP.KKO2.IS.INVE", agg="mean") - series("TP.KKO2.IS.CONS", agg="mean")
    """,
    start="2020-01-01",
    end="2025-12-31",
)

print(res.df.tail())     # period-indexed DataFrame
print(res["kko_sa"])     # single output Series
res.to_csv("macro.csv")  # UTF-8 CSV export
```

### 3. Composable Python Builders

All formula primitives are available as top-level Python functions that return lazy `Expr` objects — giving full IDE autocomplete, operator precedence, and Python variable reuse while compiling to the exact same restricted AST:

```python
from evdschat import calc, pct_change, rolling_mean, sa, series

fr_sa_qoq = pct_change(sa(series("TP.TURIZMYZSY.GK378331474")), 1)  # Quarterly: France tourists SA QoQ %
auto_4q   = rolling_mean(series("TP.KKO2.IS.29", agg="mean"), 4)    # Monthly -> quarterly via agg="mean"

res = calc(
    {"France SA QoQ": fr_sa_qoq, "Auto 4Q Avg": auto_4q},
    start="2020-01-01",
)
```

---

## Frequency & Per-Series Aggregation (`agg=`)

EVDSChat follows strict best-practice rules so stock and flow series are never silently mangled:

1. **Automatic native frequency**: EVDSChat queries `evdspy.get_metadata(code)` for every referenced code to discover its native frequency (`GÜNLÜK`, `HAFTALIK`, `AYLIK`, `ÜÇ AYLIK`, `YILLIK`).
2. **Finest common target**: When `frequency` is omitted, `calc(...)` picks the finest common frequency across all inputs without upsampling. If all inputs already match that frequency, **no `agg` is required**.
3. **Explicit aggregation required on downsampling**: When downsampling a finer series to a coarser target (e.g., `monthly` → `annual`), you **must** state the rule explicitly via `series("CODE", agg="sum" | "mean" | "last")` or `calc(..., aggregation=...)`. EVDSChat never silently defaults to `"last"` when downsampling.
4. **Domain guards**:
   - Upsampling (e.g. quarterly → monthly) is always rejected.
   - `agg="sum"` is rejected for daily/weekly series and for FX quote series (`TP.DK.(USD|EUR|GBP).(A|S).YTL`).
   - Conflicting `agg` rules for the same series code raise a `ValueError`.

```python
import evdschat

res = evdschat.calc(
    """
    annual_tourists = series("TP.TURIZMYZSY.GK378331476", agg="sum")  # flow -> sum
    annual_kko      = series("TP.KKO2.IS.TOP", agg="mean")            # rate -> mean
    """,
    frequency="annual",
    start="2020-01-01",
    end="2025-12-31",
)
print(res.aggregations)
# {'TP.TURIZMYZSY.GK378331476': 'sum', 'TP.KKO2.IS.TOP': 'mean'}
```

---

## Formula Function Reference

Every `n` counts **calendar periods**, never row offsets. Missing periods are never interpolated or forward-filled.

| Function | Arguments | Meaning | Lookback fetched |
| --- | --- | --- | --- |
| `series(code, agg=...)` | EVDS ticker, optional `agg` | Verified EVDS series level | — |
| `lag(x, n)` | `n` in `1..120` | Value `n` calendar periods earlier | `n` periods |
| `pct_change(x, n)` | `n` in `1..120` | `100 * (x / lag(x, n) - 1)` | `n` periods |
| `rolling_mean(x, n)` | `n` in `2..120` | Trailing `n`-period mean (complete windows only) | `n - 1` periods |
| `rolling_sum(x, n)` | `n` in `2..120` | Trailing `n`-period sum (complete windows only) | `n - 1` periods |
| `rebase(x, "YYYY-MM-DD")` | base date | Sets `x` to `100` in the base period | back to base date |
| `real(x, cpi, "YYYY-MM-DD")` | price index, base date | Deflates `x` into base-period prices | back to base date |
| `sa(x[, "x13"])` | optional `"tramoseats"` / `"x13"` | Seasonally adjusted series (`demetrapy`) | ≥ 3 years |
| `trend(x[, "x13"])` | optional `"tramoseats"` / `"x13"` | Trend-cycle component (`demetrapy`) | ≥ 3 years |

Arithmetic operators supported: `+`, `-`, `*`, `/`, unary `+`/`-`, and parentheses.

---

## `CalcResult` Reference

`evdschat.calc(...)` returns a `CalcResult` dataclass:

| Attribute / Method | Type | Description |
| --- | --- | --- |
| `.df` / `.frame` | `pd.DataFrame` | Period-indexed DataFrame with one column per output series |
| `.values` | `pd.Series` | First (or sole) calculated series |
| `.series` | `dict[str, pd.Series]` | Mapping of output name → `pd.Series` |
| `res[name]` | `pd.Series` | Shortcut to access column `name` |
| `.formulas` | `dict[str, str]` | Canonical AST formula string per output |
| `.frequency` | `str \| None` | Target frequency used (`monthly`, `quarterly`, `annual`, …) |
| `.aggregations` | `dict[str, str]` | Aggregation rule applied to each source series |
| `.units` | `dict[str, str]` | Canonical (or unscaled source) unit per source series |
| `.warnings` | `list[str]` | Explicit notices (incomplete periods, division by zero, unscaled units) |
| `.aligned` | `pd.DataFrame` | Aligned input series prior to formula evaluation |
| `.raw` | `dict[str, pd.DataFrame]` | Raw `evdspy` responses per series code |
| `.metadata` | `dict[str, dict[str, str]]` | Public EVDS metadata returned by `evdspy.get_metadata` |
| `.to_csv(path)` | `Path` | Export `.frame` to UTF-8 CSV with ISO dates |

## Offline Evaluation (`data=df`)

Already have a DataFrame? Pass `data=df` to run the exact same AST engine without touching the network:

```python
import pandas as pd
from evdschat import calc, pct_change, series

df = pd.DataFrame({
    "period": pd.date_range("2023-01-01", "2024-03-01", freq="MS"),
    "TP.KKO2.IS.TOP": [75.0 + 0.2 * i for i in range(15)],
})

res = calc(pct_change(series("TP.KKO2.IS.TOP"), 12), data=df, frequency="monthly")
```

## Natural-Language Research from Python (`evdschat.ask`)

When you don't know the EVDS series code yet, `evdschat.ask(...)` runs the full TCMB MCP discovery + AI planning + local calculation workflow from Python:

```python
import evdschat

outcome = evdschat.ask("Seasonally adjusted manufacturing capacity utilization", start="2020-01-01")
print(outcome.proposal.formula)          # copy into evdschat.calc(...) for zero-AI scripts
print(outcome.calculation.output_frame().tail())
```
