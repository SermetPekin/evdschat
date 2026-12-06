import json
import tempfile
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from evdschat import report
from evdschat.calculation import calculate_indicator
from evdschat.indicators import CalculationPlan, Indicator, SeriesInput

GDP = SeriesInput("TP.GDP.TEST", "Annual GDP <total>", "YILLIK", "bin TL", "none")
INDICATOR = Indicator(
    "GDP <script>", 'series("TP.GDP.TEST")', "TRY", "Annual GDP & more.",
    CalculationPlan("annual", (GDP,), assumptions=("Nominal, current prices.",)),
)


class ReportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        with patch("evdschat.evds.fetch_series", return_value=pd.DataFrame({"Tarih": [2024, 2025], GDP.code: [100, 120]})):
            self.result = calculate_indicator(
                INDICATOR, date(2024, 1, 1), date(2025, 12, 31), output_root=Path(directory.name),
                research={"question": "How big is GDP?", "discovery": {}},
            )

    def test_html_is_escaped_and_includes_question_sources_and_values(self):
        page = report.html_report(self.result)
        self.assertNotIn("<script>", page)
        self.assertIn("GDP &lt;script&gt;", page)
        self.assertIn("How big is GDP?", page)
        self.assertIn("Annual GDP &lt;total&gt;", page)
        self.assertIn("120,000.0000", page)
        self.assertIn("Nominal, current prices.", page)

    def test_markdown_lists_formula_assumptions_and_sources(self):
        text = report.markdown(self.result)
        self.assertIn('- **Formula:** `series("TP.GDP.TEST")`', text)
        self.assertIn("| TP.GDP.TEST | Annual GDP <total> | YILLIK | bin TL | TRY | 1000.0 | none |", text)

    def test_workbook_has_values_methodology_sources_inputs_and_native_data(self):
        sheets = pd.read_excel(BytesIO(report.workbook(self.result)), sheet_name=None)
        self.assertEqual(list(sheets), ["Indicator", "Methodology", "Sources", "Aligned inputs", "TP.GDP.TEST"])
        self.assertEqual(sheets["Indicator"]["TRY"].tolist(), [100000.0, 120000.0])
        self.assertIn("How big is GDP?", sheets["Methodology"]["Value"].tolist())

    def test_sheet_names_are_valid_and_unique(self):
        used = set()
        names = [report._sheet("A/B:C" * 10, used) for _ in range(3)]
        self.assertTrue(all(len(name) <= 31 and "/" not in name for name in names))
        self.assertEqual(len({name.casefold() for name in names}), 3)

    def test_python_script_and_notebook_are_human_readable_and_execute_identically(self):
        import ast
        script = report.python_script(self.result)
        ast.parse(script)
        self.assertIn("from evdspy import get_series", script)
        self.assertNotIn("json.loads", script)
        self.assertNotIn("from evdschat.calculation", script)
        self.assertIn("TP.GDP.TEST", script)
        self.assertIn("* 1_000", script)
        # Execute the generated script standalone with mocked evdspy.get_series and compare values!
        ns: dict = {}
        with patch("evdspy.get_series", return_value=pd.DataFrame({"Tarih": [2024, 2025], GDP.code: [100, 120]})):
            exec(compile(script, "<generated>", "exec"), ns)
            df = ns["run"](date(2024, 1, 1), date(2024, 1, 1), date(2025, 12, 31))
        self.assertEqual(df[INDICATOR.name].tolist(), [100_000.0, 120_000.0])

        nb = json.loads(report.notebook(self.result))
        self.assertEqual(nb["nbformat"], 4)
        self.assertGreaterEqual(len(nb["cells"]), 5)
        code_cells = [cell for cell in nb["cells"] if cell["cell_type"] == "code"]
        self.assertEqual(len(code_cells), 4)
        for cell in code_cells:
            ast.parse("".join(cell["source"]))
        combined = "\n".join("".join(cell["source"]) for cell in code_cells)
        self.assertIn("from evdspy import get_series", combined)
        self.assertNotIn("json.loads", combined)

    def test_seasonal_python_script_uses_demetrapy_directly_and_matches_engine(self):
        import ast
        import numpy as np
        from evdschat import seasonal
        if seasonal.unavailable_reason():
            self.skipTest("demetrapy/Java not available")
        vis = SeriesInput("TP.TUR.VIS", "Foreign visitors", "AYLIK", "Kişi", "none")
        sa_ind = Indicator(
            "Seasonally adjusted visitors", 'sa(series("TP.TUR.VIS"))', "person",
            "Monthly visitors adjusted with TRAMO/SEATS via demetrapy.",
            CalculationPlan("monthly", (vis,)),
        )
        months = pd.date_range("2015-01-01", "2022-12-01", freq="MS")
        steps = np.arange(len(months))
        raw_df = pd.DataFrame({
            "Tarih": months.strftime("%Y-%m"),
            vis.code: 1_000_000 + steps * 5_000 + 200_000 * np.sin(2 * np.pi * steps / 12),
        })
        with tempfile.TemporaryDirectory() as directory:
            with patch("evdschat.evds.fetch_series", return_value=raw_df):
                sa_result = calculate_indicator(
                    sa_ind, date(2018, 1, 1), date(2022, 12, 31), output_root=Path(directory),
                )
        script = report.python_script(sa_result)
        ast.parse(script)
        self.assertIn("from evdspy import get_series", script)
        self.assertIn("from demetrapy import TramoSeatsConfig, X13Config, adjust_dataframe", script)
        self.assertIn("seasonal_adjust(", script)
        self.assertNotIn("json.loads", script)
        ns: dict = {}
        with patch("evdspy.get_series", return_value=raw_df):
            exec(compile(script, "<generated-sa>", "exec"), ns)
            df = ns["run"](date(2015, 1, 1), date(2018, 1, 1), date(2022, 12, 31))
        self.assertIn("Unadjusted (raw)", df.columns)
        pd.testing.assert_series_equal(
            df[sa_ind.name].reset_index(drop=True),
            sa_result.values.reset_index(drop=True),
            check_names=False,
            rtol=1e-6,
        )


if __name__ == "__main__":
    unittest.main()
