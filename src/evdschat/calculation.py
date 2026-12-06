"""Verified-unit normalization, explicit period alignment, downloads and calculations."""

import ast
import json
import re
import tempfile
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from collections.abc import Callable, Mapping
from uuid import uuid4

import pandas as pd

from evdschat import evds, paths
from evdschat.indicators import (
    Indicator, SeriesInput, all_referenced_series, evaluate_formula, formula_base_dates, formula_lookback,
    output_series, uses_calendar, uses_seasonal, validate_formula,
)


FREQUENCIES = {
    "GÜNLÜK": "daily", "İŞ GÜNÜ": "daily", "HAFTALIK": "weekly",
    "AYLIK": "monthly", "ÜÇ AYLIK": "quarterly", "YILLIK": "annual",
}
PERIODS = {"monthly": "M", "quarterly": "Q-DEC", "annual": "Y-DEC"}
RANK = {"daily": 0, "weekly": 1, "monthly": 2, "quarterly": 3, "annual": 4}
# Daily/weekly rows can exceed the EVDS response limit, so EVDS aggregates them to the common
# target (evdspy frequency/aggregation). Monthly/quarterly sources stay native and are aggregated
# locally: EVDS sums or averages whatever constituents exist, so a missing quarter would become a
# silently partial "annual" total. Those few rows let the engine require every constituent.
SERVER_AGGREGATED = {"daily", "weekly"}
# A server-aggregated period counts only if published coverage reaches this close to its edges.
STALE_DAYS = 7


@dataclass
class CalculationResult:
    indicator: Indicator
    raw: dict[str, pd.DataFrame]
    aligned: pd.DataFrame
    values: pd.Series
    warnings: list[str]
    retrieved_at: str
    directory: Path | None = None
    start: date | None = None
    end: date | None = None
    series: dict[str, pd.Series] | None = None

    @property
    def is_multi_series(self) -> bool:
        return bool(self.series and len(self.series) > 1)

    def output_series_map(self) -> dict[str, pd.Series]:
        if self.series:
            return dict(self.series)
        return {self.indicator.name: self.values}

    def output_units(self) -> dict[str, str]:
        return {item.label: item.unit for item in output_series(self.indicator)}

    def output_frame(self) -> pd.DataFrame:
        series_map = self.output_series_map()
        frame = pd.concat(series_map, axis=1, sort=True)
        frame.index.name = "period"
        return frame.reset_index()


def _plain(value: str) -> str:
    value = value.casefold().replace("ı", "i")
    return " ".join(
        "".join(char for char in unicodedata.normalize("NFKD", value) if not unicodedata.combining(char)).split()
    )


_SCALE_PREFIXES = (
    ("bin ", 1e3), ("thousand ", 1e3),
    ("milyon ", 1e6), ("million ", 1e6),
    ("milyar ", 1e9), ("billion ", 1e9),
)
_SCALABLE_UNITS = {
    # Currencies
    "tl": ("TRY", 1.0), "try": ("TRY", 1.0), "turk lirasi": ("TRY", 1.0), "turkish lira": ("TRY", 1.0),
    "usd": ("USD", 1.0), "abd dolari": ("USD", 1.0), "us dollar": ("USD", 1.0), "us dollars": ("USD", 1.0),
    "eur": ("EUR", 1.0), "euro": ("EUR", 1.0), "avro": ("EUR", 1.0),
    "gbp": ("GBP", 1.0), "ingiliz sterlini": ("GBP", 1.0), "british pound": ("GBP", 1.0),
    # People & counts
    "kisi": ("person", 1.0), "person": ("person", 1.0), "persons": ("person", 1.0), "people": ("person", 1.0),
    "adet": ("count", 1.0), "sayi": ("count", 1.0), "sayisi": ("count", 1.0),
    "count": ("count", 1.0), "unit": ("count", 1.0), "units": ("count", 1.0), "number": ("count", 1.0),
    # Common EVDS physical quantities
    "ton": ("ton", 1.0), "tons": ("ton", 1.0), "tonne": ("ton", 1.0), "tonnes": ("ton", 1.0),
    "m2": ("m2", 1.0), "metrekare": ("m2", 1.0), "square meter": ("m2", 1.0), "square meters": ("m2", 1.0),
    "kwh": ("kWh", 1.0), "mwh": ("kWh", 1e3), "gwh": ("kWh", 1e6),
    "varil": ("barrel", 1.0), "barrel": ("barrel", 1.0), "barrels": ("barrel", 1.0),
    "ons": ("oz", 1.0), "ounce": ("oz", 1.0), "ounces": ("oz", 1.0),
}


