import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from evdschat.calculation import calculate_indicator
from evdschat.evds import _parse_period
from evdschat.indicators import CalculationPlan, Indicator, SeriesInput, load_indicators, save_indicator


ASSETS = SeriesInput("TP.FDVY01", "Assets", "AYLIK", "milyon ABD doları", "last")
GDP = SeriesInput("TP.GDP.TEST", "Annual nominal GDP", "YILLIK", "bin TL", "none")
FX = SeriesInput("TP.DK.USD.S.YTL", "(USD) selling rate", "GÜNLÜK", "Türk lirası", "last")
RATIO = Indicator(
    "Assets / GDP",
    '100 * series("TP.FDVY01") * series("TP.DK.USD.S.YTL") / series("TP.GDP.TEST")',
    "%", "Annual GDP, December assets and year-end FX; canonical currency units.",
    CalculationPlan("annual", (ASSETS, GDP, FX)),
)


def sources():
    return {
        ASSETS.code: pd.DataFrame({"Tarih": ["2024-01", "2024-12", "2025-11"], ASSETS.code: [99, 2, 3]}),
        GDP.code: pd.DataFrame({"Tarih": [2024, 2025], GDP.code: [1_000_000, 2_000_000]}),
        FX.code: pd.DataFrame({"Tarih": ["31-12-2024", "31-12-2025"], FX.code: [30, 31]}),
    }



def _dates(frame):
    return pd.Series(pd.DatetimeIndex(frame["Tarih"].map(_parse_period)), index=frame.index)


def coverage(frame, code):
    observed = _dates(frame)[frame[code].notna()]
    return observed.min().date(), observed.max().date()


def evds_response(raw, *, codes, frequency=None, aggregation=None):
    """Like EVDS: native rows, or one server-aggregated row per period, partial periods included."""
    frame = raw[codes[0]]
    if frequency is None:
        return frame
    periods = _dates(frame).dt.to_period({"monthly": "M", "quarterly": "Q-DEC", "annual": "Y-DEC"}[frequency])
    values = frame[codes[0]].groupby(periods.to_numpy())
    values = {"last": values.last, "mean": values.mean, "sum": values.sum}[aggregation]()
    labels = [period.start_time.strftime("%d-%m-%Y") for period in values.index]
    return pd.DataFrame({"Tarih": labels, codes[0]: values.to_numpy()})


