"""Turkish national holiday and moving religious holiday (Bayram) regressors for JDemetra+.

Models:
- Official Turkish fixed public holidays (including May 1 from 2009+ and July 15 from 2017+,
  plus Oct 28 half-day before Republic Day).
- Ramazan Bayramı (Eid al-Fitr: Arefe half-day + 3 full days) and Kurban Bayramı
  (Eid al-Adha: Arefe half-day + 4 full days), using observed Turkish Diyanet dates for
  1995–2035 with a tabular Hijri calendar fallback outside that span.
- Produces zero-mean, month/quarter-centered regressors (`tr_working_days`, `tr_ramazan`,
  `tr_kurban`) suitable for `demetrapy.adjust_dataframe(..., calendar_pool=...)`.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd


# First day of Ramazan Bayramı (1 Shawwal) and Kurban Bayramı (10 Dhu al-Hijjah) in Türkiye.
# Verified against official Turkish public holiday calendars (1995–2035).
_RAMAZAN_DAY1: dict[int, tuple[date, ...]] = {
    1995: (date(1995, 3, 3),),
    1996: (date(1996, 2, 20),),
    1997: (date(1997, 2, 9),),
    1998: (date(1998, 1, 30),),
    1999: (date(1999, 1, 19),),
    2000: (date(2000, 1, 8), date(2000, 12, 27)),
    2001: (date(2001, 12, 16),),
    2002: (date(2002, 12, 5),),
    2003: (date(2003, 11, 25),),
    2004: (date(2004, 11, 14),),
    2005: (date(2005, 11, 3),),
    2006: (date(2006, 10, 23),),
    2007: (date(2007, 10, 12),),
    2008: (date(2008, 9, 30),),
    2009: (date(2009, 9, 20),),
    2010: (date(2010, 9, 9),),
    2011: (date(2011, 8, 30),),
    2012: (date(2012, 8, 19),),
    2013: (date(2013, 8, 8),),
    2014: (date(2014, 7, 28),),
    2015: (date(2015, 7, 17),),
    2016: (date(2016, 7, 5),),
    2017: (date(2017, 6, 25),),
    2018: (date(2018, 6, 15),),
    2019: (date(2019, 6, 4),),
    2020: (date(2020, 5, 24),),
    2021: (date(2021, 5, 13),),
    2022: (date(2022, 5, 2),),
    2023: (date(2023, 4, 21),),
    2024: (date(2024, 4, 10),),
    2025: (date(2025, 3, 30),),
    2026: (date(2026, 3, 20),),
    2027: (date(2027, 3, 9),),
    2028: (date(2028, 2, 26),),
    2029: (date(2029, 2, 14),),
    2030: (date(2030, 2, 4),),
    2031: (date(2031, 1, 24),),
    2032: (date(2032, 1, 13),),
    2033: (date(2033, 1, 2), date(2033, 12, 22)),
    2034: (date(2034, 12, 12),),
    2035: (date(2035, 12, 1),),
}

_KURBAN_DAY1: dict[int, tuple[date, ...]] = {
    1995: (date(1995, 5, 10),),
    1996: (date(1996, 4, 28),),
    1997: (date(1997, 4, 18),),
    1998: (date(1998, 4, 7),),
    1999: (date(1999, 3, 28),),
    2000: (date(2000, 3, 16),),
    2001: (date(2001, 3, 5),),
    2002: (date(2002, 2, 22),),
    2003: (date(2003, 2, 11),),
    2004: (date(2004, 2, 1),),
    2005: (date(2005, 1, 20),),
    2006: (date(2006, 1, 10), date(2006, 12, 31)),
    2007: (date(2007, 12, 20),),
    2008: (date(2008, 12, 8),),
    2009: (date(2009, 11, 27),),
    2010: (date(2010, 11, 16),),
    2011: (date(2011, 11, 6),),
    2012: (date(2012, 10, 25),),
    2013: (date(2013, 10, 15),),
    2014: (date(2014, 10, 4),),
    2015: (date(2015, 9, 24),),
    2016: (date(2016, 9, 12),),
    2017: (date(2017, 9, 1),),
    2018: (date(2018, 8, 21),),
    2019: (date(2019, 8, 11),),
    2020: (date(2020, 7, 31),),
    2021: (date(2021, 7, 20),),
    2022: (date(2022, 7, 9),),
    2023: (date(2023, 6, 28),),
    2024: (date(2024, 6, 16),),
    2025: (date(2025, 6, 6),),
    2026: (date(2026, 5, 27),),
    2027: (date(2027, 5, 16),),
    2028: (date(2028, 5, 5),),
    2029: (date(2029, 4, 24),),
    2030: (date(2030, 4, 13),),
    2031: (date(2031, 4, 2),),
    2032: (date(2032, 3, 22),),
    2033: (date(2033, 3, 11),),
    2034: (date(2034, 3, 1),),
    2035: (date(2035, 2, 18),),
}

REGRESSOR_COLUMNS = ("tr_working_days", "tr_ramazan", "tr_kurban")


def _hijri_to_jd(year: int, month: int, day: int) -> int:
    """Tabular Islamic calendar (civil/Kuwaiti) to Julian Day Number fallback."""
    return (
        day
        + int(np.ceil(29.5 * (month - 1)))
        + (year - 1) * 354
        + (3 + 11 * year) // 30
        + 1948440
        - 385
    )


def _jd_to_gregorian(jd: int) -> date:
    l = jd + 68569
    n = (4 * l) // 146097
    l = l - (146097 * n + 3) // 4
    i = (4000 * (l + 1)) // 1461001
    l = l - (1461 * i) // 4 + 31
    j = (80 * l) // 2447
    day = l - (2447 * j) // 80
    l = j // 11
    month = j + 2 - 12 * l
    year = 100 * (n - 49) + i + l
    return date(year, month, day)


def _bayram_starts_for_year(year: int, table: dict[int, tuple[date, ...]], hijri_month: int, hijri_day: int) -> tuple[date, ...]:
    if year in table:
        return table[year]
    # Tabular Hijri fallback outside 1995-2035.
    approx_h = int((year - 622) * 33 / 32)
    hits: list[date] = []
    for h_year in range(approx_h - 2, approx_h + 3):
        candidate = _jd_to_gregorian(_hijri_to_jd(h_year, hijri_month, hijri_day))
        if candidate.year == year:
            hits.append(candidate)
    return tuple(sorted(hits))


def _fixed_holidays(year: int) -> dict[date, float]:
    """Fixed official Turkish public holidays as date -> non-working weight (0.5 or 1.0)."""
    holidays: dict[date, float] = {
        date(year, 1, 1): 1.0,    # Yılbaşı
        date(year, 4, 23): 1.0,   # Ulusal Egemenlik ve Çocuk Bayramı
        date(year, 5, 19): 1.0,   # Atatürk'ü Anma, Gençlik ve Spor Bayramı
        date(year, 8, 30): 1.0,   # Zafer Bayramı
        date(year, 10, 28): 0.5,  # Cumhuriyet Bayramı arifesi
        date(year, 10, 29): 1.0,  # Cumhuriyet Bayramı
    }
    if year >= 2009:
        holidays[date(year, 5, 1)] = 1.0  # Emek ve Dayanışma Günü
    if year >= 2017:
        holidays[date(year, 7, 15)] = 1.0  # Demokrasi ve Millî Birlik Günü
    return holidays


def _bayram_weights(year: int, table: dict[int, tuple[date, ...]], hijri_month: int, hijri_day: int, full_days: int) -> dict[date, float]:
    """Map calendar dates in `year` to Bayram holiday weights (0.5 Arefe + 1.0 per Bayram day)."""
    weights: dict[date, float] = {}
    for probe_year in (year - 1, year, year + 1):
        for day1 in _bayram_starts_for_year(probe_year, table, hijri_month, hijri_day):
            arefe = day1 - timedelta(days=1)
            if arefe.year == year:
                weights[arefe] = max(weights.get(arefe, 0.0), 0.5)
            for offset in range(full_days):
                current = day1 + timedelta(days=offset)
                if current.year == year:
                    weights[current] = 1.0
    return weights


@lru_cache(maxsize=128)
def _monthly_raw_metrics(year: int) -> tuple[tuple[float, float, float], ...]:
    """Return 12 (working_days_contrast, ramazan_days, kurban_days) tuples for `year`."""
    fixed = _fixed_holidays(year)
    ramazan = _bayram_weights(year, _RAMAZAN_DAY1, 10, 1, 3)
    kurban = _bayram_weights(year, _KURBAN_DAY1, 12, 10, 4)
    rows: list[tuple[float, float, float]] = []
    for month in range(1, 13):
        first = date(year, month, 1)
        last = date(year + 1, 1, 1) - timedelta(days=1) if month == 12 else date(year, month + 1, 1) - timedelta(days=1)
        work_days = 0.0
        non_work_days = 0.0
        ram_days = 0.0
        kur_days = 0.0
        current = first
        while current <= last:
            ram_w = ramazan.get(current, 0.0)
            kur_w = kurban.get(current, 0.0)
            ram_days += ram_w
            kur_days += kur_w
            if current.weekday() >= 5:
                non_work_days += 1.0
            else:
                hol_w = max(fixed.get(current, 0.0), ram_w, kur_w)
                work_days += 1.0 - hol_w
                non_work_days += hol_w
            current += timedelta(days=1)
        # Standard JDemetra+ working-day contrast: W - (5/2) * NW
        rows.append((work_days - 2.5 * non_work_days, ram_days, kur_days))
    return tuple(rows)


def turkish_calendar_pool(start: pd.Timestamp, end: pd.Timestamp, frequency: str) -> pd.DataFrame:
    """Build month/quarter-centered Turkish working-day and Bayram regressors for demetrapy.

    Covers [start - 1 year, end + 4 years] so JDemetra+ has full regressor coverage for backcasts
    and forecasts. Means are computed over a full 33-year Hijri cycle (1995-2027) so regressors
    have zero seasonal bias.
    """
    if frequency not in {"monthly", "quarterly"}:
        raise ValueError("Turkish calendar pool supports monthly or quarterly series only.")
    # Long-run calendar-month means over a full 33-year Hijri cycle (1995..2027).
    cycle = np.array([_monthly_raw_metrics(y) for y in range(1995, 2028)], dtype=float)  # (33, 12, 3)
    month_means = cycle.mean(axis=0)  # (12, 3)

    first_year = min(start.year - 1, 1995)
    last_year = max(end.year + 4, 2030)
    months = pd.date_range(f"{first_year}-01-01", f"{last_year}-12-01", freq="MS", name="date")
    raw = np.vstack([np.array(_monthly_raw_metrics(y), dtype=float) for y in range(first_year, last_year + 1)])
    centered = raw - np.tile(month_means, (last_year - first_year + 1, 1))
    monthly = pd.DataFrame(centered, index=months, columns=list(REGRESSOR_COLUMNS))

    if frequency == "monthly":
        return monthly
    quarterly = monthly.resample("QS-JAN").sum()
    quarterly.index.name = "date"
    return quarterly