def _unit(unit: str) -> tuple[float, dict[str, int], str]:
    value = _plain(unit)
    factor = 1.0
    for prefix, multiplier in _SCALE_PREFIXES:
        if value.startswith(prefix):
            factor, value = multiplier, value[len(prefix):]
            break
    if value in _SCALABLE_UNITS:
        canonical, base_factor = _SCALABLE_UNITS[value]
        return factor * base_factor, {canonical: 1}, canonical
    if factor == 1 and value in {"%", "yuzde", "percent", "percentage", "ratio", "oran"}:
        return 1, {}, "%" if value in {"%", "yuzde", "percent", "percentage"} else "ratio"
    if factor == 1 and value in {"index", "endeks"}:
        return 1, {"index": 1}, "index"
    if factor == 1 and value in {"puan", "point", "points"}:
        return 1, {"point": 1}, "points"
    if factor == 1 and value in {"baz puan", "bps", "basis point", "basis points"}:
        return 1, {"bps": 1}, "bps"
    if factor == 1 and "/" in value:
        left_raw, right_raw = (part.strip() for part in value.split("/", 1))
        if left_raw in _SCALABLE_UNITS and right_raw in _SCALABLE_UNITS:
            numerator, left_factor = _SCALABLE_UNITS[left_raw]
            denominator, right_factor = _SCALABLE_UNITS[right_raw]
            if left_factor == 1.0 and right_factor == 1.0:
                return 1, _combine({numerator: 1}, {denominator: 1}, -1), f"{numerator}/{denominator}"
    raise ValueError(f"Unsupported or unverified source unit: {unit!r}. No scaling will be guessed.")


def _combine(left: dict[str, int], right: dict[str, int], sign: int) -> dict[str, int]:
    result = dict(left)
    for key, power in right.items():
        result[key] = result.get(key, 0) + sign * power
    return {key: power for key, power in result.items() if power}


def source_unit(source: SeriesInput) -> tuple[float, dict[str, int], str]:
    factor, dimensions, label = _unit(source.unit)
    quote = re.fullmatch(r"TP\.DK\.(USD|EUR|GBP)\.[AS]\.YTL", source.code)
    if quote:
        currency = quote[1]
        if label != "TRY" or factor != 1 or not re.search(rf"\b{currency}\b", source.name):
            raise ValueError("Exchange-rate quote direction is not verified by source metadata.")
        return 1, _combine({"TRY": 1}, {currency: 1}, -1), f"TRY/{currency}"
    return factor, dimensions, label


def _native_frequency(source: SeriesInput) -> str:
    frequency = FREQUENCIES.get(source.frequency.strip().upper())
    if frequency is None:
        raise ValueError(f"Unsupported or unverified native frequency: {source.frequency}")
    return frequency