class CalculationTests(unittest.TestCase):
    def test_inflation_downloads_prior_year_and_returns_only_requested_months(self):
        source = SeriesInput("TP.CPI", "General CPI index", "AYLIK", "index", "none")
        indicator = Indicator(
            "Annual inflation", '100*(series("TP.CPI") / lag(series("TP.CPI"),12)-1)',
            "%", "Monthly year-on-year inflation from a single index series.",
            CalculationPlan("monthly", (source,)),
        )
        months = pd.period_range("2022-01", "2025-12", freq="M")
        raw = {source.code: pd.DataFrame({
            "Tarih": months.astype(str), source.code: [100 * 2 ** ((month.year - 2022)) for month in months],
        })}
        with tempfile.TemporaryDirectory() as directory:
            result, fetch = self.run_calculation(
                indicator, raw, Path(directory) / "runs", start=date(2023, 1, 1), end=date(2025, 12, 31),
            )
        fetch.assert_called_once_with(date(2022, 1, 1), date(2025, 12, 31), codes=("TP.CPI",))
        self.assertEqual(len(result.values), 36)
        self.assertTrue(result.values.eq(100).all())
        self.assertEqual(result.values.index[0], pd.Timestamp("2023-01-01"))
        self.assertEqual(result.values.index[-1], pd.Timestamp("2025-12-01"))

    def run_calculation(self, indicator, raw, root, start=date(2024, 1, 1), end=date(2025, 12, 31)):
        with patch(
            "evdschat.evds.fetch_series", side_effect=lambda *args, **kwargs: evds_response(raw, **kwargs),
        ) as fetch, patch(
            "evdschat.evds.fetch_series_coverage", side_effect=lambda code, reference: coverage(raw[code], code),
        ):
            result = calculate_indicator(indicator, start, end, output_root=root)
        return result, fetch

    def test_currency_scaling_year_end_alignment_and_persistent_download_shapes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            result, fetch = self.run_calculation(RATIO, sources(), root)
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual([call.kwargs["codes"] for call in fetch.call_args_list], [(s.code,) for s in RATIO.plan.inputs])
            self.assertEqual(result.values.iloc[0], 6)
            self.assertTrue(pd.isna(result.values.iloc[1]))
            self.assertEqual(list(result.values.index.year), [2024, 2025])
            self.assertTrue(any("incomplete" in notice for notice in result.warnings))
            self.assertEqual(result.aligned[ASSETS.code].iloc[0], 2_000_000)
            self.assertEqual(result.aligned[GDP.code].iloc[0], 1_000_000_000)
            exported = pd.read_csv(result.directory / "indicator.csv")
            self.assertEqual(list(exported.columns), ["period", "value"])
            self.assertEqual(exported.iloc[0]["value"], 6)
            self.assertEqual(set(p.name for p in result.directory.iterdir()), {
                f"{s.code}.csv" for s in RATIO.plan.inputs
            } | {"aligned_inputs.csv", "indicator.csv", "definition.json"})
            definition = json.loads((result.directory / "definition.json").read_text())
            self.assertEqual(definition["indicator"]["plan"]["frequency"], "annual")
            self.assertEqual(list(root.iterdir()), [result.directory])
            path = Path(directory) / "indicators.sqlite3"
            save_indicator(RATIO, path, {s.code for s in RATIO.plan.inputs})
            restored = load_indicators(path)[0]
            self.assertEqual(restored, RATIO)
            revised = sources()
            revised[ASSETS.code].loc[1, ASSETS.code] = 4
            replay, _ = self.run_calculation(restored, revised, root)
            self.assertEqual(replay.values.iloc[0], 12)
            self.assertNotEqual(replay.directory, result.directory)
            self.assertEqual(pd.read_csv(result.directory / "indicator.csv").iloc[0]["value"], 6)

    def test_complete_quarterly_flows_sum_but_missing_terminal_quarter_does_not(self):
        flow = SeriesInput("TP.GDP.TEST", "Quarterly flow", "ÜÇ AYLIK", "bin TL", "sum")
        indicator = Indicator("Annual flow", 'series("TP.GDP.TEST")', "TRY", "Sum four quarters.",
                              CalculationPlan("annual", (flow,)))
        raw = {flow.code: pd.DataFrame({
            "Tarih": ["2024-Q1", "2024-Q2", "2024-Q3", "2024-Q4", "2025-Q1", "2025-Q2", "2025-Q3"],
            flow.code: [10, 20, 30, 40, 10, 20, 30],
        })}
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.run_calculation(indicator, raw, Path(directory) / "runs")
        self.assertEqual(result.values.iloc[0], 100_000)
        self.assertTrue(pd.isna(result.values.iloc[1]))

    def test_assets_over_yearly_gdp_sums_quarterly_flows_before_currency_adjusted_ratio(self):
        gdp = replace(GDP, frequency="ÜÇ AYLIK", aggregation="sum")
        indicator = replace(RATIO, plan=CalculationPlan("annual", (ASSETS, gdp, FX)))
        raw = sources()
        raw[gdp.code] = pd.DataFrame({
            "Tarih": ["2024-Q1", "2024-Q2", "2024-Q3", "2024-Q4", "2025-Q1", "2025-Q2", "2025-Q4"],
            gdp.code: [100_000, 200_000, 300_000, 400_000, 100_000, 200_000, 400_000],
        })
        raw[ASSETS.code] = pd.DataFrame({"Tarih": ["2024-12", "2025-12"], ASSETS.code: [2, 3]})
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.run_calculation(indicator, raw, Path(directory) / "runs")
        self.assertEqual(result.values.iloc[0], 6)
        self.assertEqual(result.aligned[gdp.code].iloc[0], 1_000_000_000)
        self.assertTrue(pd.isna(result.values.iloc[1]))
        self.assertTrue(any(gdp.code in notice and "2025" in notice for notice in result.warnings))

    def test_quarterly_assets_ratio_uses_trailing_four_quarters_not_four_times_current_gdp(self):
        gdp = replace(GDP, frequency="ÜÇ AYLIK", aggregation="none")
        indicator = replace(
            RATIO,
            formula=(
                f'100 * series("{ASSETS.code}") * series("{FX.code}") / '
                f'(series("{gdp.code}") + lag(series("{gdp.code}"), 1) + '
                f'lag(series("{gdp.code}"), 2) + lag(series("{gdp.code}"), 3))'
            ),
            plan=CalculationPlan("quarterly", (ASSETS, gdp, FX)),
        )
        raw = {
            ASSETS.code: pd.DataFrame({"Tarih": ["2024-03", "2024-06"], ASSETS.code: [2, 3]}),
            FX.code: pd.DataFrame({"Tarih": ["29-03-2024", "28-06-2024"], FX.code: [30, 31]}),
            gdp.code: pd.DataFrame({
                "Tarih": ["2023-Q2", "2023-Q3", "2023-Q4", "2024-Q1", "2024-Q2"],
                gdp.code: [100_000, 200_000, 300_000, 400_000, 500_000],
            }),
        }
        with tempfile.TemporaryDirectory() as directory:
            result, fetch = self.run_calculation(
                indicator, raw, Path(directory) / "runs", end=date(2024, 6, 30),
            )
            self.assertEqual(result.values.iloc[0], 6)
            self.assertAlmostEqual(result.values.iloc[1], 100 * 3_000_000 * 31 / 1_400_000_000)
            self.assertTrue(all(call.args[0] == date(2023, 4, 1) for call in fetch.call_args_list))
            raw[gdp.code] = raw[gdp.code].iloc[1:]
            missing, _ = self.run_calculation(
                indicator, raw, Path(directory) / "other-runs", end=date(2024, 6, 30),
            )
        self.assertTrue(pd.isna(missing.values.iloc[0]))
        self.assertAlmostEqual(missing.values.iloc[1], result.values.iloc[1])

    def test_incomplete_requested_year_and_stale_daily_quote_cannot_create_a_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            with self.assertRaisesRegex(ValueError, "No common complete periods"):
                self.run_calculation(RATIO, sources(), root, end=date(2024, 11, 30))
            self.assertFalse(root.exists())
            raw = sources()
            # Published FX coverage stops mid-November: no year-end quote exists for either year.
            raw[FX.code] = pd.DataFrame({"Tarih": ["15-11-2024"], FX.code: [30]})
            with self.assertRaisesRegex(ValueError, "No common complete periods"):
                self.run_calculation(RATIO, raw, root)
            self.assertFalse(root.exists())

    def test_monthly_mean_requires_all_constituents_and_rejects_duplicate_native_periods(self):
        source = SeriesInput("TP.MONTHLY.TEST", "Monthly value", "AYLIK", "bin TL", "mean")
        indicator = Indicator(
            "Quarterly mean", f'series("{source.code}")', "TRY", "Mean of complete months.",
            CalculationPlan("quarterly", (source,)),
        )
        raw = {source.code: pd.DataFrame({
            "Tarih": ["2024-01", "2024-02", "2024-03", "2024-04", "2024-05", "2024-06"],
            source.code: [1, None, 3, 4, 5, 6],
        })}
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.run_calculation(indicator, raw, Path(directory) / "runs")
            self.assertTrue(pd.isna(result.values.iloc[0]))
            self.assertEqual(result.values.iloc[1], 5_000)
            raw[source.code] = pd.DataFrame({
                "Tarih": ["01-01-2024", "15-01-2024", "01-02-2024", "01-03-2024"],
                source.code: [1, 2, 3, 4],
            })
            with self.assertRaisesRegex(ValueError, "more than one observation"):
                self.run_calculation(indicator, raw, Path(directory) / "other-runs")

    def test_daily_last_is_aggregated_by_evds_and_rejected_beyond_published_coverage(self):
        indicator = Indicator(
            "Quarter-end FX", f'series("{FX.code}")', "TRY/USD", "Last observed quote within seven days.",
            CalculationPlan("quarterly", (FX,)),
        )
        raw = {FX.code: pd.DataFrame({
            "Tarih": [
                "29-03-2024", "30-03-2024", "31-03-2024",
                "28-06-2024", "30-06-2024", "22-09-2024", "30-09-2024",
                "24-12-2024", "31-12-2024", "31-03-2025",
            ],
            FX.code: [30, None, None, 31, None, 32, None, 33, None, None],
        })}
        with tempfile.TemporaryDirectory() as directory:
            result, fetch = self.run_calculation(
                indicator, raw, Path(directory) / "runs", end=date(2025, 3, 31),
            )
            definition = json.loads((result.directory / "definition.json").read_text())
        self.assertEqual(fetch.call_args.kwargs, {
            "codes": (FX.code,), "frequency": "quarterly", "aggregation": "last",
        })
        self.assertEqual(definition["source_requests"][FX.code]["aggregated_by"], "EVDS")
        # EVDS "last" skips trailing blank calendar rows; it cannot reveal an interior stale quote.
        self.assertEqual(list(result.values.iloc[:4]), [30, 31, 32, 33])
        # Published coverage ends 31-12-2024, so 2025Q1 is not a quarter-end quote.
        self.assertTrue(pd.isna(result.values.iloc[4]))
        self.assertTrue(any("2025Q1" in notice for notice in result.warnings))
        for period in ("2024Q1", "2024Q2", "2024Q3", "2024Q4"):
            self.assertFalse(any(period in notice for notice in result.warnings))

    def test_unfinished_quarter_is_excluded_without_incomplete_data_warning(self):
        for source, periods, values, unit in (
            # Q2 has no quote at all; EVDS aggregation must not invent one.
            (FX, ["31-03-2026", "30-06-2026", "30-09-2026", "04-12-2026"], [10, None, 30, 40], "TRY/USD"),
            (ASSETS, ["2026-03", "2026-04", "2026-09", "2026-11"], [10, 20, 30, 40], "USD"),
        ):
            indicator = Indicator(
                "Quarter-end value", f'series("{source.code}")', unit, "Complete quarters only.",
                CalculationPlan("quarterly", (source,)),
            )
            raw = {source.code: pd.DataFrame({"Tarih": periods, source.code: values})}
            with self.subTest(code=source.code), tempfile.TemporaryDirectory() as directory:
                result, _ = self.run_calculation(
                    indicator, raw, Path(directory) / "runs", start=date(2026, 1, 1), end=date(2026, 12, 4),
                )
                self.assertEqual(len(result.values), 3)
                self.assertEqual(result.values.index[-1], pd.Timestamp("2026-07-01"))
                self.assertTrue(pd.isna(result.values.loc[pd.Timestamp("2026-04-01")]))
                self.assertTrue(any("2026Q2" in notice for notice in result.warnings))
                self.assertFalse(any("2026Q4" in notice for notice in result.warnings))

    def test_invalid_units_upsampling_and_fx_sums_fail_before_downloading(self):
        cases = (
            (replace(RATIO, formula='series("TP.FDVY01") + series("TP.GDP.TEST")',
                     plan=CalculationPlan("annual", (ASSETS, GDP))), "incompatible units"),
            (replace(RATIO, unit="USD"), "dimensions"),
            (Indicator("GDP", 'series("TP.GDP.TEST")', "TRY", "No upsampling.",
                       CalculationPlan("monthly", (GDP,))), "Upsampling"),
            (replace(RATIO, plan=CalculationPlan("annual", (ASSETS, GDP, replace(FX, aggregation="sum")))),
             "sums"),
            (replace(RATIO, plan=CalculationPlan("annual", (replace(ASSETS, unit="unknown"), GDP, FX))),
             "Unsupported"),
        )
        with patch("evdschat.evds.fetch_series") as fetch:
            for indicator, message in cases:
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    calculate_indicator(indicator, date(2024, 1, 1), date(2025, 12, 31))
            fetch.assert_not_called()

    def test_people_counts_physical_and_compound_units_scale_and_validate_canonically(self):
        visitors = SeriesInput("TP.TUR.VIS", "Foreign visitors", "AYLIK", "Kişi", "none")
        labor = SeriesInput("TP.LAB.EMP", "Employed", "AYLIK", "Bin Kişi", "none")
        revenue = SeriesInput("TP.TUR.REV", "Tourism revenue", "AYLIK", "Milyon ABD doları", "none")
        houses = SeriesInput("TP.HSE.SAL", "House sales", "AYLIK", "Adet", "none")
        confidence = SeriesInput("TP.CNF.IDX", "Confidence", "AYLIK", "Puan", "none")
        raw = {
            visitors.code: pd.DataFrame({"Tarih": ["2024-01", "2024-02"], visitors.code: [2_000_000, 2_500_000]}),
            labor.code: pd.DataFrame({"Tarih": ["2024-01", "2024-02"], labor.code: [30_000, 31_000]}),
            revenue.code: pd.DataFrame({"Tarih": ["2024-01", "2024-02"], revenue.code: [2_000, 2_500]}),
            houses.code: pd.DataFrame({"Tarih": ["2024-01", "2024-02"], houses.code: [80_000, 90_000]}),
            confidence.code: pd.DataFrame({"Tarih": ["2024-01", "2024-02"], confidence.code: [98.5, 99.2]}),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            # Visitors in Kişi -> canonical person
            vis_ind = Indicator("Visitors", f'series("{visitors.code}")', "person", "Monthly visitors.",
                                CalculationPlan("monthly", (visitors,)))
            vis_res, _ = self.run_calculation(vis_ind, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))
            self.assertEqual(vis_res.values.tolist(), [2_000_000.0, 2_500_000.0])
            # Bin Kişi scales x1000 -> person
            lab_ind = Indicator("Employment", f'series("{labor.code}")', "person", "Employment in persons.",
                                CalculationPlan("monthly", (labor,)))
            lab_res, _ = self.run_calculation(lab_ind, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))
            self.assertEqual(lab_res.values.tolist(), [30_000_000.0, 31_000_000.0])
            # Compound ratio: Million USD / Kişi -> USD/person
            per_vis = Indicator("Spend per visitor", f'series("{revenue.code}") / series("{visitors.code}")',
                                "USD/person", "Tourism spend per visitor.", CalculationPlan("monthly", (revenue, visitors)))
            per_res, _ = self.run_calculation(per_vis, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))
            self.assertEqual(per_res.values.tolist(), [1_000.0, 1_000.0])
            # Adet -> count, Puan -> points
            hse_ind = Indicator("Houses", f'series("{houses.code}")', "count", "House sales.",
                                CalculationPlan("monthly", (houses,)))
            cnf_ind = Indicator("Confidence", f'series("{confidence.code}")', "points", "Confidence.",
                                CalculationPlan("monthly", (confidence,)))
            self.assertEqual(self.run_calculation(hse_ind, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))[0].values.iloc[0], 80_000.0)
            self.assertEqual(self.run_calculation(cnf_ind, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))[0].values.iloc[0], 98.5)
            # Incompatible physical units still fail (person + count)
            bad = Indicator("Bad", f'series("{visitors.code}") + series("{houses.code}")', "person", "Invalid.",
                            CalculationPlan("monthly", (visitors, houses)))
            with self.assertRaisesRegex(ValueError, "incompatible units"):
                self.run_calculation(bad, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))

    def test_multi_series_plan_calculates_persists_reloads_and_enforces_two_unit_limit(self):
        from evdschat.indicators import OutputSeries
        from evdschat.saved import load_run
        from evdschat import report

        exports = SeriesInput("TP.EXP", "Exports", "AYLIK", "Milyon ABD doları", "none")
        imports = SeriesInput("TP.IMP", "Imports", "AYLIK", "Milyon ABD doları", "none")
        cpi = SeriesInput("TP.CPI", "CPI", "AYLIK", "index", "none")
        visitors = SeriesInput("TP.VIS", "Visitors", "AYLIK", "Kişi", "none")
        outputs = (
            OutputSeries("Exports", 'series("TP.EXP")', "USD"),
            OutputSeries("Imports", 'series("TP.IMP")', "USD"),
            OutputSeries("Coverage ratio", '100 * series("TP.EXP") / series("TP.IMP")', "%"),
        )
        indicator = Indicator(
            "Trade overview", outputs[0].formula, outputs[0].unit,
            "Exports, imports and export/import coverage ratio.",
            CalculationPlan("monthly", (exports, imports), series=outputs),
        )
        raw = {
            exports.code: pd.DataFrame({"Tarih": ["2024-01", "2024-02"], exports.code: [20, 25]}),
            imports.code: pd.DataFrame({"Tarih": ["2024-01", "2024-02"], imports.code: [25, 25]}),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            result, _ = self.run_calculation(indicator, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))
            self.assertTrue(result.is_multi_series)
            self.assertEqual(list(result.series), ["Exports", "Imports", "Coverage ratio"])
            self.assertEqual(result.series["Exports"].tolist(), [20_000_000.0, 25_000_000.0])
            self.assertEqual(result.series["Coverage ratio"].tolist(), [80.0, 100.0])
            reloaded = load_run(result.directory)
            self.assertTrue(reloaded.is_multi_series)
            self.assertEqual(reloaded.series["Coverage ratio"].tolist(), [80.0, 100.0])
            # Reports include all series
            self.assertIn("Coverage ratio", report.markdown(result))
            self.assertIn("Coverage ratio", report.html_report(result))
            self.assertGreater(len(report.workbook(result)), 1000)
            # SQLite save/load preserves OutputSeries
            db = Path(directory) / "indicators.sqlite3"
            save_indicator(indicator, db, {exports.code, imports.code})
            self.assertEqual(load_indicators(db), [indicator])
            # More than 2 distinct units is rejected before downloading
            too_many_units = Indicator(
                "Three units", 'series("TP.EXP")', "USD", "Too many units.",
                CalculationPlan(
                    "monthly", (exports, cpi, visitors),
                    series=(
                        OutputSeries("Exports", 'series("TP.EXP")', "USD"),
                        OutputSeries("CPI", 'series("TP.CPI")', "index"),
                        OutputSeries("Visitors", 'series("TP.VIS")', "person"),
                    ),
                ),
            )
            with self.assertRaisesRegex(ValueError, "at most two distinct output units"):
                self.run_calculation(too_many_units, raw, root, start=date(2024, 1, 1), end=date(2024, 2, 29))

    def test_failed_download_does_not_replace_previous_successful_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runs"
            result, _ = self.run_calculation(RATIO, sources(), root)
            previous = (result.directory / "indicator.csv").read_bytes()
            with patch("evdschat.evds.fetch_series", side_effect=RuntimeError("No data")):
                with self.assertRaisesRegex(RuntimeError, "No data"):
                    calculate_indicator(RATIO, date(2024, 1, 1), date(2025, 12, 31), output_root=root)
            self.assertEqual(list(root.iterdir()), [result.directory])
            self.assertEqual((result.directory / "indicator.csv").read_bytes(), previous)
