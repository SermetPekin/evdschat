import unittest
from datetime import date
from unittest.mock import patch

import json
import tempfile
from pathlib import Path

import pandas as pd

from evdschat.ai import IndicatorNeedsData
from evdschat.discovery import DiscoveredSeries, DiscoveryResult
from evdschat.indicators import CalculationPlan, Indicator, SeriesInput
from evdschat.workflow import Conversation, run_followup, run_indicator_request

CPI = DiscoveredSeries("TP.CPI", "Genel Endeks", "bie_cpi", "AYLIK", "index", {})
LEVEL = Indicator(
    "CPI", 'series("TP.CPI")', "index", "CPI level.",
    CalculationPlan("monthly", (SeriesInput("TP.CPI", "Genel Endeks", "AYLIK", "index", "none"),), ("Official CPI.",)),
)
CHANGE = Indicator(
    "CPI inflation", 'pct_change(series("TP.CPI"), 12)', "%", "Annual change.",
    CalculationPlan("monthly", LEVEL.plan.inputs, ("Official CPI.",)),
)


class ResearchWorkflowTests(unittest.TestCase):
    def test_no_new_metadata_stops_without_a_third_search_or_second_plan(self):
        source = DiscoveredSeries("TP.CPI", "CPI", "bie_cpi", "AYLIK", "index", {})
        discovery = DiscoveryResult((source,), "CPI found.")
        events = []
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.discover_series.return_value = discovery
            provider.return_value.plan_indicator.return_value = IndicatorNeedsData("Need another source.")
            result = run_indicator_request(
                "CPI", date(2023, 1, 1), date(2025, 12, 31), consent=True, progress=events.append,
            )
        self.assertIsNone(result.calculation)
        self.assertEqual(provider.return_value.discover_series.call_count, 2)
        provider.return_value.plan_indicator.assert_called_once()
        self.assertTrue(any("stopping repeated" in message for message in events))

    def test_engine_limitation_does_not_trigger_more_discovery(self):
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.discover_series.return_value = DiscoveryResult((), "No input needed.")
            provider.return_value.plan_indicator.return_value = IndicatorNeedsData(
                "This transformation is unsupported.", "unsupported_operation",
            )
            result = run_indicator_request("Unsupported operation", date(2023, 1, 1), date(2025, 12, 31), consent=True)
        self.assertEqual(result.proposal.reason, "unsupported_operation")
        provider.return_value.discover_series.assert_called_once()
        provider.return_value.plan_indicator.assert_called_once()

    def test_missing_mcp_unit_is_enriched_before_openai_planning(self):
        source = DiscoveredSeries("TP.CPI", "Genel Endeks", "bie_cpi", "AYLIK", "", {})
        metadata = {
            "SERIE.CODE": source.code, "DATAGROUP.CODE": source.datagroup,
            "SERIE.NAME.ENG": "General Index", "FREQUENCY.STR": "AYLIK",
        }
        with patch("evdschat.ai.get_assistant") as provider, patch(
            "evdschat.discovery.fetch_series_metadata", return_value=metadata,
        ) as fetch:
            provider.return_value.discover_series.return_value = DiscoveryResult((source,), "CPI index.")
            provider.return_value.plan_indicator.return_value = IndicatorNeedsData("Need a different input.")
            run_indicator_request("CPI", date(2023, 1, 1), date(2025, 12, 31), consent=True)
        fetch.assert_called_once_with(source.code, date(2023, 1, 1))
        enriched = provider.return_value.plan_indicator.call_args.args[1][source.code]
        self.assertEqual(enriched.unit, "index")
        self.assertEqual(enriched.unit_origin, "evdspy_series_name")
        self.assertEqual(enriched.evdspy_metadata, metadata)


class FollowUpTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.conversation = Conversation(("CPI level",), LEVEL, DiscoveryResult((CPI,), "CPI found."))

    def test_followup_replans_with_verified_sources_without_new_discovery(self):
        months = pd.date_range("2023-01-01", "2024-12-01", freq="MS")
        response = pd.DataFrame({"Tarih": months.strftime("%Y-%m"), "TP.CPI": range(100, 100 + len(months))})
        with patch("evdschat.ai.get_assistant") as provider, patch("evdschat.evds.fetch_series", return_value=response):
            provider.return_value.plan_indicator.return_value = CHANGE
            result = run_followup(
                "Year-on-year change", self.conversation, date(2024, 1, 1), date(2024, 12, 31),
                consent=True, output_root=self.root,
            )
        provider.return_value.discover_series.assert_not_called()
        revision = provider.return_value.plan_indicator.call_args.kwargs["revision"]
        self.assertEqual(revision["original_question"], "CPI level")
        self.assertEqual(revision["formula"], LEVEL.formula)
        self.assertEqual(result.proposal, CHANGE)
        self.assertEqual(len(result.calculation.values.dropna()), 12)
        research = json.loads((result.calculation.directory / "research.json").read_text(encoding="utf-8"))
        self.assertEqual(research["thread"], ["CPI level", "Year-on-year change"])

    def test_missing_sources_search_starts_from_the_verified_sources(self):
        fx = DiscoveredSeries("TP.DK.USD.A.YTL", "(USD) ABD Doları (Döviz Alış)", "bie_dkdovytl", "GÜNLÜK", "Türk lirası", {})
        with patch("evdschat.ai.get_assistant") as provider:
            provider.return_value.plan_indicator.side_effect = [
                IndicatorNeedsData("Needs a USD/TRY rate."), IndicatorNeedsData("Still unsupported.", "unsupported_operation"),
            ]
            provider.return_value.discover_series.return_value = DiscoveryResult((fx,), "USD rate found.")
            result = run_followup("In USD", self.conversation, date(2024, 1, 1), date(2024, 12, 31), consent=True)
        self.assertIn("Needs a USD/TRY rate.", provider.return_value.discover_series.call_args.args[0])
        planned = provider.return_value.plan_indicator.call_args_list[1]
        self.assertEqual(set(planned.args[1]), {"TP.CPI", fx.code})
        self.assertIn("revision", planned.kwargs)
        self.assertEqual(result.proposal.reason, "unsupported_operation")

    def test_long_followups_are_rejected(self):
        with self.assertRaisesRegex(Exception, "500 characters"):
            run_followup("x" * 501, self.conversation, date(2024, 1, 1), date(2024, 12, 31), consent=True)


if __name__ == "__main__":
    unittest.main()
