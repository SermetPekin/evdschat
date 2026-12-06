import unittest
from datetime import date
from unittest.mock import patch

import evdschat
from evdschat import (
    Expr,
    ask,
    calc,
    lag,
    pct_change,
    real,
    rebase,
    rolling_mean,
    rolling_sum,
    sa,
    series,
    trend,
)
from evdschat.dsl import extract_series_codes, parse_formulas

try:
    import pandas as pd
except ModuleNotFoundError:  # pragma: no cover - allows running pure-DSL tests without pandas
    pd = None


class ExprAndParserTests(unittest.TestCase):
    def test_expression_builders_and_operator_precedence(self):
        a, b, c = series("TP.A"), series("TP.B"), series("TP.C")
        self.assertEqual(str(100 * a / b), '100 * series("TP.A") / series("TP.B")')
        self.assertEqual(str(a / (b * c)), 'series("TP.A") / (series("TP.B") * series("TP.C"))')
        self.assertEqual(str((a + b) * 2), '(series("TP.A") + series("TP.B")) * 2')
        self.assertEqual(str(a - (b - c)), 'series("TP.A") - (series("TP.B") - series("TP.C"))')
        self.assertEqual(str(-(a + b)), '-(series("TP.A") + series("TP.B"))')
        self.assertEqual(str(lag(a, 12)), 'lag(series("TP.A"), 12)')
        self.assertEqual(str(pct_change(a, 12)), 'pct_change(series("TP.A"), 12)')
        self.assertEqual(str(rolling_mean(a, 3)), 'rolling_mean(series("TP.A"), 3)')
        self.assertEqual(str(rolling_sum(a, 4)), 'rolling_sum(series("TP.A"), 4)')
        self.assertEqual(str(rebase(a, date(2020, 1, 1))), 'rebase(series("TP.A"), "2020-01-01")')
        self.assertEqual(str(real(a, b, "2020-01-01")), 'real(series("TP.A"), series("TP.B"), "2020-01-01")')
        self.assertEqual(str(sa(a)), 'sa(series("TP.A"))')
        self.assertEqual(str(sa(a, "x13")), 'sa(series("TP.A"), "x13")')
        self.assertEqual(str(trend(a, "tramoseats")), 'trend(series("TP.A"), "tramoseats")')
        self.assertEqual(
            str(pct_change(sa(a), 1)),
            'pct_change(sa(series("TP.A")), 1)',
        )

    def test_expression_builders_validate_inputs(self):
        with self.assertRaises(ValueError):
            series("bad code!")
        with self.assertRaises(ValueError):
            lag(series("TP.A"), 0)
        with self.assertRaises(ValueError):
            rolling_sum(series("TP.A"), 1)
        with self.assertRaises(ValueError):
            sa(series("TP.A"), "arima")
        with self.assertRaises(TypeError):
            real(series("TP.A"), 100, "2020-01-01")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            series("TP.A") + float("inf")

    def test_parse_formulas_supports_single_multiline_block_and_mapping(self):
        # Single expression with comments and line breaks
        single = parse_formulas(
            """
            # YoY percentage change
            pct_change(
                series("TP.CPI"),
                12,
            )
            """
        )
        self.assertEqual(single, {"value": "pct_change(series('TP.CPI'), 12)"})

        # Multiline block with private `_` helper and variable reuse
        block = parse_formulas(
            """
            # Private base series
            _cpi = series("TP.CPI")
            yoy  = pct_change(_cpi, 12)   # annual inflation
            mom  = pct_change(_cpi, 1)
            spread = yoy - mom
            """
        )
        self.assertEqual(list(block), ["yoy", "mom", "spread"])
        self.assertIn("TP.CPI", block["yoy"])
        self.assertEqual(extract_series_codes(block["spread"]), ["TP.CPI"])

        # Mapping of Expr and strings
        mapped = parse_formulas({
            "Inflation": pct_change(series("TP.CPI"), 12),
            "Level": 'series("TP.CPI")',
        })
        self.assertEqual(mapped["Inflation"], 'pct_change(series("TP.CPI"), 12)')
        self.assertEqual(mapped["Level"], 'series("TP.CPI")')

    def test_parse_formulas_rejects_arbitrary_python_and_invalid_blocks(self):
        for bad in (
            "",
            "import os\nx = series('TP.A')",
            "def f(): pass",
            "x = series('TP.A')\nx = series('TP.B')",
            "period = series('TP.A')",
            "y = pct_change(undefined_var, 12)",
            "_only_private = series('TP.A')",
            "a = b = series('TP.A')",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_formulas(bad)

    def test_public_package_exports(self):
        for symbol in ("calc", "ask", "series", "lag", "pct_change", "rolling_mean", "rolling_sum", "rebase", "real", "sa", "trend", "Expr"):
            self.assertTrue(hasattr(evdschat, symbol))


@unittest.skipIf(pd is None, "pandas not installed")
class CalcAndAskTests(unittest.TestCase):
    def test_calc_evaluates_offline_dataframe_with_expr_and_block(self):
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        df = pd.DataFrame({
            "period": months,
            "TP.CPI": [100.0 + i * 5.0 for i in range(len(months))],
        })
        res = calc(pct_change(series("TP.CPI"), 12), data=df, frequency="monthly", name="yoy")
        self.assertAlmostEqual(res.values.loc[pd.Timestamp("2024-01-01")], 60.0)
        self.assertIn("yoy", res.df.columns)

        block_res = calc(
            """
            _cpi = series("TP.CPI")
            yoy  = pct_change(_cpi, 12)
            mom  = pct_change(_cpi, 1)
            """,
            data=df,
            frequency="monthly",
        )
        self.assertEqual(list(block_res.df.columns), ["yoy", "mom"])
        self.assertAlmostEqual(block_res["yoy"].loc[pd.Timestamp("2024-01-01")], 60.0)

    def test_calc_fetches_metadata_applies_lookback_and_scales_units(self):
        months = pd.date_range("2022-01-01", "2024-12-01", freq="MS")
        evds_df = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.CPI": [100.0 * (1.01 ** i) for i in range(len(months))],
        })
        meta = {
            "SERIE.CODE": "TP.CPI",
            "DATAGROUP.CODE": "bie_cpi",
            "SERIE.NAME": "Genel Endeks (2003=100)",
            "FREQUENCY.STR": "AYLIK",
            "UNIT": "",
        }
        with patch("evdschat.paths.load_env"), patch(
            "evdschat.evds.fetch_series_metadata", return_value=meta
        ) as fetch_meta, patch("evdschat.evds.fetch_series", return_value=evds_df) as fetch_data:
            res = calc(
                pct_change(series("TP.CPI"), 12),
                start="2023-01-01",
                end="2024-12-31",
            )
        fetch_meta.assert_called_once_with("TP.CPI")
        # 12-month lookback fetches starting from 2022-01-01, output clipped to 2023-01-01..2024-12-01
        self.assertEqual(fetch_data.call_args.args[0], date(2022, 1, 1))
        self.assertEqual(fetch_data.call_args.args[1], date(2024, 12, 31))
        self.assertEqual(len(res.values), 24)
        self.assertEqual(res.frequency, "monthly")
        self.assertEqual(res.units["TP.CPI"], "index")

    def test_ask_delegates_to_workflow(self):
        sentinel = object()
        with patch("evdschat.paths.load_env"), patch(
            "evdschat.workflow.run_indicator_request", return_value=sentinel
        ) as run:
            result = ask("Annual CPI inflation", start="2020-01-01", end="2025-12-31")
        self.assertIs(result, sentinel)
        self.assertEqual(run.call_args.args, ("Annual CPI inflation", date(2020, 1, 1), date(2025, 12, 31)))
        self.assertTrue(run.call_args.kwargs["consent"])


if __name__ == "__main__":
    unittest.main()
