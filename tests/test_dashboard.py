import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from evdschat import config
from evdschat.ai import AIError, IndicatorNeedsData
from evdschat.discovery import DiscoveredSeries, DiscoveryResult
from evdschat.indicators import CalculationPlan, Indicator, SeriesInput, load_indicators
from evdschat.calculation import calculate_indicator


DASHBOARD = Path(__file__).resolve().parents[1] / "src" / "evdschat" / "app" / "dashboard.py"


def button(app: AppTest, label: str):
    return next(item for item in app.button if item.label == label)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.indicators_path = Path(directory.name) / "indicators.sqlite3"
        patcher = patch("evdschat.indicator_ui.INDICATORS_PATH", self.indicators_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        automatic_patcher = patch("evdschat.indicator_ui.AUTO_DISCOVERY_DEFAULT", False)
        automatic_patcher.start()
        self.addCleanup(automatic_patcher.stop)
        download_patcher = patch("evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", False)
        download_patcher.start()
        self.addCleanup(download_patcher.stop)
        ready_status = config.Status(
            home=directory.name, evds_key=True, openai_key=True, tcmb_connected=True,
            ai_provider="openai", ai_key=True, ai_model="gpt-6-luna",
            provider_keys=(("openai", True), ("gemini", False), ("anthropic", False), ("mistral", False)),
        )
        self.status_patcher = patch("evdschat.config.status", return_value=ready_status)
        self.status_patcher.start()
        self.addCleanup(self.status_patcher.stop)

    def test_followup_pill_refines_the_result_in_place_without_new_discovery(self):
        source = DiscoveredSeries("TP.GDP.TEST", "Annual GDP", "bie_gdp", "YILLIK", "bin TL", {})
        inputs = (SeriesInput(source.code, source.name, source.frequency, source.unit, "none"),)
        level = Indicator("GDP", 'series("TP.GDP.TEST")', "TRY", "Annual GDP.", CalculationPlan("annual", inputs))
        growth = Indicator(
            "GDP growth", 'pct_change(series("TP.GDP.TEST"), 1)', "%", "Annual growth.", CalculationPlan("annual", inputs),
        )
        root = self.indicators_path.parent / "runs"
        def calculate(indicator, start, end, **kwargs):
            return calculate_indicator(indicator, start, end, output_root=root, research=kwargs.get("research"))
        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series",
            return_value=pd.DataFrame({"Tarih": [2023, 2024, 2025], source.code: [80, 100, 120]}),
        ), patch("evdschat.workflow.calculate_indicator", side_effect=calculate), patch(
            "evdschat.indicator_ui.AUTO_DISCOVERY_DEFAULT", True), patch(
            "evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", True,
        ):
            provider.return_value.discover_series.return_value = DiscoveryResult((source,), "Selected annual GDP.")
            provider.return_value.plan_indicator.side_effect = [level, growth]
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.date_input[0].set_value(pd.Timestamp("2024-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2025-12-31").date())
            app.text_area(key="indicator_request").set_value("GDP")
            button(app, "Search").click().run()
            self.assertEqual(app.text_input(key="followup_text").label, "Ask a follow-up")
            app.pills(key="followup_choice").set_value("Year-on-year change").run()
            self.assertFalse(app.exception)
            provider.return_value.discover_series.assert_called_once()
            self.assertEqual(app.session_state["indicator_preview"], growth)
            self.assertEqual(app.metric[0].value, "20.00")
            self.assertEqual(app.session_state["conversation"].questions[0], "GDP")
            self.assertEqual(len(app.session_state["conversation"].questions), 2)
            self.assertEqual(app.text_area(key="indicator_formula").value, growth.formula)

    def test_seasonality_tab_decomposes_a_saved_monthly_result_on_request(self):
        from evdschat import seasonal
        if seasonal.unavailable_reason():
            self.skipTest("demetrapy/Java not available")
        import numpy as np
        source = SeriesInput("TP.IP.TEST", "Industrial production index", "AYLIK", "index", "none")
        indicator = Indicator("Production", 'series("TP.IP.TEST")', "index", "Monthly index.", CalculationPlan("monthly", (source,)))
        months = pd.date_range("2016-01-01", "2023-12-01", freq="MS")
        steps = np.arange(len(months))
        response = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            source.code: 100 + steps * 0.3 + 6 * np.sin(2 * np.pi * steps / 12) + np.random.default_rng(3).normal(0, 0.4, len(steps)),
        })
        from evdschat.indicators import save_indicator
        save_indicator(indicator, self.indicators_path, {source.code})
        runs = self.indicators_path.parent / "runs"
        with patch("evdschat.evds.fetch_series", return_value=response), patch(
            "evdschat.indicator_ui.RUNS_PATH", runs,
        ):
            with patch("evdschat.indicator_ui.calculate_indicator", side_effect=lambda ind, start, end, **kw: calculate_indicator(ind, start, end, output_root=runs)):
                app = AppTest.from_file(str(DASHBOARD)).run()
                app.date_input[0].set_value(pd.Timestamp("2016-01-01").date())
                app.date_input[1].set_value(pd.Timestamp("2023-12-31").date())
                app.session_state["saved-expander-Production"] = True
                app.run()
                app.button(key="refresh-Production").click().run()
                self.assertFalse(app.exception)
                self.assertTrue(any(tab.label == "Seasonality" for tab in app.tabs))
                app.button(key="seasonal-saved-Production-run").click().run(timeout=30)
                self.assertFalse(app.exception)
                decomposition = app.session_state["seasonal-saved-Production"][3]
                self.assertEqual(decomposition.method, "TRAMO/SEATS")
                self.assertTrue(decomposition.turkish_calendar)
                self.assertEqual(len(decomposition.components), len(months))

    def test_search_textbox_seasonal_adjustment_runs_demetrapy_and_returns_adjusted_data(self):
        from evdschat import seasonal
        if seasonal.unavailable_reason():
            self.skipTest("demetrapy/Java not available")
        import numpy as np
        source = DiscoveredSeries("TP.IP.TEST", "Industrial production index", "bie_ip", "AYLIK", "index", {})
        inputs = (SeriesInput(source.code, source.name, source.frequency, source.unit, "none"),)
        proposal = Indicator(
            "Seasonally adjusted IP", 'sa(series("TP.IP.TEST"))', "index",
            "Monthly industrial production adjusted with TRAMO/SEATS via demetrapy.",
            CalculationPlan("monthly", inputs),
        )
        months = pd.date_range("2015-01-01", "2023-12-01", freq="MS")
        steps = np.arange(len(months))
        raw_values = 100 + steps * 0.4 + 12 * np.sin(2 * np.pi * steps / 12) + np.random.default_rng(7).normal(0, 0.3, len(steps))
        evds_df = pd.DataFrame({"Tarih": months.strftime("%Y-%m"), source.code: raw_values})
        runs = self.indicators_path.parent / "runs"

        def calculate(indicator, start, end, **kwargs):
            return calculate_indicator(indicator, start, end, output_root=runs, research=kwargs.get("research"))

        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series", return_value=evds_df,
        ), patch("evdschat.workflow.calculate_indicator", side_effect=calculate), patch(
            "evdschat.indicator_ui.AUTO_DISCOVERY_DEFAULT", True,
        ), patch("evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", True):
            provider.return_value.discover_series.return_value = DiscoveryResult((source,), "Selected unadjusted IP.")
            provider.return_value.plan_indicator.return_value = proposal
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.date_input[0].set_value(pd.Timestamp("2018-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2023-12-31").date())
            app.text_area(key="indicator_request").set_value("Get industrial production and seasonally adjust it")
            button(app, "Search").click().run(timeout=30)
            self.assertFalse(app.exception)
            calc = app.session_state["indicator_calculation"]
            self.assertEqual(calc.indicator, proposal)
            # Adjusted series should be dramatically smoother than raw seasonal oscillation.
            raw_window = pd.Series(raw_values, index=months).loc["2018-01-01":"2023-12-01"]
            self.assertLess(calc.values.diff().std(), raw_window.diff().std() / 2)
            self.assertEqual(app.metric[0].value, f"{calc.values.iloc[-1]:,.2f}")
            # Both seasonally adjusted and raw unadjusted series are plotted together by default.
            self.assertTrue(app.toggle(key="overlay-raw-preview").value)
            data_table = next(df.value for df in app.dataframe if "unadjusted" in df.value.columns)
            self.assertEqual(list(data_table.columns), ["period", "value", "unadjusted"])

    def test_multi_series_search_renders_kpi_cards_shared_chart_and_saves_cleanly(self):
        from evdschat.indicators import OutputSeries
        usd = DiscoveredSeries("TP.DK.USD.S.YTL", "(USD) selling rate", "bie_dk", "AYLIK", "Türk lirası", {})
        eur = DiscoveredSeries("TP.DK.EUR.S.YTL", "(EUR) selling rate", "bie_dk", "AYLIK", "Türk lirası", {})
        inputs = (
            SeriesInput(usd.code, usd.name, usd.frequency, usd.unit, "none"),
            SeriesInput(eur.code, eur.name, eur.frequency, eur.unit, "none"),
        )
        outputs = (
            OutputSeries("USD/TRY", f'series("{usd.code}")', "TRY/USD"),
            OutputSeries("EUR/TRY", f'series("{eur.code}")', "TRY/EUR"),
        )
        proposal = Indicator(
            "USD and EUR rates", outputs[0].formula, outputs[0].unit,
            "Monthly USD/TRY and EUR/TRY selling rates.",
            CalculationPlan("monthly", inputs, series=outputs),
        )
        runs = self.indicators_path.parent / "runs"

        def fetch(start, end, *, codes=None, **kwargs):
            code = codes[0]
            return pd.DataFrame({"Tarih": ["2024-01", "2024-02"], code: [30.0, 31.0] if "USD" in code else [33.0, 34.0]})

        def calculate(indicator, start, end, **kwargs):
            return calculate_indicator(indicator, start, end, output_root=runs, research=kwargs.get("research"))

        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series", side_effect=fetch,
        ), patch("evdschat.workflow.calculate_indicator", side_effect=calculate), patch(
            "evdschat.indicator_ui.AUTO_DISCOVERY_DEFAULT", True,
        ), patch("evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", True):
            provider.return_value.discover_series.return_value = DiscoveryResult((usd, eur), "Found USD and EUR.")
            provider.return_value.plan_indicator.return_value = proposal
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.date_input[0].set_value(pd.Timestamp("2024-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2024-02-29").date())
            app.text_area(key="indicator_request").set_value("Plot USD/TRY and EUR/TRY together")
            button(app, "Search").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.metric[0].value, "31.00")
            self.assertEqual(app.metric[1].value, "34.00")
            self.assertEqual(len(app.echarts_chart), 1)
            button(app, "Approve & save indicator").click().run()
            self.assertEqual(load_indicators(self.indicators_path), [proposal])

    def test_initial_dashboard_does_not_fetch_or_invent_values(self):
        with patch("evdschat.evds.fetch_series") as fetch:
            app = AppTest.from_file(str(DASHBOARD)).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.metric), 0)
        self.assertEqual(len(app.dataframe), 0)
        self.assertEqual(len(app.tabs), 0)
        self.assertEqual(len(app.checkbox), 0)
        self.assertIn("Write your own formula", [expander.label for expander in app.expander])
        self.assertEqual(app.text_area(key="indicator_request").label, "Ask about the economy")
        fetch.assert_not_called()

    def test_automatic_research_download_preview_save_and_replay_without_rerun_requests(self):
        source = DiscoveredSeries("TP.GDP.TEST", "Annual GDP", "bie_gdp", "YILLIK", "bin TL", {})
        proposal = Indicator(
            "GDP", 'series("TP.GDP.TEST")', "TRY", "Annual GDP in canonical lira.",
            CalculationPlan("annual", (SeriesInput(source.code, source.name, source.frequency, source.unit, "none"),)),
        )
        root = self.indicators_path.parent / "runs"
        def calculate(indicator, start, end, **kwargs):
            return calculate_indicator(indicator, start, end, output_root=root, research=kwargs.get("research"))
        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series",
            return_value=pd.DataFrame({"Tarih": [2024, 2025], source.code: [100, 120]}),
        ) as fetch, patch("evdschat.workflow.calculate_indicator", side_effect=calculate), patch(
            "evdschat.indicator_ui.calculate_indicator", side_effect=calculate,
        ), patch("evdschat.indicator_ui.AUTO_DISCOVERY_DEFAULT", True), patch(
            "evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", True,
        ):
            provider.return_value.discover_series.return_value = DiscoveryResult((source,), "Selected annual GDP.")
            provider.return_value.plan_indicator.return_value = proposal
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.date_input[0].set_value(pd.Timestamp("2024-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2025-12-31").date())
            app.text_area(key="indicator_request").set_value("Annual GDP")
            button(app, "Search").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.metric[0].value, "120,000.00")
            self.assertEqual(len(app.get("download_button")), 8)
            self.assertFalse(self.indicators_path.exists())
            self.assertFalse(button(app, "Approve & save indicator").disabled)
            research = app.session_state["indicator_calculation"].directory / "research.json"
            self.assertTrue(research.exists())
            self.assertTrue(any(tab.label == "Evidence" for tab in app.tabs))
            app.run()
            fetch.assert_called_once()
            button(app, "Approve & save indicator").click().run()
            self.assertEqual(load_indicators(self.indicators_path), [proposal])
            fetch.assert_called_once()
            app.session_state["saved-expander-GDP"] = True
            app.run()
            app.button(key="refresh-GDP").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(fetch.call_count, 2)
            provider.return_value.plan_indicator.assert_called_once()
            provider.return_value.discover_series.assert_called_once()
            app.run()
            self.assertEqual(fetch.call_count, 2)
            previous = app.session_state["indicator_calculation"].directory
            fetch.side_effect = RuntimeError("Download failed")
            button(app, "Search").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any("Download failed" in item.value for item in app.error))
            self.assertFalse(app.success)
            self.assertEqual(app.session_state["indicator_calculation"].directory, previous)
            self.assertFalse(any(item.label == "Approve & save indicator" for item in app.button))

    def test_search_needs_no_consent_step_and_initial_render_never_calls_the_provider(self):
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.suggest_indicator.return_value = IndicatorNeedsData("Need GDP.")
            app = AppTest.from_file(str(DASHBOARD)).run()
            provider.assert_not_called()
            app.text_area(key="indicator_request").set_value("Short-term coverage ratio")
            button(app, "Search").click().run()
        self.assertFalse(app.exception)
        provider.return_value.suggest_indicator.assert_called_once()
        self.assertTrue(any("Need GDP" in item.value for item in app.info))

    def test_example_pill_fills_the_query_and_searches_in_one_click(self):
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.suggest_indicator.return_value = IndicatorNeedsData("Need CPI.")
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.pills(key="example_choice").set_value("Annual inflation").run()
        self.assertFalse(app.exception)
        self.assertIn("inflation", app.text_area(key="indicator_request").value.lower())
        provider.return_value.suggest_indicator.assert_called_once()
        self.assertEqual(app.title[0].value, "EVDS:primary[Chat]")

    def test_ai_proposal_requires_local_preview_and_explicit_save(self):
        sources = (
            DiscoveredSeries("TP.FDVY38", "Short-term FX assets", "bie_fdvy", "AYLIK", "milyon ABD doları", {}),
            DiscoveredSeries("TP.FDVY39", "Short-term FX liabilities", "bie_fdvy", "AYLIK", "milyon ABD doları", {}),
        )
        discovery = DiscoveryResult(sources, "Found FX coverage inputs.")
        proposal = Indicator(
            "Coverage", '100 * series("TP.FDVY38") / series("TP.FDVY39")',
            "%", "Verify that both series use the same currency and scale.",
        )
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.discover_series.return_value = discovery
            provider.return_value.suggest_indicator.return_value = proposal
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.session_state["indicator_request"] = "Short-term coverage ratio"
            app.run()
            button(app, "Find EVDS series via MCP").click().run()
            button(app, "Search").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.text_area(key="indicator_formula").value, proposal.formula)
            self.assertFalse(self.indicators_path.exists())
            button(app, "Validate & preview").click().run()
            self.assertTrue(button(app, "Approve & save indicator").disabled)
        self.assertFalse(app.exception)
        self.assertFalse(self.indicators_path.exists())
        expected_catalog = {item.code: item.catalog_description() for item in sources}
        provider.return_value.suggest_indicator.assert_called_once_with(
            "Short-term coverage ratio", expected_catalog
        )

    def test_manual_form_works_without_ai_and_invalid_edit_cannot_save_old_preview(self):
        with patch("evdschat.ai.get_assistant") as provider:
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.text_input(key="indicator_name").set_value("Net check")
            app.text_area(key="indicator_formula").set_value('__import__("os")')
            app.text_input(key="indicator_unit").set_value("source units")
            app.text_area(key="indicator_description").set_value("Invalid expression.")
            button(app, "Validate & preview").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.error)
        self.assertFalse(any(item.label == "Approve & save indicator" for item in app.button))
        self.assertFalse(self.indicators_path.exists())
        provider.assert_not_called()

    def test_missing_data_guidance_persists_without_creating_or_overwriting_formula(self):
        guidance = IndicatorNeedsData("Need verified GDP currency, period and an exchange-rate series.")
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.suggest_indicator.return_value = guidance
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.session_state["indicator_name"] = "Existing draft"
            app.session_state["indicator_formula"] = 'series("TP.FDVY01")'
            app.run()
            app.text_area(key="indicator_request").set_value("Assets / GDP with currency conversion")
            button(app, "Search").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertTrue(any("Need verified GDP" in item.value for item in app.info))
            self.assertEqual(app.text_area(key="indicator_formula").value, 'series("TP.FDVY01")')
            app.run()
            self.assertTrue(any("Need verified GDP" in item.value for item in app.info))
            self.assertFalse(self.indicators_path.exists())
            self.assertFalse(any(item.label == "Approve & save indicator" for item in app.button))
            provider.return_value.suggest_indicator.assert_called_once()

    def test_failed_ai_request_cannot_reuse_a_previous_proposal_as_new_success(self):
        proposal = Indicator("Existing", 'series("TP.FDVY01")', "source units", "Verify units.")
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.suggest_indicator.side_effect = [proposal, AIError("Request failed")]
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.text_area(key="indicator_request").set_value("Assets")
            button(app, "Search").click().run()
            self.assertTrue(app.success)
            button(app, "Search").click().run()
        self.assertFalse(app.exception)
        self.assertIn("Request failed", app.error[0].value)
        self.assertFalse(app.success)

    def test_mcp_discovery_adds_verified_metadata_to_ai_catalog_without_loading_observations(self):
        source = DiscoveredSeries("TP.GDP.TEST", "Nominal GDP", "bie_gdp", "ÜÇ AYLIK", "bin TL", {})
        discovery = DiscoveryResult((source,), "Review GDP periods and currency.", limited=True)
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.discover_series.return_value = discovery
            provider.return_value.suggest_indicator.return_value = IndicatorNeedsData("Choose currency conversion.")
            with patch("evdschat.evds.fetch_series") as fetch:
                app = AppTest.from_file(str(DASHBOARD)).run()
                app.text_area(key="indicator_request").set_value("Find GDP for assets/GDP")
                button(app, "Search").click().run()
                button(app, "Find EVDS series via MCP").click().run()
                self.assertFalse(app.exception)
                self.assertTrue(any("budget limit" in item.value for item in app.warning))
                self.assertTrue(any(
                    "TP.GDP.TEST" in frame.value.astype(str).to_numpy()
                    for frame in app.dataframe
                ))
                button(app, "Search").click().run()
                fetch.assert_not_called()
        self.assertFalse(app.exception)
        catalog = provider.return_value.suggest_indicator.call_args.args[1]
        self.assertIn("ÜÇ AYLIK", catalog["TP.GDP.TEST"])
        self.assertIn("bin TL", catalog["TP.GDP.TEST"])
        self.assertIn("not been loaded", catalog["TP.GDP.TEST"])
        self.assertFalse(self.indicators_path.exists())

    def test_one_formula_request_automatically_discovers_and_reconsiders_without_confirmation(self):
        source = DiscoveredSeries("TP.GDP.TEST", "Nominal GDP", "bie_gdp", "ÜÇ AYLIK", "bin TL", {})
        discovery = DiscoveryResult((source,), "Selected nominal GDP.")
        proposal = Indicator("GDP test", 'series("TP.GDP.TEST")', "bin TL", "Source-native GDP.")
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.suggest_indicator.side_effect = [
                IndicatorNeedsData("Need GDP."), proposal,
            ]
            provider.return_value.discover_series.return_value = discovery
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.text_area(key="indicator_request").set_value("Find a GDP indicator")
            with patch("evdschat.indicator_ui.AUTO_DISCOVERY_DEFAULT", True):
                button(app, "Search").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.success)
        self.assertEqual(app.text_area(key="indicator_formula").value, proposal.formula)
        self.assertEqual(provider.return_value.suggest_indicator.call_count, 2)
        provider.return_value.discover_series.assert_called_once_with("Find a GDP indicator")
        self.assertIn("TP.GDP.TEST", provider.return_value.suggest_indicator.call_args.args[1])
        self.assertFalse(self.indicators_path.exists())

    def test_saved_expanders_render_lazily_when_opened(self):
        from evdschat.indicators import save_indicator
        source = SeriesInput("TP.GDP.TEST", "Annual GDP", "YILLIK", "bin TL", "none")
        indicator = Indicator("GDP", 'series("TP.GDP.TEST")', "TRY", "Annual GDP.", CalculationPlan("annual", (source,)))
        runs = self.indicators_path.parent / "runs"
        with patch("evdschat.evds.fetch_series", return_value=pd.DataFrame({"Tarih": [2024, 2025], source.code: [100, 120]})):
            run = calculate_indicator(indicator, pd.Timestamp("2024-01-01").date(), pd.Timestamp("2025-12-31").date(), output_root=runs)
        save_indicator(indicator, self.indicators_path, {source.code}, latest_run=run.directory.name)
        with patch("evdschat.indicator_ui.RUNS_PATH", runs):
            app = AppTest.from_file(str(DASHBOARD)).run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.echarts_chart), 0)
            self.assertEqual(len(app.metric), 0)
            app.session_state["saved-expander-GDP"] = True
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.echarts_chart), 1)
            self.assertGreaterEqual(len(app.metric), 3)
            self.assertEqual(app.metric[0].value, "120,000.00")

    def test_pinned_indicator_renders_in_macro_monitor_board(self):
        from evdschat.indicators import save_indicator, set_indicator_pinned
        source = SeriesInput("TP.GDP.TEST", "Annual GDP", "YILLIK", "bin TL", "none")
        indicator = Indicator("GDP", 'series("TP.GDP.TEST")', "TRY", "Annual GDP.", CalculationPlan("annual", (source,)))
        runs = self.indicators_path.parent / "runs"
        with patch("evdschat.evds.fetch_series", return_value=pd.DataFrame({"Tarih": [2024, 2025], source.code: [100, 120]})):
            run = calculate_indicator(indicator, pd.Timestamp("2024-01-01").date(), pd.Timestamp("2025-12-31").date(), output_root=runs)
        save_indicator(indicator, self.indicators_path, {source.code}, latest_run=run.directory.name)
        set_indicator_pinned(indicator.name, True, self.indicators_path)
        with patch("evdschat.indicator_ui.RUNS_PATH", runs):
            app = AppTest.from_file(str(DASHBOARD)).run()
            self.assertFalse(app.exception)
            # Even with saved expander collapsed, pinned indicator renders live on the Macro Monitor board.
            self.assertEqual(len(app.echarts_chart), 1)
            self.assertEqual(app.metric[0].value, "120,000.00")

    def test_reconnect_button_runs_tcmb_sign_in_and_reports_failure(self):
        from evdschat.evds_mcp import MCPAuthRequired
        with patch("evdschat.evds_mcp.connect") as connect:
            app = AppTest.from_file(str(DASHBOARD)).run()
            connect.assert_not_called()
            button(app, "Reconnect TCMB").click().run()
            connect.assert_called_once()
            self.assertTrue(any("TCMB connected" in item.value for item in app.success))
            connect.side_effect = MCPAuthRequired("TCMB authorization was declined.")
            button(app, "Reconnect TCMB").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("declined" in item.value for item in app.error))

    def test_first_launch_opens_setup_dialog_saves_provider_and_gates_search(self):
        self.status_patcher.stop()
        with tempfile.TemporaryDirectory() as home_dir, patch.dict(
            os.environ,
            {
                "EVDSCHAT_HOME": home_dir,
                "EVDS_API_KEY": "",
                "OPENAI_API_KEY": "",
                "GEMINI_API_KEY": "",
                "AI_PROVIDER": "openai",
                "GEMINI_MODEL": "",
            },
        ), patch("evdschat.ai.get_assistant") as provider:
            app = AppTest.from_file(str(DASHBOARD)).run()
            self.assertFalse(app.exception)
            self.assertTrue(app.session_state["onboarding_seen"])
            self.assertEqual(app.selectbox(key="setup_provider").value, "openai")

            app.selectbox(key="setup_provider").select("gemini").run()
            app.text_input(key="setup_ai_key_gemini").set_value("gem-ui-secret")
            app.text_input(key="setup_evds_key").set_value("evds-ui-secret")
            app.button(key="setup-save").click().run()
            self.assertFalse(app.exception)
            env_text = (Path(home_dir) / ".env").read_text(encoding="utf-8")
            self.assertIn("AI_PROVIDER=gemini", env_text)
            self.assertIn("GEMINI_API_KEY=gem-ui-secret", env_text)
            self.assertIn("EVDS_API_KEY=evds-ui-secret", env_text)
            if os.name == "posix":
                self.assertEqual((Path(home_dir) / ".env").stat().st_mode & 0o777, 0o600)

            app2 = AppTest.from_file(str(DASHBOARD)).run()
            self.assertEqual(app2.text_input(key="setup_evds_key").value, "")
            self.assertEqual(app2.text_input(key="setup_ai_key_gemini").value, "")
            app2.text_area(key="indicator_request").set_value("Annual inflation")
            button(app2, "Search").click().run()
            self.assertFalse(app2.exception)
            provider.assert_not_called()
            self.assertTrue(any("Finish connecting" in item.value for item in app2.info))

    def test_save_and_pin_and_refresh_all_keep_saved_expanders_collapsed(self):
        source = DiscoveredSeries("TP.GDP.TEST", "Annual GDP", "bie_gdp", "YILLIK", "bin TL", {})
        proposal = Indicator(
            "GDP", 'series("TP.GDP.TEST")', "TRY", "Annual GDP.",
            CalculationPlan("annual", (SeriesInput(source.code, source.name, source.frequency, source.unit, "none"),)),
        )
        root = self.indicators_path.parent / "runs"
        def calculate(indicator, start, end, **kwargs):
            return calculate_indicator(indicator, start, end, output_root=root, research=kwargs.get("research"))
        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series",
            return_value=pd.DataFrame({"Tarih": [2024, 2025], source.code: [100, 120]}),
        ) as fetch, patch("evdschat.workflow.calculate_indicator", side_effect=calculate), patch(
            "evdschat.indicator_ui.calculate_indicator", side_effect=calculate,
        ), patch("evdschat.indicator_ui.AUTO_DISCOVERY_DEFAULT", True), patch(
            "evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", True,
        ):
            provider.return_value.discover_series.return_value = DiscoveryResult((source,), "Selected annual GDP.")
            provider.return_value.plan_indicator.return_value = proposal
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.date_input[0].set_value(pd.Timestamp("2024-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2025-12-31").date())
            app.text_area(key="indicator_request").set_value("Annual GDP")
            button(app, "Search").click().run()
            app.button(key="save-and-pin").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(c.key == "monitor-card-GDP" for c in app.get("container")))
            app.button(key="refresh-all").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(fetch.call_count, 2)
            self.assertFalse(app.session_state["reopen_saved_expanders"])

    def test_tcmb_auth_error_shows_inline_recovery_actions(self):
        from evdschat.evds_mcp import MCPAuthRequired
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.suggest_indicator.side_effect = MCPAuthRequired("TCMB sign-in expired.")
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.text_area(key="indicator_request").set_value("Annual inflation")
            button(app, "Search").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any(b.key == "search-error-connect-tcmb" for b in app.button))
        self.assertTrue(any(b.key == "search-error-open-setup" for b in app.button))

    def test_manual_formula_editor_calculates_directly_via_dsl_without_ai(self):
        months = pd.date_range("2022-01-01", "2024-12-01", freq="MS")
        evds_df = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.KKO2.IS.TOP": [75.0 + 0.1 * i for i in range(len(months))],
        })
        meta = {
            "SERIE.CODE": "TP.KKO2.IS.TOP",
            "DATAGROUP.CODE": "bie_kko2",
            "SERIE.NAME": "Manufacturing Capacity Utilization",
            "FREQUENCY.STR": "AYLIK",
            "UNIT": "puan",
        }
        runs = self.indicators_path.parent / "runs"
        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series_metadata", return_value=meta
        ), patch("evdschat.evds.fetch_series", return_value=evds_df), patch(
            "evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", True
        ), patch("evdschat.indicator_ui.RUNS_PATH", runs):
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.date_input[0].set_value(pd.Timestamp("2023-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2024-12-31").date())
            app.text_input(key="indicator_name").set_value("KKO Level")
            app.text_area(key="indicator_formula").set_value('series("TP.KKO2.IS.TOP")')
            button(app, "Validate & preview").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.metric[0].value, "78.50")
            self.assertFalse(button(app, "Approve & save indicator").disabled)
            button(app, "Approve & save indicator").click().run()
        self.assertFalse(app.exception)
        provider.assert_not_called()
        saved_items = load_indicators(self.indicators_path)
        self.assertEqual(len(saved_items), 1)
        self.assertEqual(saved_items[0].name, "KKO Level")
        self.assertIsNotNone(saved_items[0].plan)

    def test_manual_formula_with_new_ticker_ignores_previous_ai_plan(self):
        old_source = SeriesInput("TP.CPI", "CPI", "AYLIK", "index", "none")
        old_ai = Indicator("CPI", 'series("TP.CPI")', "index", "CPI.", CalculationPlan("monthly", (old_source,)))
        fx_df = pd.DataFrame({
            "Tarih": ["01-12-2024", "02-12-2024"],
            "TP.DK.USD.A.YTL": [34.50, 34.75],
        })
        fx_meta = {
            "SERIE.CODE": "TP.DK.USD.A.YTL",
            "DATAGROUP.CODE": "bie_dkdovytl",
            "SERIE.NAME": "(USD) ABD Doları (Döviz Alış)",
            "FREQUENCY.STR": "GÜNLÜK",
            "UNIT": "Türk lirası",
        }
        runs = self.indicators_path.parent / "runs"
        with patch("evdschat.evds.fetch_series_metadata", return_value=fx_meta), patch(
            "evdschat.evds.fetch_series", return_value=fx_df
        ), patch("evdschat.indicator_ui.AUTO_DOWNLOAD_DEFAULT", True), patch(
            "evdschat.indicator_ui.RUNS_PATH", runs
        ):
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.session_state["indicator_ai_result"] = old_ai
            app.run()
            app.date_input[0].set_value(pd.Timestamp("2024-12-01").date())
            app.date_input[1].set_value(pd.Timestamp("2024-12-31").date())
            app.text_input(key="indicator_name").set_value("USD/TRY")
            app.text_area(key="indicator_formula").set_value('series("TP.DK.USD.A.YTL")')
            button(app, "Validate & preview").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertEqual(app.metric[0].value, "34.75")

    def test_formula_playground_runs_multiline_block_and_renders_chart_and_data_without_ai(self):
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        frames = {
            "TP.KKO2.IS.INVE": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.INVE": [76.0 + 0.1 * i for i in range(len(months))],
            }),
            "TP.KKO2.IS.CONS": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.CONS": [74.0 + 0.05 * i for i in range(len(months))],
            }),
        }
        metas = {
            "TP.KKO2.IS.INVE": {
                "SERIE.CODE": "TP.KKO2.IS.INVE", "DATAGROUP.CODE": "bie_kko2",
                "SERIE.NAME": "Investment Goods KKO", "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
            "TP.KKO2.IS.CONS": {
                "SERIE.CODE": "TP.KKO2.IS.CONS", "DATAGROUP.CODE": "bie_kko2",
                "SERIE.NAME": "Consumer Goods KKO", "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
        }
        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series_metadata", side_effect=lambda code: metas[code]
        ), patch(
            "evdschat.evds.fetch_series", side_effect=lambda start, end, *, codes, **kw: frames[codes[0]]
        ):
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.button(key="toggle-playground-hero").click().run()
            app.date_input[0].set_value(pd.Timestamp("2023-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2024-03-31").date())
            app.pills(key="playground_example").set_value("KKO spread").run()
            self.assertIn("TP.KKO2.IS.INVE", app.text_area(key="playground_code").value)
            app.pills(key="playground_insert_fn").set_value("pct_change()").run()
            self.assertIn("pct_change(", app.text_area(key="playground_code").value)
            app.text_area(key="playground_code").set_value(
                'inve = series("TP.KKO2.IS.INVE")\n'
                'spread = inve - series("TP.KKO2.IS.CONS")'
            )
            button(app, "Run formula").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertEqual(len(app.metric), 2)
            self.assertEqual(len(app.echarts_chart), 1)
            self.assertEqual(len(app.get("download_button")), 2)
        provider.assert_not_called()

    def test_formula_playground_and_manual_editor_work_when_tcmb_mcp_is_not_connected(self):
        self.status_patcher.stop()
        disconnected_status = config.Status(
            home=str(self.indicators_path.parent), evds_key=True, openai_key=False, tcmb_connected=False,
            ai_provider="openai", ai_key=False, ai_model="gpt-6-luna",
            provider_keys=(("openai", False), ("gemini", False), ("anthropic", False), ("mistral", False)),
        )
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        frame = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.KKO2.IS.TOP": [75.0 + 0.1 * i for i in range(len(months))],
        })
        meta = {
            "SERIE.CODE": "TP.KKO2.IS.TOP", "DATAGROUP.CODE": "bie_kko2",
            "SERIE.NAME": "Manufacturing Capacity Utilization", "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
        }
        with patch("evdschat.config.status", return_value=disconnected_status), patch(
            "evdschat.ai.get_assistant"
        ) as provider, patch("evdschat.evds_mcp.connect") as connect, patch(
            "evdschat.evds.fetch_series_metadata", return_value=meta
        ), patch("evdschat.evds.fetch_series", return_value=frame):
            app = AppTest.from_file(str(DASHBOARD)).run()
            self.assertFalse(app.exception)
            # Dialog offers direct exit into Formula playground when EVDS key is set without MCP/AI.
            app.button(key="setup-use-playground").click().run()
            self.assertFalse(app.exception)
            app.date_input[0].set_value(pd.Timestamp("2023-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2024-03-31").date())
            app.text_area(key="playground_code").set_value('kko = series("TP.KKO2.IS.TOP")')
            button(app, "Run formula").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertEqual(len(app.metric), 1)
            self.assertEqual(len(app.echarts_chart), 1)
        provider.assert_not_called()
        connect.assert_not_called()

    def test_playground_stays_open_after_expander_opens_it(self):
        app = AppTest.from_file(str(DASHBOARD)).run()
        app.session_state["playground-expander"] = True
        app.run()
        app.run()
        self.assertTrue(app.session_state["playground_open"])
        self.assertIn("playground_code", [t.key for t in app.text_area])

    def test_mcp_failure_during_search_offers_playground_and_keeps_app_functional(self):
        from evdschat.evds_mcp import MCPError

        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        frame = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.KKO2.IS.TOP": [75.0 + 0.1 * i for i in range(len(months))],
        })
        meta = {
            "SERIE.CODE": "TP.KKO2.IS.TOP", "DATAGROUP.CODE": "bie_kko2",
            "SERIE.NAME": "Manufacturing Capacity Utilization", "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
        }
        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series_metadata", return_value=meta
        ), patch("evdschat.evds.fetch_series", return_value=frame):
            provider.return_value.suggest_indicator.side_effect = MCPError("Cannot reach the TCMB MCP server.")
            app = AppTest.from_file(str(DASHBOARD)).run()
            app.text_area(key="indicator_request").set_value("Capacity utilization")
            button(app, "Search").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(b.key == "search-error-open-playground" for b in app.button))
            app.button(key="search-error-open-playground").click().run()
            app.date_input[0].set_value(pd.Timestamp("2023-01-01").date())
            app.date_input[1].set_value(pd.Timestamp("2024-03-31").date())
            app.text_area(key="playground_code").set_value('kko = series("TP.KKO2.IS.TOP")')
            button(app, "Run formula").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertEqual(len(app.metric), 1)


if __name__ == "__main__":
    unittest.main()
