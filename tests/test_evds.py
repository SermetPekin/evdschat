import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from evdschat.cli import main
from evdschat.evds import (
    fetch_series,
    fetch_series_metadata,
    normalize_series,
    summarize_series,
    update,
)


SERIES = {
    "TP.FDVY01": "A.Varlıklar-Düzey",
    "TP.FDVY12": "B.Yükümlülükler-Düzey",
    "TP.FDVY37": "C.Net Döviz Pozisyonu-Düzey",
    "TP.FDVY38": "D.Kısa Vadeli Varlıklar-Düzey",
    "TP.FDVY39": "E.Kısa Vadeli Yükümlülükler-Düzey",
    "TP.FDVY40": "F.Kısa Vadeli Net Döviz Pozisyonu-Düzey",
}


def response() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Tarih": ["2025-03", "2025-01", "2025-02", "2025-04"],
            **{code: ["-5", "-10", "", None] for code in SERIES},
        }
    )


class WorkflowTests(unittest.TestCase):
    def test_metadata_uses_get_metadata_without_observations_and_sanitizes_errors(self):
        from evdspy import EvdsAuthError, EvdsRequestError

        metadata = pd.DataFrame([{
            "SERIE.CODE": "TP.CPI", "DATAGROUP.CODE": "bie_cpi", "SERIE.NAME.ENG": "General Index",
            "FREQUENCY.STR": "AYLIK", "UNIT": None, "unrecognized_private_field": "must-not-leak",
        }])
        with patch.dict(os.environ, {"EVDS_API_KEY": "test-key"}), patch("evdspy.get_metadata") as get:
            get.return_value = metadata
            result = fetch_series_metadata("TP.CPI", date(2023, 1, 15))
            self.assertEqual(result["SERIE.NAME.ENG"], "General Index")
            self.assertEqual(result["UNIT"], "")
            self.assertNotIn("unrecognized_private_field", result)
            get.assert_called_once_with("TP.CPI", cache=False)

            get.return_value = metadata.assign(**{"SERIE.CODE": "TP.WRONG"})
            with self.assertRaisesRegex(ValueError, "exactly the requested"):
                fetch_series_metadata("TP.CPI")

            get.side_effect = EvdsAuthError("bad key")
            with self.assertRaisesRegex(ValueError, "EVDS_API_KEY"):
                fetch_series_metadata("TP.CPI")

            get.side_effect = EvdsRequestError("http fail", url="https://secret.example/key=xyz", response_text="raw-secret-body")
            with self.assertRaises(RuntimeError) as ctx:
                fetch_series_metadata("TP.CPI")
            self.assertNotIn("secret.example", str(ctx.exception))
            self.assertNotIn("raw-secret-body", str(ctx.exception))

    def test_summary_sorts_periods_skips_missing_and_preserves_negative_levels(self):
        data = normalize_series(response(), catalog=SERIES)
        summary = summarize_series(data, catalog=SERIES)
        self.assertEqual(list(data["period"].dt.month), [1, 2, 3, 4])
        self.assertEqual(list(summary["series"]), list(SERIES))
        for row in summary.itertuples():
            self.assertEqual(row.latest_period, pd.Timestamp("2025-03-01"))
            self.assertEqual(row.previous_period, pd.Timestamp("2025-01-01"))
            self.assertEqual(row.latest_value, -5)
            self.assertEqual(row.previous_value, -10)
            self.assertEqual(row.absolute_change, 5)
            self.assertEqual(row.observations, 2)

    def test_single_observation_has_no_invented_change(self):
        summary = summarize_series(normalize_series(response().iloc[:1], catalog=SERIES), catalog=SERIES)
        self.assertTrue(summary["previous_period"].isna().all())
        self.assertTrue(summary["previous_value"].isna().all())
        self.assertTrue(summary["absolute_change"].isna().all())

    def test_rejects_invalid_responses(self):
        cases = []
        cases.append(response().drop(columns=[next(iter(SERIES))]))
        cases.append(response().iloc[:0])
        duplicate = response()
        duplicate.loc[1, "Tarih"] = duplicate.loc[0, "Tarih"]
        cases.append(duplicate)
        invalid_period = response()
        invalid_period.loc[0, "Tarih"] = "not-a-period"
        cases.append(invalid_period)
        for bad_value in ("not-a-number", float("inf")):
            invalid_value = response()
            invalid_value[next(iter(SERIES))] = invalid_value[next(iter(SERIES))].astype(object)
            invalid_value.loc[0, next(iter(SERIES))] = bad_value
            cases.append(invalid_value)
        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                normalize_series(raw, catalog=SERIES)

    def test_all_missing_series_is_an_explicit_error(self):
        raw = response()
        raw[next(iter(SERIES))] = None
        with self.assertRaisesRegex(ValueError, "No numeric observations"):
            summarize_series(normalize_series(raw, catalog=SERIES), catalog=SERIES)

    def test_supports_evdspy_native_and_converted_dates(self):
        for periods in (
            ["2025-01", "2025-02"],
            ["31-01-2025", "28-02-2025"],
            ["2025-01-31", "2025-02-28"],
            [pd.Timestamp("2025-01-31"), pd.Timestamp("2025-02-28")],
        ):
            with self.subTest(periods=periods):
                raw = response().iloc[:2].copy()
                raw["Tarih"] = periods
                self.assertEqual(list(normalize_series(raw, catalog=SERIES)["period"].dt.month), [1, 2])

    def test_accepts_actual_evdspy_data_processor_output(self):
        from evdspy.EVDSlocal.index_requests.get_series_indexes import convert
        from evdspy.EVDSlocal.index_requests.user_requests.Data_processor import DataProcessor

        payload = {
            "items": [
                {
                    "Tarih": period,
                    **{code.replace(".", "_"): value for code in SERIES},
                }
                for period, value in (("2025-01", "-10"), ("2025-02", "-5"))
            ]
        }
        raw = convert(DataProcessor(payload)())
        summary = summarize_series(normalize_series(raw, catalog=SERIES), catalog=SERIES)
        self.assertTrue((summary["absolute_change"] == 5).all())
        self.assertTrue((summary["latest_period"] == pd.Timestamp("2025-02-01")).all())

    def test_fetch_uses_fresh_native_levels_and_translates_evdspy_errors(self):
        from evdspy import EvdsAuthError, EvdsEmptyDataError, EvdsRequestError

        with patch.dict(os.environ, {"EVDS_API_KEY": "test-key"}):
            with patch("evdspy.get_series", return_value=response()) as get_series:
                fetch_series(date(2025, 1, 1), date(2025, 4, 30), codes=tuple(SERIES))
                get_series.assert_called_once_with(
                    index=tuple(SERIES),
                    start_date="01-01-2025",
                    end_date="30-04-2025",
                    cache=False,
                    formulas="level",
                    paginate=True,
                    parse_dates=True,
                )
                get_series.reset_mock()
                fetch_series(
                    date(2025, 1, 15), date(2025, 4, 30),
                    codes=("TP.FDVY01",), frequency="monthly", aggregation="mean",
                )
                get_series.assert_called_once_with(
                    index=("TP.FDVY01",),
                    start_date="15-01-2025",
                    end_date="30-04-2025",
                    cache=False,
                    formulas="level",
                    paginate=True,
                    parse_dates=True,
                    frequency="monthly",
                    aggregation="avg",
                    align_start_date=True,
                )
                for invalid in (False, None, pd.DataFrame()):
                    get_series.return_value = invalid
                    with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                        fetch_series(date(2025, 1, 1), date(2025, 4, 30), codes=tuple(SERIES))
                get_series.side_effect = EvdsAuthError("invalid key")
                with self.assertRaisesRegex(ValueError, "EVDS_API_KEY"):
                    fetch_series(date(2025, 1, 1), date(2025, 4, 30), codes=tuple(SERIES))
                get_series.side_effect = EvdsEmptyDataError("empty")
                with self.assertRaisesRegex(RuntimeError, "returned no data"):
                    fetch_series(date(2025, 1, 1), date(2025, 4, 30), codes=tuple(SERIES))
                get_series.side_effect = EvdsRequestError(
                    "timeout", url="https://secret.example/token", response_text="raw-secret-body",
                )
                with self.assertRaises(RuntimeError) as ctx:
                    fetch_series(date(2025, 1, 1), date(2025, 4, 30), codes=tuple(SERIES))
                self.assertNotIn("secret.example", str(ctx.exception))
                self.assertNotIn("raw-secret-body", str(ctx.exception))

    def test_fetch_delegates_backwards_pagination_to_evdspy(self):
        from evdspy.EVDSlocal.index_requests.get_series_indexes import EVDS_PAGE_LIMIT

        days = pd.date_range("2010-01-01", "2012-12-31", freq="D")
        full = pd.DataFrame({"Tarih": days, "TP.DK.USD.A.YTL": range(len(days))})

        def truncated(*, index, start_date, end_date, **kwargs):
            start, end = (pd.Timestamp(datetime.strptime(value, "%d-%m-%Y")) for value in (start_date, end_date))
            window = full.loc[(days >= start) & (days <= end)]
            return window.tail(EVDS_PAGE_LIMIT).reset_index(drop=True)

        with patch.dict(os.environ, {"EVDS_API_KEY": "test-key"}), patch(
            "evdspy.EVDSlocal.index_requests.get_series_indexes.get_series_internal", side_effect=truncated,
        ) as get_internal:
            result = fetch_series(date(2010, 1, 1), date(2012, 12, 31), codes=("TP.DK.USD.A.YTL",))
        self.assertEqual(get_internal.call_count, 2)
        pd.testing.assert_frame_equal(result, full)

    def test_fetch_checks_dates_and_credentials_before_request(self):
        with patch.dict(os.environ, {"EVDS_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "Start date"):
                fetch_series(date(2025, 2, 1), date(2025, 1, 1), codes=("TP.FDVY01",))
            with self.assertRaisesRegex(ValueError, "EVDS series codes"):
                fetch_series(date(2025, 1, 1), date(2025, 2, 1))
            with self.assertRaisesRegex(ValueError, "EVDS_API_KEY"):
                fetch_series(date(2025, 1, 1), date(2025, 2, 1), codes=("TP.FDVY01",))

    def test_update_exports_raw_data_and_replaces_revised_values(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            with patch("evdschat.evds.fetch_series", return_value=response()):
                update(date(2025, 1, 1), date(2025, 4, 30), output, codes=SERIES)
            stored = pd.read_csv(output / "evds_data.csv")
            self.assertEqual(list(stored.columns), ["Tarih", *SERIES])
            self.assertEqual(stored["Tarih"].iloc[0], "2025-03")
            revised = response()
            revised.loc[0, next(iter(SERIES))] = "-3"
            with patch("evdschat.evds.fetch_series", return_value=revised):
                update(date(2025, 1, 1), date(2025, 4, 30), output, codes=SERIES)
            summary = pd.read_csv(output / "evds_summary.csv")
            self.assertEqual(len(summary), 6)
            self.assertEqual(summary.loc[0, "latest_value"], -3)
            self.assertEqual(summary.loc[0, "absolute_change"], 7)

    def test_invalid_update_does_not_overwrite_existing_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            existing = output / "evds_data.csv"
            existing.write_text("previous successful export", encoding="utf-8")
            with patch("evdschat.evds.fetch_series", return_value=pd.DataFrame()):
                with self.assertRaises(ValueError):
                    update(date(2025, 1, 1), date(2025, 4, 30), output, codes=SERIES)
            self.assertEqual(existing.read_text(), "previous successful export")

    def test_cli_reports_failure_with_nonzero_exit(self):
        with patch("sys.argv", ["evdschat"]):
            with patch("evdschat.cli.paths.load_env"):
                with patch("evdschat.cli.update", side_effect=RuntimeError("No data")):
                    with patch("sys.stderr") as stderr:
                        code = main()
        self.assertEqual(code, 1)
        self.assertIn("Update failed: No data", "".join(call.args[0] for call in stderr.write.call_args_list))


if __name__ == "__main__":
    unittest.main()
