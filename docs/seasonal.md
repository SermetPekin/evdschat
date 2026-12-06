# Seasonal Adjustment (`demetrapy`)

EVDSChat performs official-grade **JDemetra+** seasonal adjustment **100% locally** using the **[demetrapy](https://github.com/SermetPekin/demetrapy)** package (`demetrapy>=0.3.13`), supporting both **TRAMO/SEATS** (default) and **X-13ARIMA-SEATS**.

## Turkish Moving-Holiday Calendar Regressors

Standard international seasonal adjustment misses Turkey's lunar-calendar moving holidays, whose dates shift by ~11 days every year and distort monthly/quarterly economic data (industrial production, tourism arrivals, retail sales, capacity utilization).

EVDSChat's `turkish_calendar.py` automatically builds and passes custom Turkish regressors to `demetrapy`:

- **Working-day / trading-day contrasts** (leap-year and weekday composition)
- **Fixed Turkish national holidays** (Jan 1, Apr 23, May 1, May 19, Jul 15, Aug 30, Oct 29)
- **Ramazan Bayramı (Eid al-Fitr)** and **Kurban Bayramı (Eid al-Adha)** moving-holiday regressors

In the dashboard's **Seasonality** tab, you can toggle the Turkish Bayram calendar on or off and compare diagnostics immediately.

## Using Seasonal Adjustment

::::{tab-set}

:::{tab-item} Natural Language (Dashboard or `ask`)
Ask directly in English or Turkish:

- *"Get monthly industrial production index and seasonally adjust it with TRAMO/SEATS"*
- *"Seasonally adjust manufacturing capacity utilization using X13"*
- *"Sanayi üretimini mevsimsellikten arındır ve ham seri ile aynı grafikte göster"*

EVDSChat automatically selects an **unadjusted** series, wraps it in `sa(...)` (never double-adjusting an already-adjusted series), overlays the raw unadjusted curve on the chart, and exposes full JDemetra+ diagnostics in the **Seasonality** tab.
:::

:::{tab-item} Python DSL (`evdschat.calc`)
```python
from evdschat import calc, pct_change, sa, series, trend

# TRAMO/SEATS (default) and X-13 on monthly capacity utilization
res = calc(
    """
    kko_sa    = sa(series("TP.KKO2.IS.TOP"))
    kko_trend = trend(series("TP.KKO2.IS.TOP"))
    kko_x13   = sa(series("TP.KKO2.IS.TOP"), "x13")
    kko_mom   = pct_change(sa(series("TP.KKO2.IS.TOP")), 1)
    """,
    start="2020-01-01",
    end="2025-12-31",
)
print(res.df.tail())
```
:::

::::

## Requirements & Rules

- **Target frequency**: `sa()` and `trend()` require a **monthly** or **quarterly** target frequency (annual series have no seasonality).
- **Minimum history**: At least **3 years (36 monthly / 12 quarterly)** of gap-free observations; EVDSChat automatically extends the `evdspy` fetch window backwards to supply enough history before clipping the output to your requested range.
- **Java runtime**: `demetrapy` runs JDemetra+ through JPype and requires a local JDK/JRE (auto-detected by EVDSChat). Verify readiness with:
  ```bash
  evdschat status
  ```
  Look for `Seasonal adj.   : ready (demetrapy + Java)`.
- **No double adjustment**: If you request a seasonally adjusted series generally and EVDS publishes an official SA version, the AI planner may use it directly — and local engine checks strictly block wrapping an already-adjusted series inside `sa()`.
