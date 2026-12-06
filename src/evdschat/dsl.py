"""Python formula DSL and high-level `calc` / `ask` helpers.

Lets Python users write the exact same safe EVDSChat formula syntax either as
composable Python expressions (`series`, `lag`, `pct_change`, `rolling_mean`,
`rolling_sum`, `rebase`, `real`, `sa`, `trend`) or as single/multi-line string
blocks passed to `calc(...)` — with no AI key required for `calc(...)`.
"""

from __future__ import annotations

import ast
import copy
import math
import re
import textwrap
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd
    from evdschat.workflow import WorkflowResult


_CODE_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_SA_METHODS = {"tramoseats", "x13"}
_VALID_AGGREGATIONS = {"last", "mean", "sum"}
_VALID_FREQUENCIES = {"native", "monthly", "quarterly", "annual"}


def _format_number(value: int | float) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"Expected a number or Expr, got {type(value).__name__}.")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise ValueError("Formula numbers must be finite.")
    return repr(value)


def _format_date(value: str | date) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return date.fromisoformat(value.strip()).isoformat()
    raise TypeError("Expected a YYYY-MM-DD string or datetime.date.")


def _parse_date(value: str | date) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value.strip())
    raise TypeError("Expected a YYYY-MM-DD string or datetime.date.")


def _coerce(value: Expr | int | float) -> Expr:
    if isinstance(value, Expr):
        return value
    return Expr(_format_number(value), _prec=4)


def _wrap(expr: Expr, parent_prec: int, *, is_right: bool = False, op: str = "") -> str:
    need = expr._prec < parent_prec or (
        is_right and expr._prec == parent_prec and op in {"-", "/"}
    )
    return f"({expr.formula})" if need else expr.formula


@dataclass(frozen=True)
class Expr:
    """Lazy EVDSChat formula expression that compiles to the restricted formula syntax."""

    formula: str
    _prec: int = 4

    def __str__(self) -> str:
        return self.formula

    def _binop(self, other: Expr | int | float, op: str, prec: int, *, reverse: bool = False) -> Expr:
        if not isinstance(other, (Expr, int, float)) or isinstance(other, bool):
            return NotImplemented
        rhs = _coerce(other)
        left, right = (rhs, self) if reverse else (self, rhs)
        return Expr(
            f"{_wrap(left, prec)} {op} {_wrap(right, prec, is_right=True, op=op)}",
            _prec=prec,
        )

    def __add__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "+", 1)

    def __radd__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "+", 1, reverse=True)

    def __sub__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "-", 1)

    def __rsub__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "-", 1, reverse=True)

    def __mul__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "*", 2)

    def __rmul__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "*", 2, reverse=True)

    def __truediv__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "/", 2)

    def __rtruediv__(self, other: Expr | int | float) -> Expr:
        return self._binop(other, "/", 2, reverse=True)

    def __neg__(self) -> Expr:
        return Expr(f"-{_wrap(self, 3)}", _prec=3)

    def __pos__(self) -> Expr:
        return Expr(f"+{_wrap(self, 3)}", _prec=3)


def series(code: str) -> Expr:
    """Reference an EVDS series code in a formula expression."""
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
        raise ValueError(f"Invalid EVDS series code: {code!r}")
    return Expr(f'series("{code}")')


def _check_periods(name: str, n: int, low: int, high: int) -> int:
    if isinstance(n, bool) or not isinstance(n, int) or not low <= n <= high:
        raise ValueError(f"{name} period count must be an integer between {low} and {high}.")
    return n


def lag(x: Expr | int | float, n: int) -> Expr:
    """Value `n` calendar periods earlier (1..120)."""
    return Expr(f"lag({_coerce(x).formula}, {_check_periods('lag', n, 1, 120)})")


def pct_change(x: Expr | int | float, n: int) -> Expr:
    """Percentage change over `n` calendar periods: `100 * (x / lag(x, n) - 1)`."""
    return Expr(f"pct_change({_coerce(x).formula}, {_check_periods('pct_change', n, 1, 120)})")


def rolling_mean(x: Expr | int | float, n: int) -> Expr:
    """Trailing `n`-period calendar mean (2..120, complete windows only)."""
    return Expr(f"rolling_mean({_coerce(x).formula}, {_check_periods('rolling_mean', n, 2, 120)})")


def rolling_sum(x: Expr | int | float, n: int) -> Expr:
    """Trailing `n`-period calendar sum (2..120, complete windows only)."""
    return Expr(f"rolling_sum({_coerce(x).formula}, {_check_periods('rolling_sum', n, 2, 120)})")


