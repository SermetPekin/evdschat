"""Deterministic, gap-aware macro statistics and momentum summaries (zero LLM)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

_PERIOD_FREQ = {"monthly": "M", "quarterly": "Q-DEC", "annual": "Y-DEC"}
_PER_YEAR = {"monthly": 12, "quarterly": 4, "annual": 1}


@dataclass(frozen=True)
class SeriesStats:
    latest_period: pd.Timestamp
    latest_value: float
    observations: int
    total_periods: int
    prev_period: pd.Timestamp | None
    prev_change: float | None
    prev_pct: float | None
    yoy_period: pd.Timestamp | None
    yoy_change: float | None
    yoy_pct: float | None
    momentum_short_label: str | None
    momentum_short_saar: float | None
    momentum_medium_label: str | None
    momentum_medium_saar: float | None
    acceleration_delta: float | None
    acceleration_label: str | None
    mean: float
    median: float
    std: float | None
    minimum: float
    min_period: pd.Timestamp
    maximum: float
    max_period: pd.Timestamp
    z_score: float | None
    percentile: float


def _format_period(period: pd.Timestamp, frequency: str | None) -> str:
    if frequency == "annual":
        return f"{period:%Y}"
    if frequency == "quarterly":
        return f"{period.year} Q{period.quarter}"
    if frequency == "monthly":
        return f"{period:%b %Y}"
    return f"{period:%Y-%m-%d}"


def _pct(current: float, prior: float) -> float | None:
    if prior <= 0 or current <= 0:
        return None
    return 100.0 * (current / prior - 1.0)


def _saar(current: float, prior: float, steps: int, per_year: int) -> float | None:
    if prior <= 0 or current <= 0 or steps <= 0:
        return None
    return 100.0 * ((current / prior) ** (per_year / steps) - 1.0)


def _calendar_lookup(observed: pd.Series, frequency: str | None) -> tuple[pd.Series | None, pd.Period | None]:
    if frequency not in _PERIOD_FREQ:
        return None, None
    periods = pd.DatetimeIndex(observed.index).to_period(_PERIOD_FREQ[frequency])
    if periods.duplicated().any():
        return None, None
    indexed = pd.Series(observed.to_numpy(dtype=float), index=periods)
    return indexed, periods[-1]


def summarize_stats(values: pd.Series, frequency: str | None, unit: str) -> SeriesStats | None:
    """Compute exact, gap-aware change, annualized momentum, acceleration, and distribution stats."""
    observed = values.dropna().sort_index()
    if observed.empty:
        return None
    latest_period = pd.Timestamp(observed.index[-1])
    latest_value = float(observed.iloc[-1])
    is_rate = unit.strip() in {"%", "bps"}

    cal, latest_cal = _calendar_lookup(observed, frequency)
    prev_period: pd.Timestamp | None = None
    prev_change: float | None = None
    prev_pct: float | None = None
    yoy_period: pd.Timestamp | None = None
    yoy_change: float | None = None
    yoy_pct: float | None = None
    momentum_short_label: str | None = None
    momentum_short_saar: float | None = None
    momentum_medium_label: str | None = None
    momentum_medium_saar: float | None = None
    acceleration_delta: float | None = None
    acceleration_label: str | None = None

    if cal is not None and latest_cal is not None and frequency is not None:
        per_year = _PER_YEAR[frequency]
        if (latest_cal - 1) in cal.index:
            prev_val = float(cal.loc[latest_cal - 1])
            prev_period = (latest_cal - 1).start_time
            prev_change = latest_value - prev_val
            prev_pct = None if is_rate else _pct(latest_value, prev_val)
        if per_year > 1 and (latest_cal - per_year) in cal.index:
            yoy_val = float(cal.loc[latest_cal - per_year])
            yoy_period = (latest_cal - per_year).start_time
            yoy_change = latest_value - yoy_val
            yoy_pct = None if is_rate else _pct(latest_value, yoy_val)
        if not is_rate and frequency == "monthly":
            if all((latest_cal - step) in cal.index for step in range(1, 4)):
                saar3 = _saar(latest_value, float(cal.loc[latest_cal - 3]), 3, 12)
                if saar3 is not None:
                    momentum_short_label, momentum_short_saar = "3m annualized", saar3
            if all((latest_cal - step) in cal.index for step in range(1, 7)):
                saar6 = _saar(latest_value, float(cal.loc[latest_cal - 6]), 6, 12)
                if saar6 is not None:
                    momentum_medium_label, momentum_medium_saar = "6m annualized", saar6
        elif not is_rate and frequency == "quarterly":
            if all((latest_cal - step) in cal.index for step in range(1, 3)):
                saar2q = _saar(latest_value, float(cal.loc[latest_cal - 2]), 2, 4)
                if saar2q is not None:
                    momentum_short_label, momentum_short_saar = "2Q annualized", saar2q

        # Momentum shift / acceleration: compare recent window change vs prior matching window.
        window = 3 if frequency == "monthly" else (2 if frequency == "quarterly" else 1)
        if (latest_cal - window) in cal.index and (latest_cal - 2 * window) in cal.index:
            recent_move = latest_value - float(cal.loc[latest_cal - window])
            prior_move = float(cal.loc[latest_cal - window]) - float(cal.loc[latest_cal - 2 * window])
            acceleration_delta = recent_move - prior_move
            scale = float(observed.std(ddof=1)) if len(observed) > 1 else 0.0
            threshold = 0.05 * scale if scale > 0 else 1e-9
            if abs(acceleration_delta) <= threshold:
                acceleration_label = "Broadly stable"
            elif acceleration_delta > 0:
                acceleration_label = "Accelerating"
            else:
                acceleration_label = "Moderating"
    elif len(observed) > 1:
        prev_val = float(observed.iloc[-2])
        prev_period = pd.Timestamp(observed.index[-2])
        prev_change = latest_value - prev_val
        prev_pct = None if is_rate else _pct(latest_value, prev_val)

    mean = float(observed.mean())
    median = float(observed.median())
    std = float(observed.std(ddof=1)) if len(observed) > 1 else None
    minimum = float(observed.min())
    min_period = pd.Timestamp(observed.idxmin())
    maximum = float(observed.max())
    max_period = pd.Timestamp(observed.idxmax())
    z_score = (latest_value - mean) / std if std is not None and std > 0 else None
    percentile = float((observed <= latest_value).mean() * 100.0)

    return SeriesStats(
        latest_period=latest_period, latest_value=latest_value,
        observations=len(observed), total_periods=len(values),
        prev_period=prev_period, prev_change=prev_change, prev_pct=prev_pct,
        yoy_period=yoy_period, yoy_change=yoy_change, yoy_pct=yoy_pct,
        momentum_short_label=momentum_short_label, momentum_short_saar=momentum_short_saar,
        momentum_medium_label=momentum_medium_label, momentum_medium_saar=momentum_medium_saar,
        acceleration_delta=acceleration_delta, acceleration_label=acceleration_label,
        mean=mean, median=median, std=std,
        minimum=minimum, min_period=min_period, maximum=maximum, max_period=max_period,
        z_score=z_score, percentile=percentile,
    )


def narrative_bullets(stats: SeriesStats, unit: str, frequency: str | None) -> list[str]:
    """Deterministic, auditable summary points from computed statistics (no LLM)."""
    bullets: list[str] = []
    latest_lbl = _format_period(stats.latest_period, frequency)
    delta_unit = "pp" if unit.strip() == "%" else unit

    if stats.prev_change is not None and stats.prev_period is not None:
        prev_lbl = _format_period(stats.prev_period, frequency)
        pct_part = f" ({stats.prev_pct:+.2f}%)" if stats.prev_pct is not None else ""
        bullets.append(
            f"**Latest move ({latest_lbl} vs {prev_lbl}):** "
            f"`{stats.latest_value:,.2f} {unit}` (`{stats.prev_change:+,.2f} {delta_unit}`{pct_part})."
        )
    else:
        bullets.append(f"**Latest reading ({latest_lbl}):** `{stats.latest_value:,.2f} {unit}`.")

    if stats.yoy_change is not None and stats.yoy_period is not None:
        yoy_lbl = _format_period(stats.yoy_period, frequency)
        pct_part = f" (`{stats.yoy_pct:+.2f}%` YoY)" if stats.yoy_pct is not None else ""
        bullets.append(
            f"**Year-on-year ({latest_lbl} vs {yoy_lbl}):** "
            f"`{stats.yoy_change:+,.2f} {delta_unit}`{pct_part}."
        )

    momentum_parts = []
    if stats.momentum_short_label and stats.momentum_short_saar is not None:
        momentum_parts.append(f"{stats.momentum_short_label}: `{stats.momentum_short_saar:+.2f}%`")
    if stats.momentum_medium_label and stats.momentum_medium_saar is not None:
        momentum_parts.append(f"{stats.momentum_medium_label}: `{stats.momentum_medium_saar:+.2f}%`")
    if stats.acceleration_label and stats.acceleration_delta is not None:
        momentum_parts.append(
            f"pace **{stats.acceleration_label.lower()}** (`{stats.acceleration_delta:+,.2f} {delta_unit}` vs prior window)"
        )
    if momentum_parts:
        bullets.append("**Momentum:** " + " · ".join(momentum_parts) + ".")

    z_part = f", z-score `{stats.z_score:+.2f}`" if stats.z_score is not None else ""
    bullets.append(
        f"**Historical position ({stats.observations} periods):** "
        f"`{stats.percentile:.0f}th` percentile{z_part}; "
        f"mean `{stats.mean:,.2f}`, range `{stats.minimum:,.2f}` ({_format_period(stats.min_period, frequency)}) "
        f"to `{stats.maximum:,.2f}` ({_format_period(stats.max_period, frequency)})."
    )
    return bullets
