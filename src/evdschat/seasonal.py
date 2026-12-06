"""Seasonal adjustment with demetrapy (JDemetra+ TRAMO/SEATS and X13), run locally.

Rules, matching the rest of the engine:
- Only monthly or quarterly series; annual data has no seasonality to remove.
- JDemetra+ needs a gap-free span. Missing values are never filled: the most recent
  gap-free span is adjusted and earlier periods stay unavailable, with a warning.
- At least three years of observations are required.
"""

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import pandas as pd

from evdschat.turkish_calendar import REGRESSOR_COLUMNS, turkish_calendar_pool

METHODS = {"tramoseats": ("TRAMO/SEATS", "RSAfull"), "x13": ("X13", "RSA5")}
DEFAULT_METHOD = "tramoseats"
FREQUENCIES = {"monthly": ("M", "MS", 12), "quarterly": ("Q-DEC", "QS-JAN", 4)}
MIN_YEARS = 3
# History fetched before the requested range so estimates at the start are not edge-limited.
HISTORY_PERIODS = 36
CALENDAR_NOTE = (
    "Calendar effects use Turkish working days, official public holidays, and "
    "Ramazan/Kurban Bayramı moving-holiday regressors via demetrapy."
)
DEFAULT_CALENDAR_NOTE = (
    "Calendar effects use JDemetra+'s default Gregorian calendar: Turkish moving holidays "
    "(Ramazan and Kurban Bayramı) are not modelled."
)
INSTALL_HINT = "Install it with: python -m pip install demetrapy (needs Java 9+)."


class SeasonalError(ValueError):
    """Seasonal adjustment could not run; the message is user-visible."""


@dataclass(frozen=True)
class Decomposition:
    method: str
    specification: str
    frequency: str
    components: pd.DataFrame  # observed, calendar_adjusted, seasonally_adjusted, trend, seasonal, irregular
    arima: str | None
    log_transform: bool | None
    outliers: dict[str, int]
    trading_day_regressors: int | None
    easter: bool | None
    seasonality_detected: bool | None
    residual_seasonality: bool | None  # True = seasonality still left in the adjusted series
    messages: tuple[str, ...]
    excluded_before: pd.Timestamp | None = None
    diagnostics: dict = field(default_factory=dict)
    turkish_calendar: bool = True

    def notes(self) -> list[str]:
        notes = []
        if self.excluded_before is not None:
            notes.append(
                f"Missing values before {self.excluded_before:%b %Y}: only the latest gap-free span was adjusted."
            )
        if self.seasonality_detected is False:
            notes.append("No significant seasonality was detected; the adjusted series stays close to the original.")
        if self.residual_seasonality:
            notes.append("Residual seasonality remains in the adjusted series; interpret month-to-month moves with care.")
        notes += [f"JDemetra+: {message}" for message in self.messages]
        return notes