def rebase(x: Expr | int | float, base: str | date) -> Expr:
    """Rebase `x` so that the `base` period equals 100."""
    return Expr(f'rebase({_coerce(x).formula}, "{_format_date(base)}")')


def real(x: Expr | int | float, cpi: Expr, base: str | date) -> Expr:
    """Deflate `x` into `base`-period prices using price index `cpi`."""
    if not isinstance(cpi, Expr):
        raise TypeError("real() requires an Expr price index as its second argument.")
    return Expr(f'real({_coerce(x).formula}, {cpi.formula}, "{_format_date(base)}")')


def _seasonal_expr(fn: str, x: Expr | int | float, method: str | None) -> Expr:
    inner = _coerce(x).formula
    if method is None:
        return Expr(f"{fn}({inner})")
    if not isinstance(method, str) or method not in _SA_METHODS:
        raise ValueError(f'{fn} method must be "tramoseats" or "x13".')
    return Expr(f'{fn}({inner}, "{method}")')


def sa(x: Expr | int | float, method: str | None = None) -> Expr:
    """Seasonally adjusted series via JDemetra+ (default TRAMO/SEATS, or `"x13"`)."""
    return _seasonal_expr("sa", x, method)


def trend(x: Expr | int | float, method: str | None = None) -> Expr:
    """Trend-cycle component via JDemetra+ (default TRAMO/SEATS, or `"x13"`)."""
    return _seasonal_expr("trend", x, method)


def _substitute_names(node: ast.AST, env: dict[str, ast.expr]) -> ast.expr:
    """Replace local variable references in an expression AST without using eval."""

    class _Substitutor(ast.NodeTransformer):
        def visit_Call(self, call: ast.Call) -> ast.AST:
            # Never substitute function names (series, lag, sa, ...), only their arguments.
            call.args = [self.visit(arg) for arg in call.args]
            return call

        def visit_Name(self, name: ast.Name) -> ast.AST:
            if name.id in env:
                return copy.deepcopy(env[name.id])
            raise ValueError(
                f"Unknown name {name.id!r} in formula. Use series(\"CODE\") or define {name.id} on an earlier line."
            )

    transformed = _Substitutor().visit(copy.deepcopy(node))
    if sum(1 for _ in ast.walk(transformed)) > 150:
        raise ValueError("Expanded formula is too complex.")
    return transformed  # type: ignore[return-value]


