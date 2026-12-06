import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from evdschat.calculation import calculate_indicator
from evdschat.indicators import (
    CalculationPlan, Indicator, SeriesInput, delete_indicator, export_indicators, get_latest_run_dir,
    import_indicators, load_indicators, save_indicator, update_indicator,
)
from evdschat.saved import latest_run, load_run, prune_runs, refresh_all


SERIES = {
    "TP.FDVY01": "A.Varlıklar-Düzey",
    "TP.FDVY12": "B.Yükümlülükler-Düzey",
    "TP.FDVY37": "C.Net Döviz Pozisyonu-Düzey",
    "TP.FDVY38": "D.Kısa Vadeli Varlıklar-Düzey",
    "TP.FDVY39": "E.Kısa Vadeli Yükümlülükler-Düzey",
    "TP.FDVY40": "F.Kısa Vadeli Net Döviz Pozisyonu-Düzey",
}


GDP = SeriesInput("TP.GDP.TEST", "Annual GDP", "YILLIK", "bin TL", "none")
PLANNED = Indicator("GDP", 'series("TP.GDP.TEST")', "TRY", "Annual GDP.", CalculationPlan("annual", (GDP,)))
MANUAL = Indicator("Net", 'series("TP.FDVY01") - series("TP.FDVY12")', "source units", "Difference.")
RESPONSE = pd.DataFrame({"Tarih": [2024, 2025], GDP.code: [100, 120]})


class LibraryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "indicators.sqlite3"

    def test_edit_rename_delete_and_name_collisions(self):
        save_indicator(PLANNED, self.path, {GDP.code})
        save_indicator(MANUAL, self.path, SERIES)
        renamed = Indicator("Nominal GDP", PLANNED.formula, PLANNED.unit, "Renamed.", PLANNED.plan)
        update_indicator("gdp", renamed, self.path, {GDP.code})
        self.assertEqual([item.name for item in load_indicators(self.path)], ["Net", "Nominal GDP"])
        with self.assertRaisesRegex(ValueError, "already exists"):
            update_indicator("Net", Indicator("nominal gdp", *list(vars(MANUAL).values())[1:]), self.path, SERIES)
        with self.assertRaisesRegex(ValueError, "exactly match"):
            update_indicator("Nominal GDP", Indicator("X", '2 * series("TP.FDVY01")', "TRY", "x", PLANNED.plan), self.path, {GDP.code, "TP.FDVY01"})
        delete_indicator("Net", self.path)
        with self.assertRaisesRegex(ValueError, "No saved indicator"):
            delete_indicator("Net", self.path)
        self.assertEqual(load_indicators(self.path), [renamed])

    def test_export_import_round_trip_skips_existing_and_rejects_invalid_files(self):
        text = export_indicators([PLANNED, MANUAL])
        added, skipped = import_indicators(text, self.path, SERIES)
        self.assertEqual((added, skipped), (["GDP", "Net"], []))
        self.assertEqual(import_indicators(text, self.path, SERIES), ([], ["GDP", "Net"]))
        self.assertEqual(load_indicators(self.path), [PLANNED, MANUAL])
        broken = json.loads(text)
        broken["indicators"][1]["formula"] = '__import__("os")'
        for payload in ("not json", json.dumps({"indicators": []}), json.dumps(broken)):
            with self.subTest(payload=payload[:20]), self.assertRaises(ValueError):
                import_indicators(payload, self.root / "other.sqlite3", SERIES)
        self.assertFalse((self.root / "other.sqlite3").exists())

    def test_latest_matching_run_reloads_without_downloading(self):
        runs = self.root / "runs"
        with patch("evdschat.evds.fetch_series", return_value=RESPONSE):
            first = calculate_indicator(PLANNED, date(2024, 1, 1), date(2025, 12, 31), output_root=runs)
            second = calculate_indicator(PLANNED, date(2024, 1, 1), date(2025, 12, 31), output_root=runs)
        loaded = latest_run(PLANNED, runs)
        self.assertEqual(loaded.directory, max((first, second), key=lambda run: run.retrieved_at).directory)
        self.assertEqual(loaded.indicator, PLANNED)
        pd.testing.assert_series_equal(loaded.values, second.values, check_freq=False)
        self.assertIsNone(latest_run(Indicator("GDP", PLANNED.formula, "TRY", "Other text.", PLANNED.plan), runs))
        (first.directory / "indicator.csv").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            load_run(first.directory)

    def test_refresh_all_recalculates_plans_and_reports_failures(self):
        save_indicator(PLANNED, self.path, {GDP.code})
        save_indicator(MANUAL, self.path, SERIES)
        runs = self.root / "runs"
        with patch("evdschat.evds.fetch_series", return_value=RESPONSE), patch("builtins.print") as printed:
            code = refresh_all(date(2024, 1, 1), date(2025, 12, 31), path=self.path, output_root=runs)
        self.assertEqual(code, 0)
        output = " ".join(str(call.args[0]) for call in printed.call_args_list)
        self.assertIn("GDP: 1.2e+05 TRY (2025-01)", output)
        self.assertIn("Net: skipped", output)
        with patch("evdschat.evds.fetch_series", side_effect=RuntimeError("EVDS down")), patch("builtins.print"):
            self.assertEqual(refresh_all(date(2024, 1, 1), date(2025, 12, 31), path=self.path, output_root=runs), 1)

    def test_latest_run_uses_sqlite_index_without_scanning_and_prunes_old_runs(self):
        runs = self.root / "runs"
        with patch("evdschat.evds.fetch_series", return_value=RESPONSE):
            first = calculate_indicator(PLANNED, date(2024, 1, 1), date(2025, 12, 31), output_root=runs)
            second = calculate_indicator(PLANNED, date(2024, 1, 1), date(2025, 12, 31), output_root=runs)
            third = calculate_indicator(PLANNED, date(2024, 1, 1), date(2025, 12, 31), output_root=runs)
        save_indicator(PLANNED, self.path, {GDP.code}, latest_run=third.directory.name)
        self.assertEqual(get_latest_run_dir(PLANNED.name, self.path), third.directory.name)
        with patch.object(Path, "iterdir", side_effect=AssertionError("should not scan when indexed")):
            loaded = latest_run(PLANNED, runs, db_path=self.path)
        self.assertEqual(loaded.directory, third.directory)
        # Dry-run keeps files on disk; real prune removes the oldest run while keeping pinned latest.
        (runs / ".pending-staging").mkdir()
        (runs / "corrupt").mkdir()
        preview = prune_runs(keep=2, root=runs, db_path=self.path, dry_run=True)
        self.assertEqual((preview.kept, preview.removed, preview.skipped), (2, 1, 1))
        self.assertTrue(first.directory.exists())
        done = prune_runs(keep=2, root=runs, db_path=self.path, dry_run=False)
        self.assertEqual((done.kept, done.removed, done.skipped), (2, 1, 1))
        self.assertGreater(done.freed_bytes, 0)
        self.assertFalse(first.directory.exists())
        self.assertTrue(second.directory.exists() and third.directory.exists())
        self.assertTrue((runs / ".pending-staging").exists() and (runs / "corrupt").exists())
        with self.assertRaises(ValueError):
            prune_runs(keep=0, root=runs)
        # Editing an indicator clears the stale latest_run pointer.
        edited = Indicator(PLANNED.name, PLANNED.formula, PLANNED.unit, "Updated.", PLANNED.plan)
        update_indicator(PLANNED.name, edited, self.path, {GDP.code})
        self.assertIsNone(get_latest_run_dir(PLANNED.name, self.path))


if __name__ == "__main__":
    unittest.main()
