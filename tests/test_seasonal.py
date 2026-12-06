import unittest
from datetime import date
from unittest.mock import patch

import numpy as np
import pandas as pd

from evdschat import seasonal
from evdschat.calculation import validate_calculation
from evdschat.indicators import CalculationPlan, Indicator, SeriesInput, evaluate_formula, formula_lookback, validate_formula

JAVA = seasonal.unavailable_reason() is None


def monthly(n: int, start: str = "2015-01-01") -> pd.Series:
    index = pd.date_range(start, periods=n, freq="MS", name="period")
    months = np.arange(n)
    values = 100 + 0.5 * months + 10 * np.sin(2 * np.pi * months / 12) + np.random.default_rng(1).normal(0, 0.5, n)
    return pd.Series(values, index=index)


class SpanTests(unittest.TestCase):
    def test_latest_gap_free_span_and_minimum_length(self):
        values = monthly(60)
        values.iloc[10] = np.nan
        span, excluded = seasonal._span(values, "monthly")
        self.assertEqual(span.index[0], pd.Timestamp("2015-12-01"))
        self.assertEqual(excluded, pd.Timestamp("2015-12-01"))
        self.assertEqual(span.index.freqstr, "MS")
        with self.assertRaisesRegex(seasonal.SeasonalError, "at least 3 years"):
            seasonal._span(monthly(35), "monthly")
        with self.assertRaisesRegex(seasonal.SeasonalError, "monthly or quarterly"):
            seasonal._span(monthly(60), "annual")

    def test_absent_rows_count_as_gaps(self):
        values = monthly(60).drop(pd.Timestamp("2015-06-01"))
        span, excluded = seasonal._span(values, "monthly")
        self.assertEqual(excluded, pd.Timestamp("2015-07-01"))
        self.assertEqual(len(span), 54)
        late_gap = monthly(60).drop(pd.Timestamp("2019-06-01"))
        with self.assertRaisesRegex(seasonal.SeasonalError, "only 6 are available"):
            seasonal._span(late_gap, "monthly")


class FormulaTests(unittest.TestCase):
    def test_syntax_lookback_and_frequency_rules(self):
        validate_formula('pct_change(sa(series("TP.X")), 1)', {"TP.X"})
        validate_formula('trend(series("TP.X"), "x13")', {"TP.X"})
        for bad in ('sa(series("TP.X"), "arima")', 'sa(series("TP.X"), "x13", 1)', 'trend()'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_formula(bad, {"TP.X"})
        self.assertEqual(formula_lookback('pct_change(sa(series("TP.X")), 12)', {"TP.X"}), 48)
        source = SeriesInput("TP.X", "Production index", "YILLIK", "index", "none")
        with self.assertRaisesRegex(ValueError, "monthly or quarterly"):
            validate_calculation(Indicator("X", 'sa(series("TP.X"))', "index", "x", CalculationPlan("annual", (source,))))

    def test_unavailable_engine_is_reported_before_calculating(self):
        source = SeriesInput("TP.X", "Production index", "AYLIK", "index", "none")
        indicator = Indicator("X", 'sa(series("TP.X"))', "index", "x", CalculationPlan("monthly", (source,)))
        with patch("evdschat.seasonal.unavailable_reason", return_value="Java: missing."):
            with self.assertRaisesRegex(ValueError, "Java: missing"):
                validate_calculation(indicator)


@unittest.skipUnless(JAVA, "demetrapy/Java not available")
class JDemetraTests(unittest.TestCase):
    def test_sa_removes_seasonality_and_reports_diagnostics(self):
        values = monthly(96)
        result = seasonal.decompose(values, "monthly")
        self.assertEqual((result.method, result.specification), ("TRAMO/SEATS", "RSAfull"))
        self.assertTrue(result.arima.startswith("ARIMA("))
        sa = result.components["seasonally_adjusted"]
        self.assertLess(sa.diff().std(), values.diff().std() / 2)
        self.assertEqual(len(result.components), 96)

    def test_formula_keeps_unadjusted_periods_missing(self):
        values = monthly(72)
        data = pd.DataFrame({"period": values.index, "TP.X": values.to_numpy()})
        data.loc[3, "TP.X"] = np.nan
        adjusted, warnings = evaluate_formula('sa(series("TP.X"))', data, frequency="monthly")
        self.assertTrue(adjusted.iloc[:4].isna().all())
        self.assertTrue(adjusted.iloc[4:].notna().all())
        self.assertTrue(any("latest gap-free span" in warning for warning in warnings))
        self.assertTrue(any("Kurban" in warning for warning in warnings))
        x13, _ = evaluate_formula('trend(series("TP.X"), "x13")', data, frequency="monthly")
        self.assertTrue(x13.iloc[4:].notna().all())

    def test_quarterly_series(self):
        index = pd.date_range("2010-01-01", periods=48, freq="QS-JAN")
        quarters = np.arange(48)
        noise = np.random.default_rng(2).normal(0, 1.0, 48)
        values = pd.Series(200 + quarters + 8 * np.cos(np.pi * quarters / 2) + noise, index=index)
        result = seasonal.decompose(values, "quarterly", "x13")
        self.assertEqual(result.method, "X13")
        self.assertEqual(len(result.components), 48)

    def test_turkish_bayram_calendar_removes_moving_holiday_shocks(self):
        from evdschat.turkish_calendar import turkish_calendar_pool
        index = pd.date_range("2015-01-01", periods=96, freq="MS")
        pool = turkish_calendar_pool(index[0], index[-1], "monthly").reindex(index)
        steps = np.arange(96)
        series = pd.Series(
            100 + 0.4 * steps + 8 * np.sin(2 * np.pi * steps / 12)
            - 4.0 * pool["tr_ramazan"] - 5.0 * pool["tr_kurban"]
            + np.random.default_rng(42).normal(0, 0.3, 96),
            index=index,
        )
        tr_result = seasonal.decompose(series, "monthly", "tramoseats", turkish_calendar=True)
        default_result = seasonal.decompose(series, "monthly", "tramoseats", turkish_calendar=False)
        self.assertTrue(tr_result.turkish_calendar)
        self.assertFalse(default_result.turkish_calendar)
        self.assertLess(
            tr_result.components["seasonally_adjusted"].diff().std(),
            default_result.components["seasonally_adjusted"].diff().std() / 3,
        )


if __name__ == "__main__":
    unittest.main()
