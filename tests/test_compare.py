import unittest

import pandas as pd

from evdschat.compare import compare


def series(dates, values):
    return pd.Series(values, index=pd.DatetimeIndex(pd.to_datetime(dates), name="period"), name="value")


class CompareTests(unittest.TestCase):
    def test_mixed_frequencies_join_without_filling(self):
        monthly = series(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"], [1.0, 2.0, 3.0, 4.0])
        quarterly = series(["2024-01-01", "2024-04-01"], [10.0, 20.0])
        result = compare({"M": (monthly, "TRY"), "Q": (quarterly, "%")}, indexed=False)
        self.assertEqual(len(result.frame), 4)
        self.assertEqual(int(result.frame["Q"].isna().sum()), 2)
        self.assertEqual(result.units, {"M": "TRY", "Q": "%"})

    def test_indexing_uses_first_common_period_and_drops_nonpositive_bases(self):
        first = series(["2023-12-01", "2024-01-01", "2024-02-01"], [50.0, 200.0, 300.0])
        second = series(["2024-01-01", "2024-02-01"], [4.0, 2.0])
        negative = series(["2024-01-01", "2024-02-01"], [-1.0, 1.0])
        result = compare({"A": (first, "TRY"), "B": (second, "USD"), "N": (negative, "TRY")}, indexed=True)
        self.assertEqual(result.base, pd.Timestamp("2024-01-01"))
        row = result.frame.set_index("period").loc[pd.Timestamp("2024-02-01")]
        self.assertEqual((row["A"], row["B"]), (150.0, 50.0))
        self.assertNotIn("N", result.frame)
        self.assertTrue(any("N is left out" in note for note in result.notes))
        self.assertEqual(result.units["A"], "index, Jan 2024 = 100")

    def test_indexing_without_a_common_period_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "share no period"):
            compare({
                "A": (series(["2024-01-01"], [1.0]), "TRY"), "B": (series(["2025-01-01"], [1.0]), "TRY"),
            }, indexed=True)


if __name__ == "__main__":
    unittest.main()