def extract_series_codes(formula: str) -> list[str]:
    """Return unique EVDS series codes referenced in a formula string, in appearance order."""
    try:
        tree = ast.parse(formula, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid formula syntax: {formula!r}") from exc
    codes: list[str] = []
    seen: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "series"
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            code = node.args[0].value
            if not _CODE_RE.fullmatch(code):
                raise ValueError(f"Invalid EVDS series code: {code!r}")
            if code not in seen:
                seen.add(code)
                codes.append(code)
    return codes


def parse_formulas(
    spec: str | Expr | Mapping[str, str | Expr],
    *,
    default_name: str = "value",
) -> dict[str, str]:
    """Parse a formula expression, multiline assignment block, or mapping into `{name: formula}`.

    Multiline blocks support `#` comments, blank lines, and reusing earlier variables.
    Variables starting with `_` act as private helpers and are omitted from output columns.
    """
    if isinstance(spec, Expr):
        return {default_name: spec.formula}

    if isinstance(spec, Mapping):
        if not spec:
            raise ValueError("Provide at least one formula.")
        parsed: dict[str, str] = {}
        for label, item in spec.items():
            if not isinstance(label, str) or not label.strip():
                raise ValueError("Output series names must be non-empty strings.")
            clean = label.strip()
            if clean.casefold() == "period":
                raise ValueError("Output series name must not be 'period'.")
            formula_str = item.formula if isinstance(item, Expr) else item
            if not isinstance(formula_str, str) or not formula_str.strip():
                raise ValueError(f"Formula for {clean!r} must be a non-empty string or Expr.")
            parsed[clean] = formula_str.strip()
        return parsed

    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("Provide a non-empty formula string, Expr, or mapping.")

    source = textwrap.dedent(spec).strip()
    try:
        module = ast.parse(source, mode="exec")
    except SyntaxError as exc:
        raise ValueError(f"Invalid formula syntax: {exc.msg}") from exc

    if not module.body:
        raise ValueError("Formula block contains no expressions.")

    if len(module.body) == 1 and isinstance(module.body[0], ast.Expr):
        expanded = _substitute_names(module.body[0].value, {})
        return {default_name: ast.unparse(expanded)}

    env: dict[str, ast.expr] = {}
    outputs: dict[str, str] = {}
    for stmt in module.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
            raise ValueError(
                "Multi-line formula blocks may contain only `name = expression` lines and `#` comments."
            )
        target = stmt.targets[0].id
        if target.casefold() == "period":
            raise ValueError("Output series name must not be 'period'.")
        if target in env:
            raise ValueError(f"Duplicate formula name in block: {target!r}.")
        expanded = _substitute_names(stmt.value, env)
        env[target] = expanded
        if not target.startswith("_"):
            outputs[target] = ast.unparse(expanded)

    if not outputs:
        raise ValueError("Formula block defines only private (`_`-prefixed) helpers and no output series.")
    return outputs


@dataclass
class CalcResult:
    """Result returned by `evdschat.calc(...)`."""

    frame: pd.DataFrame
    values: pd.Series
    series: dict[str, pd.Series]
    formulas: dict[str, str]
    frequency: str | None
    warnings: list[str]
    aligned: pd.DataFrame
    raw: dict[str, pd.DataFrame]
    metadata: dict[str, dict[str, str]]
    units: dict[str, str]
    start: date | None
    end: date | None
    retrieved_at: str

    @property
    def df(self) -> pd.DataFrame:
        """Calculated series as a period-indexed pandas DataFrame."""
        return self.frame

    def __getitem__(self, key: str) -> pd.Series:
        return self.frame[key]

    def to_csv(self, path: str | Path) -> Path:
        target = Path(path)
        self.frame.to_csv(target, date_format="%Y-%m-%d", encoding="utf-8-sig")
        return target


def _metadata_unit(metadata: Mapping[str, str]) -> str:
    unit = next((metadata[key] for key in ("UNIT", "UNIT.STR", "UNIT.NAME", "BIRIM") if metadata.get(key)), "")
    if unit:
        return unit
    names = [metadata.get(key, "") for key in ("SERIE.NAME", "SERIE.NAME.ENG")]
    if any(
        name.casefold() == "general index"
        or (
            re.search(r"\b(?:endeks|index)\b", name, re.IGNORECASE)
            and re.search(r"\b\d{4}\s*=\s*100\b", name)
            and not re.search(r"değişim|change|growth|inflation|oran|rate|yüzde|%", name, re.IGNORECASE)
        )
        for name in names
    ):
        return "index"
    return ""


def _resolve_aggregation(code: str, native: str, target: str, aggregation: str | Mapping[str, str]) -> str:
    if native == target:
        return "none"
    chosen = aggregation.get(code, "last") if isinstance(aggregation, Mapping) else aggregation
    if chosen not in _VALID_AGGREGATIONS:
        raise ValueError(f"Unsupported aggregation {chosen!r} for {code}; use 'last', 'mean', or 'sum'.")
    if chosen == "sum" and native in {"daily", "weekly"}:
        raise ValueError(f"{code}: daily/weekly sums are unsupported; use 'last' or 'mean'.")
    return chosen


def calc(
    formula: str | Expr | Mapping[str, str | Expr],
    *,
    start: str | date = date(2010, 1, 1),
    end: str | date | None = None,
    frequency: str | None = None,
    aggregation: str | Mapping[str, str] = "last",
    scale_units: bool = True,
    data: pd.DataFrame | None = None,
    name: str | None = None,
) -> CalcResult:
    """Evaluate an EVDSChat formula string, multiline block, mapping, or `Expr` locally.

    When `data` is omitted, downloads only the referenced EVDS series via `evdspy`
    (with metadata lookup, automatic lookback for `lag`/`pct_change`/`rolling_*`/`sa`,
    calendar alignment, and optional canonical unit scaling) — no AI key required.
    """
    import pandas as pd

    from evdschat import evds, paths
    from evdschat.calculation import (
        FREQUENCIES,
        PERIODS,
        RANK,
        SERVER_AGGREGATED,
        _align,
        _align_server_aggregated,
        source_unit,
    )
    from evdschat.indicators import (
        SeriesInput,
        evaluate_formula,
        formula_base_dates,
        formula_lookback,
        uses_calendar,
        uses_seasonal,
        validate_formula,
    )

    if frequency is not None and frequency not in _VALID_FREQUENCIES:
        raise ValueError("frequency must be 'native', 'monthly', 'quarterly', or 'annual'.")

    formulas = parse_formulas(formula, default_name=name or "value")
    codes: list[str] = []
    seen_codes: set[str] = set()
    for expr_str in formulas.values():
        expr_codes = extract_series_codes(expr_str)
        validate_formula(expr_str, expr_codes)
        for code in expr_codes:
            if code not in seen_codes:
                seen_codes.add(code)
                codes.append(code)
    if not codes:
        raise ValueError("Formula must reference at least one series(\"CODE\").")

    if data is not None:
        frame_in = data.copy()
        if "period" not in frame_in.columns:
            if "Tarih" in frame_in.columns:
                frame_in = evds.normalize_series(frame_in, catalog=codes)
            elif isinstance(frame_in.index, pd.DatetimeIndex):
                frame_in = frame_in.reset_index().rename(columns={frame_in.index.name or "index": "period"})
            else:
                raise ValueError("Offline `data` must have a 'period' column, 'Tarih' column, or DatetimeIndex.")
        missing = [code for code in codes if code not in frame_in.columns]
        if missing:
            raise ValueError(f"Offline `data` is missing series columns: {', '.join(missing)}")
        eval_freq = None if frequency in {None, "native"} else frequency
        evaluated: dict[str, pd.Series] = {}
        warnings: list[str] = []
        for label, expr_str in formulas.items():
            computed, notices = evaluate_formula(expr_str, frame_in, frequency=eval_freq)
            evaluated[label] = computed.rename(label)
            warnings.extend(f"{label}: {notice}" if len(formulas) > 1 else notice for notice in notices)
        out_frame = pd.concat(evaluated, axis=1, sort=True)
        out_frame.index.name = "period"
        first = next(iter(evaluated))
        return CalcResult(
            frame=out_frame,
            values=evaluated[first],
            series=evaluated,
            formulas=formulas,
            frequency=eval_freq,
            warnings=warnings,
            aligned=frame_in,
            raw={},
            metadata={},
            units={},
            start=None,
            end=None,
            retrieved_at=datetime.now(timezone.utc).isoformat(),
        )

    start_date = _parse_date(start)
    end_date = date.today() if end is None else _parse_date(end)
    if start_date > end_date:
        raise ValueError("Start date must not be after end date.")

    paths.load_env()
    warnings: list[str] = []
    metadata_map: dict[str, dict[str, str]] = {}
    native_freqs: dict[str, str] = {}
    raw_units: dict[str, str] = {}
    names_map: dict[str, str] = {}

    for code in codes:
        meta = evds.fetch_series_metadata(code)
        metadata_map[code] = meta
        freq_str = meta.get("FREQUENCY.STR", "").strip().upper()
        native = FREQUENCIES.get(freq_str)
        if native is None:
            raise ValueError(f"{code}: unsupported or missing native frequency in EVDS metadata ({freq_str!r}).")
        native_freqs[code] = native
        names_map[code] = meta.get("SERIE.NAME.ENG") or meta.get("SERIE.NAME") or code
        raw_units[code] = _metadata_unit(meta)

    coarsest = max(native_freqs.values(), key=RANK.__getitem__)
    if frequency is None:
        if len(set(native_freqs.values())) == 1:
            target = coarsest
        else:
            target = coarsest if coarsest in PERIODS else "monthly"
        plan_freq = "native" if len(set(native_freqs.values())) == 1 and target not in PERIODS else target
    elif frequency == "native":
        if len(set(native_freqs.values())) != 1:
            raise ValueError("Mixed native frequencies require an explicit target frequency ('monthly', 'quarterly', or 'annual').")
        target = coarsest
        plan_freq = "native"
    else:
        target = frequency
        plan_freq = frequency

    for code, native in native_freqs.items():
        if RANK[target] < RANK[native]:
            raise ValueError(
                f"{code}: cannot upsample {native} series to {target} target frequency."
            )

    code_set = set(codes)
    if any(uses_calendar(expr_str, code_set) for expr_str in formulas.values()) and target not in PERIODS:
        raise ValueError(
            "Calendar functions (lag, pct_change, rolling_*, rebase, real) require a monthly, quarterly, or annual target frequency."
        )
    if any(uses_seasonal(expr_str, code_set) for expr_str in formulas.values()):
        if target not in {"monthly", "quarterly"}:
            raise ValueError("sa() and trend() require a monthly or quarterly target frequency.")
        from evdschat.seasonal import unavailable_reason

        reason = unavailable_reason()
        if reason:
            raise ValueError(reason)

    inputs: list[SeriesInput] = []
    resolved_units: dict[str, str] = {}
    for code in codes:
        native = native_freqs[code]
        agg = _resolve_aggregation(code, native, target, aggregation)
        freq_str = metadata_map[code]["FREQUENCY.STR"]
        raw_unit = raw_units[code]
        if scale_units and raw_unit:
            candidate = SeriesInput(code, names_map[code], freq_str, raw_unit, agg)
            try:
                _, _, canonical = source_unit(candidate)
            except ValueError:
                warnings.append(f"{code}: unrecognized EVDS unit {raw_unit!r}; kept in unscaled source units.")
                inputs.append(SeriesInput(code, names_map[code], freq_str, "ratio", agg))
                resolved_units[code] = raw_unit
            else:
                inputs.append(candidate)
                resolved_units[code] = canonical
        else:
            if scale_units and not raw_unit:
                warnings.append(f"{code}: EVDS metadata has no unit; kept in unscaled source units.")
            inputs.append(SeriesInput(code, names_map[code], freq_str, "ratio", agg))
            resolved_units[code] = raw_unit or "source units"

    lookback = max(formula_lookback(expr_str, code_set) for expr_str in formulas.values())
    fetch_start = start_date
    if lookback:
        months = lookback * {"monthly": 1, "quarterly": 3, "annual": 12}[target]
        fetch_start = (pd.Timestamp(start_date) - pd.DateOffset(months=months)).date()
    all_base_dates = sorted({base for expr_str in formulas.values() for base in formula_base_dates(expr_str, code_set)})
    for base in all_base_dates:
        base_start = pd.Period(base, freq=PERIODS[target]).start_time.date()
        if base_start > end_date:
            raise ValueError(f"Base period {base:%Y-%m-%d} is after the requested end date.")
        fetch_start = min(fetch_start, base_start)

    raw_frames: dict[str, pd.DataFrame] = {}
    aligned_cols: dict[str, pd.Series] = {}
    for source in inputs:
        native = native_freqs[source.code]
        if native in SERVER_AGGREGATED and native != target and source.aggregation != "none":
            response = evds.fetch_series(
                fetch_start, end_date, codes=(source.code,), frequency=target, aggregation=source.aggregation,
            )
            coverage = evds.fetch_series_coverage(source.code, end_date)
            normalized = evds.normalize_series(response, catalog={source.code: source.name})
            aligned_cols[source.code], notices = _align_server_aggregated(
                normalized, source, target, fetch_start, end_date, coverage,
            )
        else:
            response = evds.fetch_series(fetch_start, end_date, codes=(source.code,))
            normalized = evds.normalize_series(response, catalog={source.code: source.name})
            aligned_cols[source.code], notices = _align(normalized, source, plan_freq, fetch_start, end_date)
        raw_frames[source.code] = response
        warnings.extend(notices)

    aligned_df = pd.concat(aligned_cols, axis=1, sort=True).sort_index().reset_index()
    eval_freq = target if target in PERIODS else None
    evaluated = {}
    for label, expr_str in formulas.items():
        computed, notices = evaluate_formula(expr_str, aligned_df, frequency=eval_freq)
        computed = computed.loc[(computed.index.date >= start_date) & (computed.index.date <= end_date)]
        evaluated[label] = computed.rename(label)
        warnings.extend(f"{label}: {notice}" if len(formulas) > 1 else notice for notice in notices)

    if all(col.dropna().empty for col in evaluated.values()):
        raise ValueError("No common complete periods have valid calculated values. Check the range and alignment.")

    out_frame = pd.concat(evaluated, axis=1, sort=True)
    out_frame.index.name = "period"
    first = next(iter(evaluated))
    return CalcResult(
        frame=out_frame,
        values=evaluated[first],
        series=evaluated,
        formulas=formulas,
        frequency=target,
        warnings=warnings,
        aligned=aligned_df,
        raw=raw_frames,
        metadata=metadata_map,
        units=resolved_units,
        start=start_date,
        end=end_date,
        retrieved_at=datetime.now(timezone.utc).isoformat(),
    )


def ask(
    question: str,
    *,
    start: str | date = date(2010, 1, 1),
    end: str | date | None = None,
    consent: bool = True,
    progress: Callable[[str], None] | None = None,
    output_root: Path | None = None,
) -> WorkflowResult:
    """Discover EVDS series via TCMB MCP, plan with the configured AI provider, and calculate locally."""
    from evdschat import paths
    from evdschat.workflow import run_indicator_request

    paths.load_env()
    start_date = _parse_date(start)
    end_date = date.today() if end is None else _parse_date(end)
    kwargs = {"output_root": output_root} if output_root is not None else {}
    return run_indicator_request(
        question, start_date, end_date, consent=consent, progress=progress, **kwargs,
    )
