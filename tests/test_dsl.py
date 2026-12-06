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
from evdschat.dsl import extract_series_codes, parse_dsl, parse_formulas, resolve_aggregation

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
        self.assertEqual(str(series("TP.A", agg="sum")), 'series("TP.A", agg="sum")')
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
            series("TP.A", agg="median")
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

    def test_parse_dsl_extracts_inline_agg_and_strips_to_canonical_formula(self):
        # Single Expr with inline agg
        formulas, aggs = parse_dsl(pct_change(series("TP.FLOW", agg="sum"), 1))
        self.assertEqual(formulas, {"value": "pct_change(series('TP.FLOW'), 1)"})
        self.assertEqual(aggs, {"TP.FLOW": "sum"})

        # Multiline block with private helpers and per-series agg
        formulas, aggs = parse_dsl(
            """
            _flow = series("TP.FLOW", agg="sum")
            _rate = series("TP.RATE", agg="mean")
            total = _flow
            avg_r = _rate
            """
        )
        self.assertEqual(formulas, {"total": "series('TP.FLOW')", "avg_r": "series('TP.RATE')"})
        self.assertEqual(aggs, {"TP.FLOW": "sum", "TP.RATE": "mean"})

        # Mapping with mixed Expr and string agg
        formulas, aggs = parse_dsl({
            "Flow": series("TP.FLOW", agg="sum"),
            "Rate": 'series("TP.RATE", agg="mean")',
        })
        self.assertEqual(formulas, {"Flow": "series('TP.FLOW')", "Rate": "series('TP.RATE')"})
        self.assertEqual(aggs, {"TP.FLOW": "sum", "TP.RATE": "mean"})

        # Conflicting agg for same code raises
        with self.assertRaisesRegex(ValueError, "conflicting agg"):
            parse_dsl(
                """
                a = series("TP.FLOW", agg="sum")
                b = series("TP.FLOW", agg="mean")
                """
            )
        # Unknown keyword inside series() raises
        with self.assertRaisesRegex(ValueError, "Only `agg` is supported"):
            parse_dsl('series("TP.FLOW", freq="annual")')

    def test_resolve_aggregation_requires_explicit_rule_on_downsampling(self):
        # Same frequency: defaults to "none", ignores global string fallback, rejects explicit per-series agg
        self.assertEqual(resolve_aggregation("TP.A", "monthly", "monthly"), "none")
        self.assertEqual(resolve_aggregation("TP.A", "monthly", "monthly", inline_agg="none"), "none")
        self.assertEqual(resolve_aggregation("TP.A", "quarterly", "quarterly", calc_aggregation="mean"), "none")
        with self.assertRaisesRegex(ValueError, "already monthly"):
            resolve_aggregation("TP.A", "monthly", "monthly", inline_agg="sum")
        with self.assertRaisesRegex(ValueError, "already quarterly"):
            resolve_aggregation("TP.A", "quarterly", "quarterly", calc_aggregation={"TP.A": "mean"})

        # Downsampling: missing agg raises explicit guidance (no silent "last"!)
        with self.assertRaisesRegex(ValueError, "requires an explicit aggregation"):
            resolve_aggregation("TP.A", "monthly", "annual")
        with self.assertRaisesRegex(ValueError, "requires an explicit aggregation"):
            resolve_aggregation("TP.A", "monthly", "annual", inline_agg="none")

        # Explicit inline or calc-level aggregation succeeds; inline agg overrides global string default
        self.assertEqual(resolve_aggregation("TP.A", "monthly", "annual", inline_agg="sum"), "sum")
        self.assertEqual(resolve_aggregation("TP.A", "monthly", "annual", calc_aggregation="mean"), "mean")
        self.assertEqual(resolve_aggregation("TP.A", "monthly", "annual", calc_aggregation={"TP.A": "last"}), "last")
        self.assertEqual(resolve_aggregation("TP.A", "monthly", "annual", inline_agg="sum", calc_aggregation="mean"), "sum")

        # Conflicting inline vs per-series mapping raises
        with self.assertRaisesRegex(ValueError, "conflicting aggregation"):
            resolve_aggregation("TP.A", "monthly", "annual", inline_agg="sum", calc_aggregation={"TP.A": "mean"})

        # Daily/weekly sums and FX sums are rejected
        with self.assertRaisesRegex(ValueError, "daily/weekly sums are unsupported"):
            resolve_aggregation("TP.D", "daily", "monthly", inline_agg="sum")
        with self.assertRaisesRegex(ValueError, "exchange-rate levels must not be summed"):
            resolve_aggregation("TP.DK.USD.A.YTL", "monthly", "annual", inline_agg="sum")

    def test_parse_formulas_supports_single_multiline_block_and_mapping(self):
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

        mapped = parse_formulas({
            "Inflation": pct_change(series("TP.CPI"), 12),
            "Level": 'series("TP.CPI")',
        })
        self.assertEqual(mapped["Inflation"], "pct_change(series('TP.CPI'), 12)")
        self.assertEqual(mapped["Level"], "series('TP.CPI')")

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
        import tomllib
        from pathlib import Path

        for symbol in ("__version__", "calc", "ask", "series", "lag", "pct_change", "rolling_mean", "rolling_sum", "rebase", "real", "sa", "trend", "Expr"):
            self.assertTrue(hasattr(evdschat, symbol))
        expected = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]["version"]
        self.assertEqual(evdschat.__version__, expected)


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
        self.assertEqual(res.aggregations, {"TP.CPI": "none"})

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

        with self.assertRaisesRegex(ValueError, "Offline `data=` mode does not resample"):
            calc(series("TP.CPI", agg="mean"), data=df, frequency="annual")

    def test_calc_fetches_metadata_applies_lookback_and_enforces_explicit_agg(self):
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
            # Downsampling without explicit agg fails instead of silently guessing "last"
            with self.assertRaisesRegex(ValueError, "requires an explicit aggregation"):
                calc(series("TP.CPI"), start="2023-01-01", end="2024-12-31", frequency="annual")
            # With explicit inline agg="mean", annual downsampling succeeds
            annual = calc(series("TP.CPI", agg="mean"), start="2023-01-01", end="2024-12-31", frequency="annual")
        fetch_meta.assert_called()
        # 12-month lookback fetches starting from 2022-01-01, output clipped to 2023-01-01..2024-12-01
        self.assertEqual(fetch_data.call_args_list[0].args[0], date(2022, 1, 1))
        self.assertEqual(fetch_data.call_args_list[0].args[1], date(2024, 12, 31))
        self.assertEqual(len(res.values), 24)
        self.assertEqual(res.frequency, "monthly")
        self.assertEqual(res.aggregations, {"TP.CPI": "none"})
        self.assertEqual(res.units["TP.CPI"], "index")
        self.assertEqual(annual.frequency, "annual")
        self.assertEqual(annual.aggregations, {"TP.CPI": "mean"})
        self.assertEqual(len(annual.values), 2)

    def test_calculate_manual_builds_verified_plan_and_infers_unit_without_ai(self):
        import tempfile
        from pathlib import Path
        from evdschat.dsl import calculate_manual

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
        with tempfile.TemporaryDirectory() as directory, patch("evdschat.paths.load_env"), patch(
            "evdschat.evds.fetch_series_metadata", return_value=meta
        ), patch("evdschat.evds.fetch_series", return_value=evds_df) as fetch_data:
            res = calculate_manual(
                'pct_change(series("TP.CPI"), 12)',
                date(2023, 1, 1),
                date(2024, 12, 31),
                name="CPI YoY",
                output_root=Path(directory),
            )
        fetch_data.assert_called_once()
        self.assertIsNotNone(res.indicator.plan)
        self.assertEqual(res.indicator.unit, "%")
        self.assertEqual(len(res.values), 24)
        self.assertIsNotNone(res.directory)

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