def validate_calculation(indicator: Indicator) -> None:
    plan = indicator.plan
    if plan is None:
        raise ValueError("Automatic calculation requires a verified calculation plan.")
    outputs = output_series(indicator)
    if plan.series and (indicator.formula != plan.series[0].formula or indicator.unit != plan.series[0].unit):
        raise ValueError("Primary indicator formula and unit must match the first output series.")
    codes = {source.code for source in plan.inputs}
    if set(all_referenced_series(indicator, codes)) != codes:
        raise ValueError("Plan inputs must exactly match formula references.")
    native = {source.code: _native_frequency(source) for source in plan.inputs}
    if plan.frequency == "native" and len(set(native.values())) != 1:
        raise ValueError("Mixed native frequencies require an explicit common target frequency.")
    target = native[plan.inputs[0].code] if plan.frequency == "native" else plan.frequency
    if any(uses_calendar(item.formula, codes) for item in outputs) and target not in PERIODS:
        raise ValueError("Calendar functions (lag, pct_change, rolling, rebase, real) need a monthly, quarterly or annual target.")
    if any(uses_seasonal(item.formula, codes) for item in outputs):
        if target not in {"monthly", "quarterly"}:
            raise ValueError("sa() and trend() need a monthly or quarterly target; annual data has no seasonality.")
        from evdschat.seasonal import unavailable_reason

        reason = unavailable_reason()
        if reason:
            raise ValueError(reason)
    for source in plan.inputs:
        frequency = native[source.code]
        target = frequency if plan.frequency == "native" else plan.frequency
        if RANK[target] < RANK[frequency]:
            raise ValueError("Upsampling or forward-filling lower-frequency data is not allowed.")
        if target == frequency and source.aggregation != "none":
            raise ValueError("Use aggregation 'none' when retaining native frequency.")
        if target != frequency and source.aggregation == "none":
            raise ValueError("Downsampling requires an explicit last, mean or sum rule.")
        if source.aggregation == "sum" and frequency in {"daily", "weekly"}:
            raise ValueError("Daily/weekly sums require a verified observation calendar and are unsupported.")
        if re.fullmatch(r"TP\.DK\.(USD|EUR|GBP)\.[AS]\.YTL", source.code) and source.aggregation == "sum":
            raise ValueError("Exchange-rate levels must not be summed.")
    units = {source.code: source_unit(source)[1] for source in plan.inputs}

    def dimensions(node: ast.AST) -> dict[str, int]:
        if isinstance(node, ast.Constant):
            return {}
        if isinstance(node, ast.Call):
            name = node.func.id
            if name == "series":
                return units[node.args[0].value]
            if name == "pct_change":
                dimensions(node.args[0])
                return {}
            if name == "rebase":
                dimensions(node.args[0])
                return {"index": 1}
            if name == "real":
                if dimensions(node.args[1]) != {"index": 1}:
                    raise ValueError("real(x, prices, base) needs a price index (unit: index) as its second argument.")
                return dimensions(node.args[0])
            return dimensions(node.args[0])  # lag, rolling_*, sa, trend keep their input's unit
        if isinstance(node, ast.UnaryOp):
            return dimensions(node.operand)
        if not isinstance(node, ast.BinOp):
            raise ValueError("Unsupported formula node.")
        left, right = dimensions(node.left), dimensions(node.right)
        if isinstance(node.op, (ast.Add, ast.Sub)):
            if left != right:
                raise ValueError("Cannot add or subtract quantities with incompatible units/currencies.")
            return left
        return _combine(left, right, -1 if isinstance(node.op, ast.Div) else 1)

    canonical_output_units: list[str] = []
    for item in outputs:
        tree = validate_formula(item.formula, codes)
        factor, output_dimensions, canonical_label = _unit(item.unit)
        if factor != 1 or dimensions(tree.body) != output_dimensions:
            raise ValueError("Formula dimensions do not match the declared canonical output unit.")
        canonical_output_units.append(canonical_label)
    if len(dict.fromkeys(canonical_output_units)) > 2:
        raise ValueError(
            "A multi-series chart supports at most two distinct output units; "
            "use rebase() or pct_change() to compare more series on a common scale."
        )


