"""Fetch, normalize, and summarize CBRT EVDS time series."""

import os
import re
from collections.abc import Collection, Mapping
from datetime import date, datetime
from math import isinf
from numbers import Integral
from pathlib import Path

import pandas as pd


# Engine target frequency / aggregation names -> evdspy (EVDS server-side) parameters.
SERVER_FREQUENCIES = {"monthly": "monthly", "quarterly": "quarterly", "annual": "annually"}
SERVER_AGGREGATIONS = {"last": "last", "mean": "avg", "sum": "sum"}


def _call_evdspy(operation, *, empty_message: str):
    """Run an evdspy request and translate EvdsError subclasses without leaking URLs or bodies."""
    from evdspy import EvdsAuthError, EvdsEmptyDataError, EvdsError, EvdsRequestError

    try:
        return operation()
    except EvdsAuthError:
        raise ValueError("EVDS rejected EVDS_API_KEY or credentials are missing.") from None
    except EvdsEmptyDataError:
        raise RuntimeError(empty_message) from None
    except EvdsRequestError:
        raise RuntimeError("EVDS request failed. Check connectivity and try again.") from None
    except EvdsError:
        raise RuntimeError("EVDS request failed.") from None


def fetch_series(
    start_date: date, end_date: date, *, codes: Collection[str] | None = None,
    frequency: str | None = None, aggregation: str | None = None,
) -> pd.DataFrame:
    """Fetch fresh levels; EVDS_API_KEY must be set first.

    Native frequency by default. With frequency and aggregation, EVDS aggregates on the server, so
    long daily ranges become one row per target period. EVDS also fills partial periods that way;
    callers must check completeness against fetch_series_coverage.
    """
    if (frequency is None) != (aggregation is None) or (
        frequency is not None and (frequency not in SERVER_FREQUENCIES or aggregation not in SERVER_AGGREGATIONS)
    ):
        raise ValueError("Server-side aggregation needs a supported target frequency and aggregation.")
    if start_date > end_date:
        raise ValueError("Start date must not be after end date.")
    selected = tuple(codes) if codes is not None and not isinstance(codes, str) else ()
    if (
        isinstance(codes, str) or not 1 <= len(selected) <= 12
        or not all(isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", code) for code in selected)
    ):
        raise ValueError("Provide 1 to 12 valid EVDS series codes.")
    if not os.environ.get("EVDS_API_KEY", "").strip():
        raise ValueError("Set EVDS_API_KEY in your environment or local .env file.")

    # evdspy 2.4+ resolves EVDS_API_KEY lazily at request time, paginates >1,000 rows,
    # and normalizes "Tarih" to period-start Timestamps.
    from evdspy import get_series

    server = (
        {
            "frequency": SERVER_FREQUENCIES[frequency],
            "aggregation": SERVER_AGGREGATIONS[aggregation],
            "align_start_date": True,
        }
        if frequency is not None and aggregation is not None else {}
    )
    result = _call_evdspy(
        lambda: get_series(
            index=selected,
            start_date=start_date.strftime("%d-%m-%Y"),
            end_date=end_date.strftime("%d-%m-%Y"),
            cache=False,
            formulas="level",
            paginate=True,
            parse_dates=True,
            **server,
        ),
        empty_message="EVDS returned no data. Check credentials, connectivity, series and date range.",
    )
    if isinstance(result, pd.DataFrame) and "Tarih" not in result.columns and "index" in result.columns:
        result = result.rename(columns={"index": "Tarih"})
    if not isinstance(result, pd.DataFrame) or result.empty:
        raise RuntimeError(
            "EVDS returned no data. Check credentials, connectivity, series and date range."
        )
    return result


def fetch_series_coverage(code: str, reference: date) -> tuple[date, date]:
    """First and last published observation dates from EVDS metadata."""
    metadata = fetch_series_metadata(code, reference)
    try:
        return tuple(  # type: ignore[return-value]
            datetime.strptime(metadata[field], "%d-%m-%Y").date() for field in ("START.DATE", "END.DATE")
        )
    except (KeyError, ValueError):
        raise RuntimeError(f"{code}: EVDS metadata has no usable START.DATE/END.DATE coverage.") from None


def fetch_series_metadata(code: str, period: date | None = None) -> dict[str, str]:
    """Query EVDS metadata directly via evdspy.get_metadata without downloading observations."""
    del period  # Kept for signature compatibility; get_metadata does not need a date window.
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", code):
        raise ValueError("Provide a valid EVDS series code for metadata.")
    if not os.environ.get("EVDS_API_KEY", "").strip():
        raise ValueError("Set EVDS_API_KEY before requesting evdspy metadata.")
    from evdspy import get_metadata

    metadata = _call_evdspy(
        lambda: get_metadata(code, cache=False),
        empty_message="evdspy returned no usable series metadata.",
    )
    if not isinstance(metadata, pd.DataFrame) or metadata.empty or "SERIE.CODE" not in metadata:
        raise RuntimeError("evdspy returned no usable series metadata.")
    matching = metadata.loc[metadata["SERIE.CODE"].eq(code)]
    if len(matching) != 1:
        raise ValueError("evdspy metadata must identify exactly the requested series code.")
    public_fields = {
        "SERIE.CODE", "DATAGROUP.CODE", "SERIE.NAME", "SERIE.NAME.ENG", "FREQUENCY.STR",
        "DEFAULT.AGG.METHOD.STR", "DEFAULT.AGG.METHOD", "TAG", "TAG.ENG",
        "DATASOURCE", "DATASOURCE.ENG", "METADATA.LINK", "METADATA.LINK.ENG",
        "REV.POL.LINK", "REV.POL.LINK.ENG", "APP.CHA.LINK", "APP.CHA.LINK.ENG",
        "START.DATE", "END.DATE", "AVGABLE", "FIRSTABLE", "LASTABLE", "MAXABLE", "MINABLE", "SUMABLE",
        "UNIT", "UNIT.STR", "UNIT.NAME", "BIRIM",
    }
    return {
        key: "" if pd.isna(value) else str(value)
        for key, value in matching.iloc[0].items() if key in public_fields
    }


def _parse_period(value: object) -> pd.Timestamp:
    if isinstance(value, (date, datetime, pd.Timestamp)) and not pd.isna(value):
        return pd.Timestamp(value)
    if isinstance(value, Integral) and not isinstance(value, bool) and 1000 <= value <= 9999:
        return pd.Timestamp(datetime(int(value), 1, 1))
    if isinstance(value, str):
        quarter = re.fullmatch(r"(\d{4})-Q([1-4])", value)
        if quarter:
            return pd.Timestamp(datetime(int(quarter[1]), 3 * (int(quarter[2]) - 1) + 1, 1))
        for fmt in ("%Y-%m", "%d-%m-%Y", "%Y-%m-%d", "%Y"):
            try:
                return pd.Timestamp(datetime.strptime(value, fmt))
            except ValueError:
                continue
    raise ValueError(f"Unrecognized EVDS period: {value!r}")


def normalize_series(
    raw: pd.DataFrame, *, catalog: Mapping[str, str] | Collection[str] | None = None
) -> pd.DataFrame:
    """Return chronological numeric levels; monthly dates denote period starts."""
    if raw.empty:
        raise ValueError("Cannot summarize an empty EVDS response.")
    selected = [col for col in raw.columns if col != "Tarih"] if catalog is None else list(catalog)
    if not selected:
        raise ValueError("EVDS response contains no series columns.")
    missing = [column for column in ("Tarih", *selected) if column not in raw.columns]
    if missing:
        raise ValueError(f"EVDS response is missing columns: {', '.join(missing)}")

    data = raw.loc[:, ["Tarih", *selected]].copy()
    data = data.rename(columns={"Tarih": "period"})
    data["period"] = data["period"].map(_parse_period)
    if data["period"].duplicated().any():
        raise ValueError("EVDS response contains duplicate periods.")

    for code in selected:
        values = data[code].replace(r"^\s*$", float("nan"), regex=True)
        try:
            data[code] = pd.to_numeric(values, errors="raise")
        except (ValueError, TypeError) as exc:
            raise ValueError(f"EVDS returned a non-numeric value for {code}.") from exc
        if data[code].dropna().map(isinf).any():
            raise ValueError(f"EVDS returned an infinite value for {code}.")

    return data.sort_values("period").reset_index(drop=True)


def summarize_series(
    data: pd.DataFrame, *, catalog: Mapping[str, str] | None = None
) -> pd.DataFrame:
    """Compare the last two non-missing observations for each series."""
    labels = (
        {col: col for col in data.columns if col != "period"}
        if catalog is None else catalog
    )
    if not labels:
        raise ValueError("Cannot summarize data without series columns.")
    rows = []
    for code, name in labels.items():
        observations = data.loc[data[code].notna(), ["period", code]].sort_values("period")
        if observations.empty:
            raise ValueError(f"No numeric observations for {code} in the requested range.")
        latest = observations.iloc[-1]
        previous = observations.iloc[-2] if len(observations) > 1 else None
        rows.append(
            {
                "series": code,
                "description": name,
                "observations": len(observations),
                "latest_period": latest["period"],
                "latest_value": latest[code],
                "previous_period": previous["period"] if previous is not None else pd.NaT,
                "previous_value": previous[code] if previous is not None else float("nan"),
                "absolute_change": (
                    latest[code] - previous[code] if previous is not None else float("nan")
                ),
            }
        )
    return pd.DataFrame(rows)


def update(
    start_date: date,
    end_date: date,
    output_dir: Path,
    *,
    codes: Collection[str] | Mapping[str, str] | None = None,
) -> pd.DataFrame:
    """Refetch the full requested range for the given series and export raw data and a summary."""
    if codes is None or isinstance(codes, str) or not codes:
        raise ValueError("Provide 1 to 12 valid EVDS series codes.")
    if isinstance(codes, Mapping):
        catalog = dict(codes)
        code_list = tuple(codes)
    else:
        code_list = tuple(codes)
        catalog = {code: code for code in code_list}
    raw = fetch_series(start_date, end_date, codes=code_list)
    summary = summarize_series(normalize_series(raw, catalog=catalog), catalog=catalog)
    output_dir.mkdir(parents=True, exist_ok=True)
    raw.to_csv(output_dir / "evds_data.csv", index=False, encoding="utf-8-sig")
    summary.to_csv(
        output_dir / "evds_summary.csv",
        index=False,
        encoding="utf-8-sig",
        date_format="%Y-%m-%d",
    )
    return summary
