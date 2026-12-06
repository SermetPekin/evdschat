import unittest

import pandas as pd

from evdschat.stats import narrative_bullets, summarize_stats


class StatsTests(unittest.TestCase):
    def test_monthly_stats_compute_yoy_saar_momentum_acceleration_and_percentile(self):
        months = pd.date_range("2023-01-01", periods=24, freq="MS")
        # Smooth upward series with stronger pace in final 3 months
        values = pd.Series([100 + i * 1.0 for i in range(21)] + [123.0, 127.0, 132.0], index=months)
        result = summarize_stats(values, "monthly", "index")
        self.assertIsNotNone(result)
        self.assertEqual(result.latest_value, 132.0)
        self.assertAlmostEqual(result.prev_change, 5.0)
        self.assertAlmostEqual(result.yoy_change, 132.0 - 111.0)
        self.assertEqual(result.momentum_short_label, "3m annualized")
        self.assertGreater(result.momentum_short_saar, 30.0)
        self.assertEqual(result.acceleration_label, "Accelerating")
        self.assertAlmostEqual(result.percentile, 100.0)
        bullets = narrative_bullets(result, "index", "monthly")
        self.assertGreaterEqual(len(bullets), 4)
        self.assertTrue(any("Year-on-year" in b for b in bullets))

    def test_missing_calendar_period_leaves_prev_and_yoy_none_without_bridging(self):
        months = pd.to_datetime(["2024-01-01", "2024-02-01", "2024-05-01"])
        values = pd.Series([100.0, 105.0, 120.0], index=months)
        result = summarize_stats(values, "monthly", "index")
        self.assertIsNotNone(result)
        self.assertIsNone(result.prev_change)
        self.assertIsNone(result.yoy_change)
        self.assertIsNone(result.momentum_short_saar)

    def test_rate_units_report_percentage_point_changes_not_pct_of_pct(self):
        months = pd.date_range("2024-01-01", periods=14, freq="MS")
        values = pd.Series([40.0 + i * 0.5 for i in range(14)], index=months)
        result = summarize_stats(values, "monthly", "%")
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result.prev_change, 0.5)
        self.assertIsNone(result.prev_pct)
        self.assertIsNone(result.yoy_pct)
        self.assertIsNone(result.momentum_short_saar)
        bullets = narrative_bullets(result, "%", "monthly")
        self.assertTrue(any("pp" in b for b in bullets))


if __name__ == "__main__":
    unittest.main()