def _align(
    data: pd.DataFrame, source: SeriesInput, target: str, start: date, end: date
) -> tuple[pd.Series, list[str]]:
    frequency = _native_frequency(source)
    target = frequency if target == "native" else target
    values = pd.Series(data[source.code].to_numpy(), index=pd.DatetimeIndex(data["period"])).astype(float)
    values = values.loc[(values.index.date >= start) & (values.index.date <= end)]
    values *= source_unit(source)[0]
    warnings = []
    if frequency in PERIODS and values.index.to_period(PERIODS[frequency]).duplicated().any():
        raise ValueError(f"{source.code} contains more than one observation per declared native period.")
    if target in {"daily", "weekly"}:
        values.index.name = "period"
        return values, warnings
    parents = values.index.to_period(PERIODS[target])
    in_range = (parents.start_time.date >= start) & (parents.end_time.date <= end)
    values = values.loc[in_range]
    parents = parents[in_range]
    if frequency == target:
        result = pd.Series(values.to_numpy(), index=parents)
    else:
        result = values.groupby(parents).agg(
            (lambda group: group.iloc[-1]) if source.aggregation == "last" else source.aggregation
        )
        for period, group in values.groupby(parents):
            if frequency in PERIODS:
                children = group.index.to_period(PERIODS[frequency])
                expected = pd.period_range(period.start_time, period.end_time, freq=PERIODS[frequency])
                complete = (
                    children[-1] == expected[-1] and pd.notna(group.iloc[-1])
                    if source.aggregation == "last"
                    else set(children) == set(expected) and group.notna().all()
                )
            else:
                if source.aggregation == "last":
                    observed = group.dropna()
                    complete = (
                        not observed.empty
                        and (period.end_time.date() - observed.index[-1].date()).days <= 7
                    )
                    if complete:
                        result.loc[period] = observed.iloc[-1]
                else:
                    complete = group.notna().all()
            if not complete:
                result.loc[period] = float("nan")
                warnings.append(f"{source.code}: incomplete source observations for {period}; result unavailable.")
    result.index = result.index.to_timestamp()
    result.index.name = "period"
    return result, warnings


def _align_server_aggregated(
    data: pd.DataFrame, source: SeriesInput, target: str, start: date, end: date,
    coverage: tuple[date, date],
) -> tuple[pd.Series, list[str]]:
    """Align one-row-per-period EVDS aggregates, rejecting periods the series does not fully cover.

    EVDS returns a value for partially covered periods (e.g. today's rate as "year-end"), so
    completeness comes from the published START.DATE/END.DATE coverage instead of the rows.
    """
    values = pd.Series(data[source.code].to_numpy(), index=pd.DatetimeIndex(data["period"])).astype(float)
    values *= source_unit(source)[0]
    parents = values.index.to_period(PERIODS[target])
    if parents.duplicated().any():
        raise ValueError(f"{source.code} contains more than one aggregated value per target period.")
    in_range = (parents.start_time.date >= start) & (parents.end_time.date <= end)
    result = pd.Series(values.to_numpy()[in_range], index=parents[in_range])
    first, last = coverage
    native = _native_frequency(source)
    if native in PERIODS:
        # Monthly/quarterly/annual END.DATE labels the start of the last published period.
        last = pd.Period(last, freq=PERIODS[native]).end_time.date()
    tolerance = pd.Timedelta(days=STALE_DAYS)
    warnings = []
    for period in result.index:
        covered = last >= (period.end_time.normalize() - tolerance).date() and (
            source.aggregation == "last" or first <= (period.start_time + tolerance).date()
        )
        if not covered or pd.isna(result.loc[period]):
            result.loc[period] = float("nan")
            warnings.append(f"{source.code}: incomplete source observations for {period}; result unavailable.")
    result.index = result.index.to_timestamp()
    result.index.name = "period"
    return result, warnings