def _candidate_java_homes() -> list[Path]:
    """Standard JDK homes to probe when PATH lacks a working Java (e.g. keg-only Homebrew on macOS)."""
    candidates: list[Path] = []
    configured = os.environ.get("JAVA_HOME", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    globs = (
        Path("/opt/homebrew/opt").glob("openjdk*/libexec/openjdk.jdk/Contents/Home"),
        Path("/usr/local/opt").glob("openjdk*/libexec/openjdk.jdk/Contents/Home"),
        Path("/Library/Java/JavaVirtualMachines").glob("*.jdk/Contents/Home"),
        (Path.home() / "Library/Java/JavaVirtualMachines").glob("*.jdk/Contents/Home"),
        Path("/usr/lib/jvm").glob("*"),
    )
    for matches in globs:
        try:
            candidates.extend(sorted(matches, reverse=True))
        except OSError:
            continue
    seen: set[Path] = set()
    unique: list[Path] = []
    for home in candidates:
        java_bin = home / "bin" / ("java.exe" if os.name == "nt" else "java")
        try:
            resolved = home.resolve()
        except OSError:
            continue
        if resolved in seen or not java_bin.is_file():
            continue
        seen.add(resolved)
        unique.append(home)
    return unique


def _activate_java_home(home: Path) -> None:
    os.environ["JAVA_HOME"] = str(home)
    bin_dir = str(home / "bin")
    current = os.environ.get("PATH", "")
    parts = current.split(os.pathsep) if current else []
    if bin_dir not in parts:
        os.environ["PATH"] = os.pathsep.join([bin_dir, *parts])


@lru_cache(maxsize=1)
def unavailable_reason() -> str | None:
    """None when seasonal adjustment can run; otherwise why not. Never starts Java or downloads."""
    try:
        from demetrapy.readiness import is_ready, run_readiness_checks
    except ImportError:
        return f"Seasonal adjustment needs the demetrapy package. {INSTALL_HINT}"
    checks = run_readiness_checks()
    if is_ready(checks):
        return None
    for home in _candidate_java_homes():
        java_bin = home / "bin" / ("java.exe" if os.name == "nt" else "java")
        candidate_checks = run_readiness_checks(java_executable=str(java_bin))
        if is_ready(candidate_checks):
            _activate_java_home(home)
            return None
    problems = [f"{check.name}: {check.detail}. {check.action}".strip() for check in checks if check.status == "ERROR"]
    return "Seasonal adjustment is not ready — " + " ".join(problems)


def _span(values: pd.Series, frequency: str) -> tuple[pd.Series, pd.Timestamp | None]:
    """Latest gap-free span on a complete calendar (period-start DatetimeIndex)."""
    if frequency not in FREQUENCIES:
        raise SeasonalError("Seasonal adjustment needs monthly or quarterly data.")
    period, start_alias, per_year = FREQUENCIES[frequency]
    observed = values.dropna()
    if observed.empty:
        raise SeasonalError("Seasonal adjustment needs observations.")
    periods = pd.DatetimeIndex(observed.index).to_period(period)
    full = pd.period_range(periods.min(), periods.max(), freq=period)
    series = pd.Series(observed.to_numpy(dtype=float), index=periods).reindex(full)
    missing = series.isna().to_numpy()
    excluded = None
    if missing.any():
        last_gap = int(missing.nonzero()[0].max())
        excluded = series.index[last_gap + 1].start_time
        series = series.iloc[last_gap + 1:]
    if len(series) < MIN_YEARS * per_year:
        raise SeasonalError(
            f"Seasonal adjustment needs at least {MIN_YEARS} years ({MIN_YEARS * per_year} gap-free "
            f"{frequency} observations); only {len(series)} are available."
        )
    index = pd.DatetimeIndex(series.index.start_time, freq=start_alias, name="period")
    return pd.Series(series.to_numpy(), index=index, name="value"), excluded


@lru_cache(maxsize=256)
def _run(values: tuple[float, ...], start: str, start_alias: str, method: str, turkish_calendar: bool = True):
    from demetrapy import TramoSeatsConfig, X13Config, adjust_dataframe

    name, spec = METHODS[method]
    index = pd.date_range(start, periods=len(values), freq=start_alias, name="period")
    frequency = "monthly" if start_alias == "MS" else "quarterly"
    config = TramoSeatsConfig(spec=spec) if method == "tramoseats" else X13Config(spec=spec)
    kwargs: dict = {"config": config, "detailed": True}
    if turkish_calendar:
        pool = turkish_calendar_pool(index[0], index[-1], frequency)
        kwargs["calendar_pool"] = pool
        kwargs["user_defined_calendars"] = {"value": REGRESSOR_COLUMNS}
    try:
        result = adjust_dataframe(pd.DataFrame({"value": values}, index=index), **kwargs)
    except (RuntimeError, ValueError, OSError) as exc:
        raise SeasonalError(f"{name} could not adjust this series: {exc}") from None
    except Exception as exc:  # JPype surfaces Java exceptions with their own types
        raise SeasonalError(f"{name} failed: {type(exc).__name__}: {exc}") from None
    return result


def decompose(
    values: pd.Series, frequency: str, method: str = DEFAULT_METHOD, *, turkish_calendar: bool = True,
) -> Decomposition:
    """Full decomposition of a period-start indexed series, with key quality diagnostics."""
    if method not in METHODS:
        raise SeasonalError("Method must be 'tramoseats' or 'x13'.")
    reason = unavailable_reason()
    if reason:
        raise SeasonalError(reason)
    series, excluded = _span(values, frequency)
    start_alias = FREQUENCIES[frequency][1]
    result = _run(tuple(series.tolist()), series.index[0].isoformat(), start_alias, method, turkish_calendar)
    detail = result.for_series("value")
    components = result.components["value"].copy()
    components.index = series.index
    diagnostics = dict(detail.diagnostics)

    def flag(key: str) -> bool | None:
        value = diagnostics.get(key)
        return value if isinstance(value, bool) else None

    def count(key: str) -> int:
        value = diagnostics.get(key)
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    combined = diagnostics.get("diagnostics.seas-sa-combined")
    seasonal_in_original = diagnostics.get("diagnostics.seas-si-combined")
    return Decomposition(
        method=METHODS[method][0], specification=detail.specification, frequency=frequency,
        components=components,
        arima=detail.arima_model.notation if detail.arima_model else None,
        log_transform=flag("preprocessing.log"),
        outliers={
            "total": count("preprocessing.regression.nout"), "AO": count("preprocessing.regression.noutao"),
            "LS": count("preprocessing.regression.noutls"), "TC": count("preprocessing.regression.nouttc"),
        },
        trading_day_regressors=count("preprocessing.regression.ntd"),
        easter=count("preprocessing.regression.nmh") > 0,
        seasonality_detected=(
            seasonal_in_original == "Present" if isinstance(seasonal_in_original, str)
            else flag("decomposition.seasonality")
        ),
        residual_seasonality=combined == "Present" if isinstance(combined, str) else None,
        messages=tuple(f"{message.type}: {message.message}" for message in detail.messages),
        excluded_before=excluded,
        diagnostics=diagnostics,
        turkish_calendar=turkish_calendar,
    )


def adjust_values(
    values: pd.Series, periods: pd.PeriodIndex, frequency: str, component: str, method: str,
) -> tuple[pd.Series, list[str]]:
    """Formula helper: one component aligned back to `values`' rows; unadjusted periods stay missing."""
    keyed = pd.Series(values.to_numpy(dtype=float), index=periods.start_time)
    decomposition = decompose(keyed, frequency, method)
    column = {"sa": "seasonally_adjusted", "trend": "trend"}[component]
    adjusted = decomposition.components[column]
    aligned = pd.Series(adjusted.reindex(periods.start_time).to_numpy(), index=values.index)
    label = f"{component}() via {decomposition.method} {decomposition.specification}"
    warnings = [f"{label}: {note}" for note in decomposition.notes()] + [f"{label}: {CALENDAR_NOTE}"]
    return aligned, warnings
