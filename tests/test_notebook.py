import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from evdschat import cli, config, dsl, notebook as nb_mod
from evdschat.calculation import calculate_indicator
from evdschat.discovery import DiscoveredSeries, DiscoveryResult
from evdschat.indicators import CalculationPlan, Indicator, SeriesInput, save_indicator

DASHBOARD = Path(__file__).resolve().parents[1] / "src" / "evdschat" / "app" / "dashboard.py"


class NotebookEngineTests(unittest.TestCase):
    def test_dsl_calc_chains_upstream_external_series_with_evds_and_standalone(self):
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        upstream_cpi = pd.Series([50.0 + i for i in range(len(months))], index=months, name="cpi_yoy")
        policy_df = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.POLICY": [55.0 + 0.5 * i for i in range(len(months))],
        })
        policy_meta = {
            "SERIE.CODE": "TP.POLICY",
            "SERIE.NAME": "Policy Rate",
            "FREQUENCY.STR": "AYLIK",
            "UNIT": "%",
        }
        with patch("evdschat.paths.load_env"), patch(
            "evdschat.evds.fetch_series_metadata", return_value=policy_meta
        ), patch("evdschat.evds.fetch_series", return_value=policy_df) as fetch_evds:
            # Combine live EVDS series with upstream notebook variable
            combined = dsl.calc(
                'real_rate = series("TP.POLICY") - cpi_yoy',
                start=date(2023, 1, 1),
                end=date(2024, 3, 31),
                external_series={"cpi_yoy": upstream_cpi},
                external_units={"cpi_yoy": "%"},
                external_frequencies={"cpi_yoy": "monthly"},
            )
            self.assertEqual(fetch_evds.call_count, 1)
            self.assertAlmostEqual(float(combined.series["real_rate"].iloc[0]), 5.0)
            self.assertAlmostEqual(float(combined.series["real_rate"].iloc[-1]), -2.0)

            # Pure upstream transformation makes ZERO EVDS calls
            smoothed = dsl.calc(
                "cpi_3m = rolling_mean(cpi_yoy, 3)",
                start=date(2023, 1, 1),
                end=date(2024, 3, 31),
                external_series={"cpi_yoy": upstream_cpi},
                external_units={"cpi_yoy": "%"},
                external_frequencies={"cpi_yoy": "monthly"},
            )
            self.assertEqual(fetch_evds.call_count, 1)
            self.assertAlmostEqual(float(smoothed.series["cpi_3m"].dropna().iloc[0]), 51.0)

    def test_notebook_save_load_list_delete_and_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "notebooks"
            doc = nb_mod.starter_template("Zero-AI Macro Brief (Chained)")
            saved_path = nb_mod.save_notebook(doc, root=root)
            self.assertTrue(saved_path.is_file())

            listed = nb_mod.list_notebooks(root=root)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0][0], doc.name)

            reloaded = nb_mod.load_notebook(saved_path)
            self.assertEqual(reloaded.name, doc.name)
            self.assertEqual([c.kind for c in reloaded.cells], [c.kind for c in doc.cells])
            self.assertEqual([c.content for c in reloaded.cells], [c.content for c in doc.cells])

            # Export to Jupyter .ipynb (nbformat 4.5) and Markdown
            ipynb_text = nb_mod.export_ipynb(doc, {}, start=date(2023, 1, 1), end=date(2024, 12, 31))
            parsed_nb = json.loads(ipynb_text)
            self.assertEqual(parsed_nb["nbformat"], 4)
            self.assertEqual(parsed_nb["nbformat_minor"], 5)
            self.assertGreaterEqual(len(parsed_nb["cells"]), len(doc.cells) + 2)
            setup_src = "".join(parsed_nb["cells"][1]["source"])
            self.assertIn("from evdschat import calc, series, pct_change, rolling_mean", setup_src)
            self.assertNotIn("notebook_vars", setup_src)
            code_sources = ["".join(c["source"]) for c in parsed_nb["cells"] if c["cell_type"] == "code"]
            # Every generated code cell must be valid Python and free of triple-quoted DSL wrappers
            import ast
            for src in code_sources:
                ast.parse(src, mode="exec")
                self.assertNotIn('"""', src)

            md_text = nb_mod.export_markdown(doc, {}, start=date(2023, 1, 1), end=date(2024, 12, 31))
            self.assertIn(f"# {doc.name}", md_text)
            self.assertIn("TP.KKO2.IS.INVE", md_text)

            nb_mod.delete_notebook(saved_path, root=root)
            self.assertEqual(nb_mod.list_notebooks(root=root), [])

            # Refuses deleting paths outside notebooks directory
            outside = Path(directory) / "other.evdsnb.json"
            outside.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                nb_mod.delete_notebook(outside, root=root)

    def test_exported_ipynb_dsl_cells_execute_sequentially_with_chaining(self):
        doc = nb_mod.Notebook(
            name="Chained Export Check",
            cells=[
                nb_mod.new_cell(
                    "formula",
                    title="kko_sectors",
                    content='kko_inv = series("TP.KKO2.IS.INVE")\nkko_cons = series("TP.KKO2.IS.CONS")',
                ),
                nb_mod.new_cell(
                    "formula",
                    title="kko_spread",
                    content="spread = kko_inv - kko_cons\nspread_3m = rolling_mean(spread, 3)",
                ),
            ],
        )
        ipynb_text = nb_mod.export_ipynb(doc, {}, start=date(2023, 1, 1), end=date(2024, 3, 31))
        parsed_nb = json.loads(ipynb_text)
        code_cells = ["".join(c["source"]) for c in parsed_nb["cells"] if c["cell_type"] == "code"]

        months = pd.date_range("2022-01-01", "2024-03-01", freq="MS")
        frames = {
            "TP.KKO2.IS.INVE": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.INVE": [76.0 + 0.2 * i for i in range(len(months))],
            }),
            "TP.KKO2.IS.CONS": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.CONS": [72.0 + 0.1 * i for i in range(len(months))],
            }),
        }
        metas = {
            "TP.KKO2.IS.INVE": {
                "SERIE.CODE": "TP.KKO2.IS.INVE", "SERIE.NAME": "Investment KKO",
                "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
            "TP.KKO2.IS.CONS": {
                "SERIE.CODE": "TP.KKO2.IS.CONS", "SERIE.NAME": "Consumer KKO",
                "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
        }
        ns: dict = {}
        with patch("evdschat.paths.load_env"), patch(
            "evdschat.evds.fetch_series_metadata", side_effect=lambda code: metas[code]
        ), patch(
            "evdschat.evds.fetch_series", side_effect=lambda start, end, *, codes, **kw: frames[codes[0]]
        ), patch.object(pd.DataFrame, "plot", return_value=None):
            for src in code_cells:
                exec(compile(src, "<exported_ipynb>", "exec"), ns)
        self.assertIn("kko_sectors", ns)
        self.assertIn("kko_spread", ns)
        self.assertEqual(list(ns["kko_spread"].frame.columns), ["spread", "spread_3m"])
        self.assertEqual(len(ns["kko_spread"].frame.dropna()), 15)

    def test_windows_reserved_names_turkish_unicode_and_crlf_line_endings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "notebooks"
            for tricky_name in ("CON", "AUX", "NUL", "COM1", "LPT1", "../../escape", "Türkiye Enflasyon & Döviz (2026)"):
                doc = nb_mod.Notebook(
                    name=tricky_name,
                    cells=[
                        nb_mod.new_cell("markdown", content="### Başlık\r\nTürkçe notlar: ğüşıöç"),
                        nb_mod.new_cell(
                            "formula",
                            title="enflasyon",
                            content='# Yıllık değişim\r\nx = series("TP.KKO2.IS.TOP")\r\ny = rolling_mean(x, 3)\r\n',
                        ),
                    ],
                )
                saved_path = nb_mod.save_notebook(doc, root=root)
                self.assertTrue(saved_path.is_file())
                self.assertEqual(saved_path.parent.resolve(), root.resolve())
                # Reserved Windows device stems must be prefixed safely
                stem = saved_path.name.removesuffix(nb_mod.NOTEBOOK_SUFFIX).lower()
                self.assertNotIn(stem, nb_mod._WINDOWS_RESERVED_STEMS)
                reloaded = nb_mod.load_notebook(saved_path)
                self.assertEqual(reloaded.name, tricky_name)
                self.assertIn("ğüşıöç", reloaded.cells[0].content)

                # Exported .ipynb must use clean LF line endings (no \r) and valid Python
                ipynb_text = nb_mod.export_ipynb(reloaded, {}, start=date(2023, 1, 1), end=date(2024, 12, 31))
                parsed = json.loads(ipynb_text)
                for cell in parsed["cells"]:
                    joined = "".join(cell["source"])
                    self.assertNotIn("\r", joined)
                    if cell["cell_type"] == "code":
                        import ast
                        ast.parse(joined, mode="exec")

    def test_export_ipynb_handles_executed_and_unexecuted_questions_and_saved_cells(self):
        fx_input = SeriesInput("TP.DK.USD.A.YTL", "(USD) ABD Doları", "GÜNLÜK", "Türk lirası", "last")
        ind = Indicator(
            "USD/TRY", 'series("TP.DK.USD.A.YTL")', "TRY/USD", "Monthly USD/TRY.",
            CalculationPlan("monthly", (fx_input,)),
        )
        months = pd.date_range("2024-01-01", "2024-03-01", freq="MS")
        from evdschat.calculation import CalculationResult

        fake_calc = CalculationResult(
            indicator=ind,
            raw={},
            aligned=pd.DataFrame({"period": months, "TP.DK.USD.A.YTL": [30.0, 31.0, 32.0]}),
            values=pd.Series([30.0, 31.0, 32.0], index=months, name="value"),
            warnings=[],
            retrieved_at="2026-01-01T00:00:00+00:00",
            start=date(2024, 1, 1),
            end=date(2024, 3, 31),
        )
        q_done = nb_mod.new_cell("question", title="usd_try", content="Monthly USD/TRY rate")
        q_pending = nb_mod.new_cell("question", title="cpi_yoy", content="Annual CPI inflation")
        f_chain_ask = nb_mod.new_cell("formula", title="cpi_smooth", content="smooth = rolling_mean(cpi_yoy, 3)")
        s_cell = nb_mod.new_cell("saved", title="saved_fx", content="USD/TRY")
        doc = nb_mod.Notebook(name="Mixed Export", cells=[q_done, q_pending, f_chain_ask, s_cell])
        outputs = {
            q_done.id: nb_mod.CellOutput(kind="question", status="ok", calculation=fake_calc, execution_count=1),
        }
        ipynb_text = nb_mod.export_ipynb(
            doc, outputs, start=date(2024, 1, 1), end=date(2024, 3, 31), saved_indicators={"USD/TRY": ind},
        )
        parsed = json.loads(ipynb_text)
        code_cells = ["".join(c["source"]) for c in parsed["cells"] if c["cell_type"] == "code"]
        import ast
        for src in code_cells:
            ast.parse(src, mode="exec")
        # Setup imports only symbols referenced at Python level (ask, calc, series — no unused imports)
        self.assertIn("from evdschat import ask, calc, series", code_cells[0])
        # Executed question cell exports reproducible zero-AI DSL with unit_overrides
        self.assertIn('series("TP.DK.USD.A.YTL", agg="last")', code_cells[1])
        self.assertIn("unit_overrides", code_cells[1])
        # Unexecuted question cell exports ask(...)
        self.assertIn('ask(\'Annual CPI inflation\'', code_cells[2])
        # Formula chaining off unexecuted ask() passes external_series
        self.assertIn("rolling_mean(cpi_yoy, 3)", code_cells[3])
        self.assertIn("external_series={'cpi_yoy': cpi_yoy}", code_cells[3])
        # Saved indicator cell exports reproducible DSL
        self.assertIn('series("TP.DK.USD.A.YTL", agg="last")', code_cells[4])

    def test_cli_notebook_command_sets_start_page_env(self):
        with patch("evdschat.cli.subprocess.call", return_value=0) as call:
            code = cli.main(["notebook", "--port", "8509"])
        self.assertEqual(code, 0)
        self.assertEqual(call.call_args.kwargs["env"]["EVDSCHAT_START_PAGE"], "notebook")
        self.assertIn("--server.port=8509", call.call_args.args[0])


class NotebookAppTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.indicators_path = self.root / "indicators.sqlite3"
        self.runs_path = self.root / "runs"
        self.notebooks_path = self.root / "notebooks"

        for target, value in (
            ("evdschat.indicator_ui.INDICATORS_PATH", self.indicators_path),
            ("evdschat.indicator_ui.RUNS_PATH", self.runs_path),
            ("evdschat.notebook_ui.INDICATORS_PATH", self.indicators_path),
            ("evdschat.notebook_ui.RUNS_PATH", self.runs_path),
        ):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        nb_dir_patch = patch("evdschat.notebook.notebooks_dir", return_value=self.notebooks_path)
        nb_dir_patch.start()
        self.addCleanup(nb_dir_patch.stop)

        ready_status = config.Status(
            home=directory.name, evds_key=True, openai_key=True, tcmb_connected=True,
            ai_provider="openai", ai_key=True, ai_model="gpt-6-luna",
            provider_keys=(("openai", True), ("gemini", False), ("anthropic", False), ("mistral", False)),
        )
        self.status_patcher = patch("evdschat.config.status", return_value=ready_status)
        self.status_patcher.start()
        self.addCleanup(self.status_patcher.stop)

    def test_notebook_runs_sequential_question_and_chained_formula_cells(self):
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        source = DiscoveredSeries("TP.CPI.TEST", "CPI YoY", "bie_cpi", "AYLIK", "%", {})
        proposal = Indicator(
            "CPI YoY", 'series("TP.CPI.TEST")', "%", "Annual CPI.",
            CalculationPlan("monthly", (SeriesInput(source.code, source.name, source.frequency, source.unit, "none"),)),
        )
        cpi_df = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.CPI.TEST": [40.0 + i for i in range(len(months))],
        })
        policy_df = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.POLICY": [50.0 + 0.5 * i for i in range(len(months))],
        })
        policy_meta = {
            "SERIE.CODE": "TP.POLICY",
            "SERIE.NAME": "Policy Rate",
            "FREQUENCY.STR": "AYLIK",
            "UNIT": "%",
        }

        def fake_fetch(start, end, *, codes=None, **kw):
            return cpi_df if codes[0] == "TP.CPI.TEST" else policy_df

        def calculate(indicator, start, end, **kwargs):
            return calculate_indicator(indicator, start, end, output_root=self.runs_path, research=kwargs.get("research"))

        with patch.dict(os.environ, {"EVDSCHAT_START_PAGE": "notebook"}), patch(
            "evdschat.ai.get_assistant"
        ) as provider, patch(
            "evdschat.evds.fetch_series", side_effect=fake_fetch
        ), patch(
            "evdschat.evds.fetch_series_metadata", return_value=policy_meta
        ), patch(
            "evdschat.workflow.calculate_indicator", side_effect=calculate
        ):
            provider.return_value.discover_series.return_value = DiscoveryResult((source,), "Found CPI.")
            provider.return_value.plan_indicator.return_value = proposal

            app = AppTest.from_file(str(DASHBOARD), default_timeout=15).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.title[0].value, "EVDS:primary[Notebook]")

            doc = app.session_state["nb_doc"]
            # Replace cell 2 (Formula) to chain off cell 1's exported `cpi_yoy` variable!
            formula_cell = doc.cells[2]
            app.date_input[0].set_value(date(2023, 1, 1))
            app.date_input[1].set_value(date(2024, 3, 31))
            app.text_area(key=f"nb_cell_content_{formula_cell.id}").set_value(
                'real_rate = series("TP.POLICY") - cpi_yoy'
            )
            app.button(key="nb-run-all").click().run()

            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            outputs = app.session_state["nb_outputs"]
            q_cell = doc.cells[1]
            self.assertEqual(outputs[q_cell.id].status, "ok")
            self.assertIn("cpi_yoy", outputs[q_cell.id].exported_vars)
            self.assertEqual(outputs[formula_cell.id].status, "ok")
            self.assertIn("real_rate", outputs[formula_cell.id].exported_vars)
            # Latest: policy 50 + 0.5*14 = 57.0, cpi 40 + 14 = 54.0 -> real_rate = 3.0
            self.assertAlmostEqual(float(outputs[formula_cell.id].exported_vars["real_rate"].iloc[-1]), 3.0)
            self.assertEqual(len(app.echarts_chart), 2)

    def test_notebook_add_cells_and_run_zero_ai_chain_without_mcp(self):
        self.status_patcher.stop()
        disconnected = config.Status(
            home=str(self.root), evds_key=True, openai_key=False, tcmb_connected=False,
            ai_provider="openai", ai_key=False, ai_model="gpt-6-luna",
            provider_keys=(("openai", False), ("gemini", False), ("anthropic", False), ("mistral", False)),
        )
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        frames = {
            "TP.KKO2.IS.INVE": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.INVE": [76.0 + 0.2 * i for i in range(len(months))],
            }),
            "TP.KKO2.IS.CONS": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.CONS": [72.0 + 0.1 * i for i in range(len(months))],
            }),
        }
        metas = {
            "TP.KKO2.IS.INVE": {
                "SERIE.CODE": "TP.KKO2.IS.INVE", "SERIE.NAME": "Investment KKO",
                "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
            "TP.KKO2.IS.CONS": {
                "SERIE.CODE": "TP.KKO2.IS.CONS", "SERIE.NAME": "Consumer KKO",
                "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
        }
        # Save one indicator to test Saved indicator cell too
        saved_ind = Indicator(
            "Investment KKO", 'series("TP.KKO2.IS.INVE")', "points", "Saved KKO.",
            CalculationPlan("monthly", (SeriesInput("TP.KKO2.IS.INVE", "Investment KKO", "AYLIK", "puan", "none"),)),
        )
        save_indicator(saved_ind, self.indicators_path, {"TP.KKO2.IS.INVE"})

        with patch.dict(os.environ, {"EVDSCHAT_START_PAGE": "notebook"}), patch(
            "evdschat.config.status", return_value=disconnected
        ), patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.evds.fetch_series_metadata", side_effect=lambda code: metas[code]
        ), patch(
            "evdschat.evds.fetch_series", side_effect=lambda start, end, *, codes, **kw: frames[codes[0]]
        ):
            app = AppTest.from_file(str(DASHBOARD), default_timeout=15).run()
            self.assertFalse(app.exception)
            # Load Blank template, add Saved indicator cell + chained Formula cell + Note cell
            app.button(key="nb-tmpl-Blank").click().run()
            app.button(key="nb-add-saved").click().run()
            app.button(key="nb-add-note" if any(b.key == "nb-add-note" for b in app.button) else "nb-add-markdown").click().run()
            doc = app.session_state["nb_doc"]
            self.assertEqual([c.kind for c in doc.cells], ["formula", "saved", "markdown"])

            app.date_input[0].set_value(date(2023, 1, 1))
            app.date_input[1].set_value(date(2024, 3, 31))
            app.text_area(key=f"nb_cell_content_{doc.cells[0].id}").set_value(
                'cons = series("TP.KKO2.IS.CONS")'
            )
            app.button(key=f"nb-run-{doc.cells[0].id}").click().run()
            app.button(key=f"nb-run-{doc.cells[1].id}").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            outputs = app.session_state["nb_outputs"]
            self.assertEqual(outputs[doc.cells[0].id].status, "ok")
            self.assertEqual(outputs[doc.cells[1].id].status, "ok")
        provider.assert_not_called()

    def test_ready_formula_buttons_and_upstream_var_pills_insert_into_matching_cell(self):
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        frames = {
            "TP.KKO2.IS.INVE": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.INVE": [76.0 + 0.2 * i for i in range(len(months))],
            }),
            "TP.KKO2.IS.CONS": pd.DataFrame({
                "Tarih": months.strftime("%Y-%m"),
                "TP.KKO2.IS.CONS": [72.0 + 0.1 * i for i in range(len(months))],
            }),
        }
        metas = {
            "TP.KKO2.IS.INVE": {
                "SERIE.CODE": "TP.KKO2.IS.INVE", "SERIE.NAME": "Investment KKO",
                "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
            "TP.KKO2.IS.CONS": {
                "SERIE.CODE": "TP.KKO2.IS.CONS", "SERIE.NAME": "Consumer KKO",
                "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
            },
        }
        with patch.dict(os.environ, {"EVDSCHAT_START_PAGE": "notebook"}), patch(
            "evdschat.evds.fetch_series_metadata", side_effect=lambda code: metas[code]
        ), patch(
            "evdschat.evds.fetch_series", side_effect=lambda start, end, *, codes, **kw: frames[codes[0]]
        ):
            app = AppTest.from_file(str(DASHBOARD), default_timeout=15).run()
            app.button(key="nb-tmpl-Blank").click().run()
            app.button(key="nb-add-formula").click().run()
            doc = app.session_state["nb_doc"]
            cell1, cell2 = doc.cells[0], doc.cells[1]

            # Ready function chip in cell 2 targets ONLY cell 2
            app.pills(key=f"nb_insert_fn_{cell2.id}").set_value("pct_change()").run()
            self.assertEqual(app.text_area(key=f"nb_cell_content_{cell1.id}").value, "")
            self.assertIn("pct_change(", app.text_area(key=f"nb_cell_content_{cell2.id}").value)

            # Ready snippet in cell 1 targets ONLY cell 1
            app.pills(key=f"nb_example_{cell1.id}").set_value("KKO spread").run()
            self.assertIn("TP.KKO2.IS.INVE", app.text_area(key=f"nb_cell_content_{cell1.id}").value)
            self.assertNotIn("TP.KKO2.IS.INVE", app.text_area(key=f"nb_cell_content_{cell2.id}").value)

            # Run cell 1, then click upstream variable pill in cell 2 -> inserts `spread` into cell 2
            app.date_input[0].set_value(date(2023, 1, 1))
            app.date_input[1].set_value(date(2024, 3, 31))
            app.button(key=f"nb-run-{cell1.id}").click().run()
            app.pills(key=f"nb_insert_var_{cell2.id}").set_value("spread").run()
            self.assertFalse(app.exception)
            self.assertIn("spread", app.text_area(key=f"nb_cell_content_{cell2.id}").value)

    def test_notebook_save_reload_clear_and_error_isolation_in_run_all(self):
        self.status_patcher.stop()
        disconnected = config.Status(
            home=str(self.root), evds_key=True, openai_key=False, tcmb_connected=False,
            ai_provider="openai", ai_key=False, ai_model="gpt-6-luna",
            provider_keys=(("openai", False), ("gemini", False), ("anthropic", False), ("mistral", False)),
        )
        months = pd.date_range("2023-01-01", "2024-03-01", freq="MS")
        frame = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            "TP.KKO2.IS.TOP": [75.0 + 0.1 * i for i in range(len(months))],
        })
        meta = {
            "SERIE.CODE": "TP.KKO2.IS.TOP", "SERIE.NAME": "Total KKO",
            "FREQUENCY.STR": "AYLIK", "UNIT": "puan",
        }
        with patch.dict(os.environ, {"EVDSCHAT_START_PAGE": "notebook"}), patch(
            "evdschat.config.status", return_value=disconnected
        ), patch("evdschat.evds.fetch_series_metadata", return_value=meta), patch(
            "evdschat.evds.fetch_series", return_value=frame
        ):
            app = AppTest.from_file(str(DASHBOARD), default_timeout=15).run()
            # Default notebook has [markdown, question, formula]; replace formula with simple non-SA expr
            doc = app.session_state["nb_doc"]
            q_cell, f_cell = doc.cells[1], doc.cells[2]
            app.text_input(key="nb_title_input").set_value("My Saved Brief")
            app.date_input[0].set_value(date(2023, 1, 1))
            app.date_input[1].set_value(date(2024, 3, 31))
            app.text_area(key=f"nb_cell_content_{f_cell.id}").set_value('kko = series("TP.KKO2.IS.TOP")')
            # Run all: question cell fails gracefully (no MCP/AI), formula cell STILL succeeds!
            app.button(key="nb-run-all").click().run()
            self.assertFalse(app.exception)
            outputs = app.session_state["nb_outputs"]
            self.assertEqual(outputs[q_cell.id].status, "error")
            self.assertEqual(outputs[f_cell.id].status, "ok")

            # Save locally, clear outputs, switch to Blank, then reopen saved notebook
            app.button(key="nb-save-local").click().run()
            self.assertEqual(len(nb_mod.list_notebooks(self.notebooks_path)), 1)
            app.button(key="nb-clear-outputs").click().run()
            self.assertEqual(app.session_state["nb_outputs"], {})
            app.button(key="nb-tmpl-Blank").click().run()
            self.assertEqual(len(app.session_state["nb_doc"].cells), 1)
            saved_file = nb_mod.list_notebooks(self.notebooks_path)[0][1].name
            app.button(key=f"nb-open-{saved_file}").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["nb_doc"].name, "My Saved Brief")
            self.assertEqual(len(app.session_state["nb_doc"].cells), 3)
            # Export download buttons exist (.ipynb, .md, .evdsnb.json)
            dl_keys = {item.key for item in app.get("download_button")}
            self.assertTrue({"nb-export-ipynb", "nb-export-md", "nb-export-json"}.issubset(dl_keys))


if __name__ == "__main__":
    unittest.main()