def calculate_indicator(
    indicator: Indicator, start: date, end: date, *, output_root: Path = paths.data_dir() / "indicator_runs",
    research: Mapping | None = None,
    progress: Callable[[str], None] | None = None,
) -> CalculationResult:
    if start > end:
        raise ValueError("Start date must not be after end date.")
    validate_calculation(indicator)
    plan = indicator.plan
    if plan is None:
        raise ValueError("Automatic calculation requires a verified calculation plan.")
    outputs = output_series(indicator)
    codes = {source.code for source in plan.inputs}
    frequency = _native_frequency(plan.inputs[0]) if plan.frequency == "native" else plan.frequency
    lookback = max(formula_lookback(item.formula, codes) for item in outputs)
    fetch_start = start
    if lookback:
        months = lookback * {"monthly": 1, "quarterly": 3, "annual": 12}[frequency]
        fetch_start = (pd.Timestamp(start) - pd.DateOffset(months=months)).date()
    all_base_dates = sorted({base for item in outputs for base in formula_base_dates(item.formula, codes)})
    for base in all_base_dates:
        # rebase/real need their base period even when it precedes the requested range.
        base_start = pd.Period(base, freq=PERIODS[frequency]).start_time.date()
        if base_start > end:
            raise ValueError(f"Base period {base:%Y-%m-%d} is after the requested end date.")
        fetch_start = min(fetch_start, base_start)
    raw = {}
    aligned = {}
    warnings = []
    requests: dict[str, dict] = {}
    for number, source in enumerate(plan.inputs, 1):
        if progress:
            progress(f"Downloading source {number}/{len(plan.inputs)}: {source.code}")
        native = _native_frequency(source)
        if native in SERVER_AGGREGATED and native != frequency and source.aggregation != "none":
            response = evds.fetch_series(
                fetch_start, end, codes=(source.code,), frequency=frequency, aggregation=source.aggregation,
            )
            coverage = evds.fetch_series_coverage(source.code, end)
            data = evds.normalize_series(response, catalog={source.code: source.name})
            aligned[source.code], notices = _align_server_aggregated(
                data, source, frequency, fetch_start, end, coverage,
            )
            requests[source.code] = {
                "aggregated_by": "EVDS", "frequency": frequency, "aggregation": source.aggregation,
                "published_coverage": [coverage[0].isoformat(), coverage[1].isoformat()],
            }
        else:
            response = evds.fetch_series(fetch_start, end, codes=(source.code,))
            data = evds.normalize_series(response, catalog={source.code: source.name})
            aligned[source.code], notices = _align(data, source, plan.frequency, fetch_start, end)
            requests[source.code] = {"aggregated_by": "engine", "native_frequency": native}
        raw[source.code] = response
        warnings.extend(notices)
    data = pd.concat(aligned, axis=1, sort=True).sort_index().reset_index()
    if progress:
        progress("Aligning periods and calculating locally")
    evaluated: dict[str, pd.Series] = {}
    for item in outputs:
        computed, notices = evaluate_formula(item.formula, data, frequency=frequency)
        computed = computed.loc[(computed.index.date >= start) & (computed.index.date <= end)]
        evaluated[item.label] = computed.rename(item.label)
        warnings.extend(f"{item.label}: {notice}" if len(outputs) > 1 else notice for notice in notices)
    values = evaluated[outputs[0].label].rename("value")
    if all(series.dropna().empty for series in evaluated.values()):
        raise ValueError("No common complete periods have valid calculated values. Check the range and alignment.")
    if len(outputs) == 1:
        missing = int(values.isna().sum())
        if missing:
            warnings.append(f"{missing} calculation period(s) are unavailable; missing inputs are not filled.")
    else:
        for label, series in evaluated.items():
            missing = int(series.isna().sum())
            if missing:
                warnings.append(f"{label}: {missing} calculation period(s) are unavailable; missing inputs are not filled.")
    result = CalculationResult(
        indicator, raw, data, values, warnings, datetime.now(timezone.utc).isoformat(),
        start=start, end=end, series=evaluated if len(outputs) > 1 else None,
    )
    output_root.mkdir(parents=True, exist_ok=True)
    directory = output_root / uuid4().hex
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=output_root) as pending:
        staging = Path(pending)
        for code, frame in raw.items():
            frame.to_csv(staging / f"{code}.csv", index=False, encoding="utf-8-sig")
        data.to_csv(staging / "aligned_inputs.csv", index=False, date_format="%Y-%m-%d", encoding="utf-8-sig")
        if len(outputs) == 1:
            values.to_csv(staging / "indicator.csv", date_format="%Y-%m-%d", encoding="utf-8-sig")
        else:
            exported = pd.concat(evaluated, axis=1, sort=True)
            exported.index.name = "period"
            exported.to_csv(staging / "indicator.csv", date_format="%Y-%m-%d", encoding="utf-8-sig")
        (staging / "definition.json").write_text(
            json.dumps(
                {
                    "indicator": asdict(indicator), "start": start.isoformat(), "end": end.isoformat(),
                    "source_start": fetch_start.isoformat(), "lookback_periods": lookback,
                    "retrieved_at": result.retrieved_at, "warnings": warnings,
                    "source_requests": requests,
                },
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )
        if research is not None:
            (staging / "research.json").write_text(
                json.dumps(research, ensure_ascii=False, indent=2), encoding="utf-8",
            )
        staging.rename(directory)
    result.directory = directory
    return result
