import tempfile
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path

import pandas as pd

from evdschat.indicators import (
    formula_lookback,
    CalculationPlan, Indicator, SeriesInput, evaluate_formula, load_indicators, save_indicator, validate_formula,
)


SERIES = {
    "TP.FDVY01": "A.Varlıklar-Düzey",
    "TP.FDVY12": "B.Yükümlülükler-Düzey",
    "TP.FDVY37": "C.Net Döviz Pozisyonu-Düzey",
    "TP.FDVY38": "D.Kısa Vadeli Varlıklar-Düzey",
    "TP.FDVY39": "E.Kısa Vadeli Yükümlülükler-Düzey",
    "TP.FDVY40": "F.Kısa Vadeli Net Döviz Pozisyonu-Düzey",
}


class IndicatorTests(unittest.TestCase):
    def test_calendar_lag_uses_same_month_last_year_not_the_previous_twelve_rows(self):
        data = pd.DataFrame({
            "period": pd.to_datetime(["2024-02-01", "2023-01-01", "2024-01-01"]),
            "TP.CPI": [160.0, 100.0, 150.0],
        })
        values, _ = evaluate_formula(
            '100 * (series("TP.CPI") / lag(series("TP.CPI"), 12) - 1)', data, frequency="monthly",
        )
        self.assertEqual(values.loc[pd.Timestamp("2024-01-01")], 50)
        self.assertTrue(pd.isna(values.loc[pd.Timestamp("2024-02-01")]))
        with self.assertRaisesRegex(ValueError, "explicit monthly"):
            evaluate_formula('lag(series("TP.CPI"), 12)', data)
        for expression in (
            'lag(series("TP.CPI"), 0)', 'lag(series("TP.CPI"), 121)',
            'lag(series("TP.CPI"), True)', 'lag(series("TP.CPI"), 1.5)',
            'lag(1, 1)', 'rolling_mean(series("TP.CPI"), 1)', 'rebase(series("TP.CPI"), "2024-13-01")',
            'pct_change(series("TP.CPI"), n=1)', 'real(series("TP.CPI"), "2024-01-01")', 'exp(series("TP.CPI"))',
        ):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                validate_formula(expression, {"TP.CPI"})

    def test_calendar_functions_never_fill_gaps_or_partial_windows(self):
        data = pd.DataFrame({
            "period": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-04-01", "2024-05-01", "2024-06-01"]),
            "TP.X": [100.0, 110.0, 121.0, None, 150.0],
            "TP.CPI": [100.0, 125.0, 150.0, 160.0, 200.0],
        })
        def at(values, month):
            return values.loc[pd.Timestamp(f"2024-{month:02d}-01")]

        change, _ = evaluate_formula('pct_change(series("TP.X"), 1)', data, frequency="monthly")
        self.assertAlmostEqual(at(change, 2), 10)
        self.assertTrue(pd.isna(at(change, 4)))  # March is absent, not bridged to February
        rolling, _ = evaluate_formula('rolling_sum(series("TP.X"), 2)', data, frequency="monthly")
        self.assertEqual(at(rolling, 2), 210)
        self.assertTrue(pd.isna(at(rolling, 1)) and pd.isna(at(rolling, 4)) and pd.isna(at(rolling, 6)))
        rebased, _ = evaluate_formula('rebase(series("TP.X"), "2024-02-15")', data, frequency="monthly")
        self.assertAlmostEqual(at(rebased, 4), 110)
        real, _ = evaluate_formula('real(series("TP.X"), series("TP.CPI"), "2024-01-01")', data, frequency="monthly")
        self.assertAlmostEqual(at(real, 2), 88)
        with self.assertRaisesRegex(ValueError, "base period"):
            evaluate_formula('rebase(series("TP.X"), "2024-05-01")', data, frequency="monthly")
        self.assertEqual(formula_lookback('pct_change(rolling_mean(series("TP.X"), 3), 12)', {"TP.X"}), 14)
        self.assertEqual(formula_lookback('lag(lag(series("TP.X"), 1), 1)', {"TP.X"}), 2)

    def test_arithmetic_aligns_periods_and_reports_zero_denominator(self):
        data = pd.DataFrame(
            {
                "period": pd.to_datetime(["2025-03-01", "2025-01-01", "2025-02-01"]),
                "TP.FDVY38": [-10.0, 20.0, None],
                "TP.FDVY39": [0.0, 10.0, 5.0],
            }
        )
        values, warnings = evaluate_formula(
            '100 * series("TP.FDVY38") / series("TP.FDVY39")', data
        )
        self.assertEqual(values.iloc[0], 200.0)
        self.assertTrue(values.iloc[1:].isna().all())
        self.assertEqual(list(values.index.month), [1, 2, 3])
        self.assertEqual(warnings, ["Division by zero: 1 observation(s) are unavailable."])

    def test_unary_parentheses_negative_and_zero_values(self):
        data = pd.DataFrame(
            {"period": pd.to_datetime(["2025-01-01", "2025-02-01"]), "TP.FDVY37": [-5.0, 0.0]}
        )
        values, warnings = evaluate_formula('-(series("TP.FDVY37") + 2) * 3', data)
        self.assertEqual(values.tolist(), [9.0, -6.0])
        self.assertEqual(warnings, [])

    def test_rejects_code_execution_unknown_series_and_complex_expressions(self):
        for formula in (
            '__import__("os").system("echo nope")', 'series("TP.FDVY01").sum()',
            'series("TP.FDVY01")[0]', '[x for x in []]', 'series("UNKNOWN")',
            'series(code="TP.FDVY01")', 'series("TP.FDVY01") ** 2',
            'series("TP.FDVY01") + True', 'series("TP.FDVY01") + 1e999',
            'series("TP.FDVY01") + 10000000000000', "1 + 2",
            "series(", 'series("TP.FDVY01")' + "+1" * 100,
        ):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                validate_formula(formula, SERIES)

    def test_overflow_is_unavailable_with_warning(self):
        data = pd.DataFrame({"period": [pd.Timestamp("2025-01-01")], "TP.FDVY01": [1e308]})
        values, warnings = evaluate_formula('series("TP.FDVY01") * 10', data)
        self.assertTrue(values.isna().all())
        self.assertIn("Numeric overflow", warnings[0])

    def test_duplicate_periods_and_period_reference_are_rejected(self):
        data = pd.DataFrame(
            {"period": [pd.Timestamp("2025-01-01")] * 2, "TP.FDVY01": [1.0, 2.0]}
        )
        for formula in ('series("TP.FDVY01")', 'series("period")'):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                evaluate_formula(formula, data)

    def test_saved_definition_survives_reload_and_recalculates_revisions(self):
        indicator = Indicator("Coverage", 'series("TP.FDVY38") / series("TP.FDVY39")', "ratio", "Verify units.")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "indicators.sqlite3"
            self.assertEqual(load_indicators(path), [])
            save_indicator(indicator, path, SERIES)
            restored = load_indicators(path)
            self.assertEqual(restored, [indicator])
            with self.assertRaisesRegex(ValueError, "already exists"):
                save_indicator(Indicator("coverage", indicator.formula, "ratio", "Verify units."), path, SERIES)
            data = pd.DataFrame(
                {"period": [pd.Timestamp("2025-01-01")], "TP.FDVY38": [20.0], "TP.FDVY39": [10.0]}
            )
            self.assertEqual(evaluate_formula(restored[0].formula, data)[0].iloc[0], 2)
            data["TP.FDVY38"] = 30
            self.assertEqual(evaluate_formula(restored[0].formula, data)[0].iloc[0], 3)

    def test_invalid_formula_is_not_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "indicators.sqlite3"
            with self.assertRaises(ValueError):
                save_indicator(Indicator("Invalid", 'series("MISSING")', "%", "Unknown."), path, SERIES)
            self.assertFalse(path.exists())

    def test_legacy_database_migrates_without_changing_old_definitions(self):
        legacy = Indicator("Legacy", 'series("TP.FDVY01")', "source units", "Legacy definition.")
        planned = Indicator(
            "Planned", 'series("TP.FDVY01")', "USD", "Canonical dollars.",
            CalculationPlan("native", (
                SeriesInput("TP.FDVY01", "Assets", "AYLIK", "milyon ABD doları", "none"),
            ), assumptions=("Verified assets.", "Canonical USD.", "Monthly stocks."),
                checks=("Final local validation passed; methodology remains user-reviewed.",)),
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "indicators.sqlite3"
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("CREATE TABLE indicators (name TEXT PRIMARY KEY COLLATE NOCASE, formula TEXT, unit TEXT, description TEXT)")
                connection.execute("INSERT INTO indicators VALUES (?, ?, ?, ?)",
                                   (legacy.name, legacy.formula, legacy.unit, legacy.description))
            self.assertEqual(load_indicators(path), [legacy])
            save_indicator(planned, path, SERIES)
            self.assertEqual(load_indicators(path), [legacy, planned])


if __name__ == "__main__":
    unittest.main()
