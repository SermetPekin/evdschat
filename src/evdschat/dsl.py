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
    from evdschat.calculation import CalculationResult
    from evdschat.workflow import WorkflowResult


_CODE_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_FX_QUOTE_RE = re.compile(r"TP\.DK\.(USD|EUR|GBP)\.[AS]\.YTL")
_SA_METHODS = {"tramoseats", "x13"}
_DOWNSAMPLE_AGGS = {"last", "mean", "sum"}
_ALL_AGGS = {"none", "last", "mean", "sum"}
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


def series(code: str, *, agg: str | None = None) -> Expr:
    """Reference an EVDS series code, with optional downsampling rule (`last`, `mean`, `sum`, `none`)."""
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
        raise ValueError(f"Invalid EVDS series code: {code!r}")
    if agg is None:
        return Expr(f'series("{code}")')
    if not isinstance(agg, str) or agg not in _ALL_AGGS:
        raise ValueError(f"Invalid agg {agg!r} for {code}; use 'last', 'mean', 'sum', or 'none'.")
    return Expr(f'series("{code}", agg="{agg}")')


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


def _extract_and_strip_series_options(
    node: ast.expr,
    inline_aggs: dict[str, str],
) -> tuple[ast.expr, list[str]]:
    """Collect `series("CODE", agg=...)` options and strip `agg` to canonical `series("CODE")`."""
    codes: list[str] = []
    seen: set[str] = set()
    cloned = copy.deepcopy(node)
    for item in ast.walk(cloned):
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id == "series":
            if (
                len(item.args) != 1
                or not isinstance(item.args[0], ast.Constant)
                or not isinstance(item.args[0].value, str)
            ):
                raise ValueError('series takes one quoted code, e.g. series("SERIES_CODE").')
            code = item.args[0].value
            if not _CODE_RE.fullmatch(code):
                raise ValueError(f"Invalid EVDS series code: {code!r}")
            for kw in item.keywords:
                if kw.arg != "agg":
                    raise ValueError(
                        f"Unsupported keyword argument {kw.arg!r} in series({code!r}). Only `agg` is supported."
                    )
                if not isinstance(kw.value, ast.Constant) or not isinstance(kw.value.value, str):
                    raise ValueError(f"series({code!r}) agg must be a quoted string ('last', 'mean', 'sum', or 'none').")
                agg_value = kw.value.value
                if agg_value not in _ALL_AGGS:
                    raise ValueError(
                        f"Invalid agg {agg_value!r} for {code}; use 'last', 'mean', 'sum', or 'none'."
                    )
                previous = inline_aggs.get(code)
                if previous is not None and previous != agg_value:
                    raise ValueError(
                        f"{code}: conflicting agg rules ({previous!r} vs {agg_value!r}) in the same calculation."
                    )
                inline_aggs[code] = agg_value
            item.keywords = []
            if code not in seen:
                seen.add(code)
                codes.append(code)
    return cloned, codes


def extract_series_codes(formula: str) -> list[str]:
    """Return unique EVDS series codes referenced in a formula string, in appearance order."""
    try:
        tree = ast.parse(formula, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid formula syntax: {formula!r}") from exc
    _, codes = _extract_and_strip_series_options(tree.body, {})
    return codes


_CELL_PREFIX = "__cell__."
_FREQ_TO_EVDS = {
    "daily": "GÜNLÜK",
    "weekly": "HAFTALIK",
    "monthly": "AYLIK",
    "quarterly": "ÜÇ AYLIK",
    "annual": "YILLIK",
}


def _infer_series_frequency(values: pd.Series) -> str:
    """Infer native frequency ('daily', 'weekly', 'monthly', 'quarterly', 'annual') from a DatetimeIndex."""
    import pandas as pd

    idx = pd.DatetimeIndex(values.index).dropna().sort_values().unique()
    if len(idx) < 2:
        return "monthly"
    deltas = idx.to_series().diff().dropna().dt.days
    median_days = float(deltas.median())
    if median_days <= 3:
        return "daily"
    if median_days <= 10:
        return "weekly"
    if median_days <= 45:
        return "monthly"
    if median_days <= 120:
        return "quarterly"
    return "annual"


def parse_dsl(
    spec: str | Expr | Mapping[str, str | Expr],
    *,
    default_name: str = "value",
    external_vars: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Parse a formula, multiline block, or mapping into `(canonical_formulas, inline_aggs)`.

    Multiline blocks support `#` comments, blank lines, and reusing earlier variables.
    Variables starting with `_` act as private helpers and are omitted from output columns.
    Optional `agg="..."` inside `series("CODE", agg="...")` is extracted into `inline_aggs`
    and stripped from the returned canonical formula strings.
    When `external_vars` is supplied (mapping variable name -> series code), formulas may
    reference those upstream variables directly by name.
    """
    inline_aggs: dict[str, str] = {}
    base_env: dict[str, ast.expr] = {
        var: ast.parse(f"series({code!r})", mode="eval").body
        for var, code in (external_vars or {}).items()
    }

    if isinstance(spec, Expr):
        try:
            tree = ast.parse(spec.formula, mode="eval")
        except SyntaxError as exc:
            raise ValueError(f"Invalid formula syntax: {exc.msg}") from exc
        expanded = _substitute_names(tree.body, base_env) if base_env else tree.body
        stripped, _ = _extract_and_strip_series_options(expanded, inline_aggs)
        return {default_name: ast.unparse(stripped)}, inline_aggs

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
            try:
                tree = ast.parse(formula_str.strip(), mode="eval")
            except SyntaxError as exc:
                raise ValueError(f"Invalid formula syntax for {clean!r}: {exc.msg}") from exc
            expanded = _substitute_names(tree.body, base_env) if base_env else tree.body
            stripped, _ = _extract_and_strip_series_options(expanded, inline_aggs)
            parsed[clean] = ast.unparse(stripped)
        return parsed, inline_aggs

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
        expanded = _substitute_names(module.body[0].value, base_env)
        stripped, _ = _extract_and_strip_series_options(expanded, inline_aggs)
        return {default_name: ast.unparse(stripped)}, inline_aggs

    env: dict[str, ast.expr] = dict(base_env)
    local_names: set[str] = set()
    outputs: dict[str, str] = {}
    for stmt in module.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
            raise ValueError(
                "Multi-line formula blocks may contain only `name = expression` lines and `#` comments."
            )
        target = stmt.targets[0].id
        if target.casefold() == "period":
            raise ValueError("Output series name must not be 'period'.")
        if target in local_names:
            raise ValueError(f"Duplicate formula name in block: {target!r}.")
        expanded = _substitute_names(stmt.value, env)
        env[target] = expanded
        local_names.add(target)
        if not target.startswith("_"):
            stripped, _ = _extract_and_strip_series_options(expanded, inline_aggs)
            outputs[target] = ast.unparse(stripped)

    if not outputs:
        raise ValueError("Formula block defines only private (`_`-prefixed) helpers and no output series.")
    return outputs, inline_aggs


def parse_formulas(
    spec: str | Expr | Mapping[str, str | Expr],
    *,
    default_name: str = "value",
) -> dict[str, str]:
    """Parse a formula expression, multiline assignment block, or mapping into `{name: canonical_formula}`."""
    formulas, _ = parse_dsl(spec, default_name=default_name)
    return formulas


@dataclass
class CalcResult:
    """Result returned by `evdschat.calc(...)`."""

    frame: pd.DataFrame
    values: pd.Series
    series: dict[str, pd.Series]
    formulas: dict[str, str]
    frequency: str | None
    aggregations: dict[str, str]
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
    quote = _FX_QUOTE_RE.fullmatch(metadata.get("SERIE.CODE", "").strip())
    if quote and any(re.search(rf"\b{quote[1]}\b", name) for name in names):
        return "Türk lirası"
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


def _series_name(code: str, metadata: Mapping[str, str]) -> str:
    """Return a display name from EVDS metadata, preserving FX currency tags for quote verification."""
    eng = metadata.get("SERIE.NAME.ENG", "").strip()
    tr = metadata.get("SERIE.NAME", "").strip()
    quote = _FX_QUOTE_RE.fullmatch(code)
    if quote:
        currency = quote[1]
        for candidate in (eng, tr):
            if candidate and re.search(rf"\b{currency}\b", candidate):
                return candidate
    return eng or tr or code


def _unscaled_placeholder_unit(code: str, series_name: str) -> str:
    """Return a unit string whose scaling factor is 1.0 and passes calculation.source_unit."""
    quote = _FX_QUOTE_RE.fullmatch(code)
    if quote and re.search(rf"\b{quote[1]}\b", series_name):
        return "Türk lirası"
    return "ratio"


def resolve_aggregation(
    code: str,
    native: str,
    target: str,
    *,
    inline_agg: str | None = None,
    calc_aggregation: str | Mapping[str, str] | None = None,
) -> str:
    """Resolve and validate the aggregation rule for one input series without silent guessing.

    - A string `calc_aggregation` acts as the default rule for any downsampled series that does
      not specify an inline `series(..., agg=...)`, and is ignored for series already at `target`.
    - A mapping `calc_aggregation` specifies explicit per-series rules and conflicts with a
      different inline `agg=` on the same code.
    """
    is_mapping = isinstance(calc_aggregation, Mapping)
    if calc_aggregation is None:
        calc_agg: str | None = None
    elif is_mapping:
        calc_agg = calc_aggregation.get(code)
    elif isinstance(calc_aggregation, str):
        calc_agg = calc_aggregation
    else:
        raise TypeError("aggregation must be None, a string ('last', 'mean', 'sum', 'none'), or a {code: rule} mapping.")

    if calc_agg is not None and calc_agg not in _ALL_AGGS:
        raise ValueError(f"Unsupported aggregation {calc_agg!r} for {code}; use 'last', 'mean', 'sum', or 'none'.")
    if is_mapping and inline_agg is not None and calc_agg is not None and inline_agg != calc_agg:
        raise ValueError(
            f"{code}: conflicting aggregation rules (series(..., agg={inline_agg!r}) vs aggregation={calc_agg!r})."
        )

    if native == target:
        per_series = inline_agg if inline_agg is not None else (calc_agg if is_mapping else None)
        if per_series is not None and per_series != "none":
            raise ValueError(
                f"{code}: already {native} (matches target frequency); omit agg or use agg='none'."
            )
        return "none"

    explicit = inline_agg if inline_agg is not None else calc_agg
    if explicit is None or explicit == "none":
        raise ValueError(
            f"{code}: downsampling from {native} to {target} requires an explicit aggregation "
            f"('last', 'mean', or 'sum'). Specify series(\"{code}\", agg=\"...\") or calc(..., aggregation=\"...\")."
        )
    if explicit not in _DOWNSAMPLE_AGGS:
        raise ValueError(f"Unsupported aggregation {explicit!r} for {code}; use 'last', 'mean', or 'sum'.")
    if explicit == "sum" and native in {"daily", "weekly"}:
        raise ValueError(f"{code}: daily/weekly sums are unsupported; use 'last' or 'mean'.")
    if explicit == "sum" and _FX_QUOTE_RE.fullmatch(code):
        raise ValueError(f"{code}: exchange-rate levels must not be summed.")
    return explicit


def calc(
    formula: str | Expr | Mapping[str, str | Expr],
    *,
    start: str | date = date(2010, 1, 1),
    end: str | date | None = None,
    frequency: str | None = None,
    aggregation: str | Mapping[str, str] | None = None,
    scale_units: bool = True,
    unit_overrides: Mapping[str, str] | None = None,
    external_series: Mapping[str, pd.Series] | None = None,
    external_units: Mapping[str, str] | None = None,
    external_frequencies: Mapping[str, str] | None = None,
    data: pd.DataFrame | None = None,
    name: str | None = None,
) -> CalcResult:
    """Evaluate an EVDSChat formula string, multiline block, mapping, or `Expr` locally.

    When `data` is omitted, downloads only the referenced EVDS series via `evdspy`
    (with metadata lookup, automatic lookback for `lag`/`pct_change`/`rolling_*`/`sa`,
    calendar alignment, and optional canonical unit scaling) — no AI key required.

    Downsampling (when an input's native frequency is finer than the target frequency)
    requires an explicit aggregation rule via `series("CODE", agg="last"|"mean"|"sum")`
    or `calc(..., aggregation=...)`; same-frequency inputs need no `agg`.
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

    external_vars = {
        var: f"{_CELL_PREFIX}{var}"
        for var in (external_series or {})
        if isinstance(var, str) and var.isidentifier()
    }
    formulas, inline_aggs = parse_dsl(formula, default_name=name or "value", external_vars=external_vars)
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
        if any(agg != "none" for agg in inline_aggs.values()) or (
            isinstance(aggregation, str) and aggregation != "none"
        ) or (isinstance(aggregation, Mapping) and any(v != "none" for v in aggregation.values())):
            raise ValueError("Offline `data=` mode does not resample; omit agg/aggregation or fetch from EVDS.")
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
            aggregations={code: "none" for code in codes},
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

    if isinstance(aggregation, Mapping):
        unknown_agg_codes = [code for code in aggregation if code not in seen_codes]
        if unknown_agg_codes:
            raise ValueError(f"aggregation references series not in formula: {', '.join(unknown_agg_codes)}")

    external_code_map: dict[str, str] = {}
    for code in codes:
        if external_series:
            if code.startswith(_CELL_PREFIX) and code[len(_CELL_PREFIX):] in external_series:
                external_code_map[code] = code[len(_CELL_PREFIX):]
            elif code in external_series:
                external_code_map[code] = code

    if any(code not in external_code_map for code in codes):
        paths.load_env()
    warnings = []
    metadata_map: dict[str, dict[str, str]] = {}
    native_freqs: dict[str, str] = {}
    raw_units: dict[str, str] = {}
    names_map: dict[str, str] = {}

    for code in codes:
        if code in external_code_map:
            var = external_code_map[code]
            ext_s = external_series[var]  # type: ignore[index]
            ext_freq = (external_frequencies or {}).get(var)
            native = ext_freq if ext_freq in RANK else _infer_series_frequency(ext_s)
            freq_str = _FREQ_TO_EVDS.get(native, "AYLIK")
            ext_unit = (external_units or {}).get(var, "") or "source units"
            metadata_map[code] = {
                "SERIE.CODE": var,
                "SERIE.NAME": f"Notebook cell variable: {var}",
                "FREQUENCY.STR": freq_str,
                "UNIT": ext_unit,
            }
            native_freqs[code] = native
            names_map[code] = f"Notebook cell variable: {var}"
            raw_units[code] = ext_unit
            continue
        meta = evds.fetch_series_metadata(code)
        metadata_map[code] = meta
        freq_str = meta.get("FREQUENCY.STR", "").strip().upper()
        native = FREQUENCIES.get(freq_str)
        if native is None:
            raise ValueError(f"{code}: unsupported or missing native frequency in EVDS metadata ({freq_str!r}).")
        native_freqs[code] = native
        names_map[code] = _series_name(code, meta)
        override = (unit_overrides.get(code, "").strip() if unit_overrides else "")
        raw_units[code] = override or _metadata_unit(meta)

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
    resolved_aggs: dict[str, str] = {}
    for code in codes:
        native = native_freqs[code]
        agg = resolve_aggregation(
            code, native, target, inline_agg=inline_aggs.get(code), calc_aggregation=aggregation,
        )
        resolved_aggs[code] = agg
        freq_str = metadata_map[code]["FREQUENCY.STR"]
        raw_unit = raw_units[code]
        if code in external_code_map:
            # Upstream notebook cell outputs are already in canonical units; never rescale again.
            inputs.append(SeriesInput(code, names_map[code], freq_str, "ratio", agg))
            resolved_units[code] = raw_unit or "source units"
        elif scale_units and raw_unit:
            candidate = SeriesInput(code, names_map[code], freq_str, raw_unit, agg)
            try:
                _, _, canonical = source_unit(candidate)
            except ValueError:
                warnings.append(f"{code}: unrecognized EVDS unit {raw_unit!r}; kept in unscaled source units.")
                inputs.append(SeriesInput(code, names_map[code], freq_str, _unscaled_placeholder_unit(code, names_map[code]), agg))
                resolved_units[code] = raw_unit
            else:
                inputs.append(candidate)
                resolved_units[code] = canonical
        else:
            if scale_units and not raw_unit:
                warnings.append(f"{code}: EVDS metadata has no unit; kept in unscaled source units.")
            inputs.append(SeriesInput(code, names_map[code], freq_str, _unscaled_placeholder_unit(code, names_map[code]), agg))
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
        if source.code in external_code_map:
            var = external_code_map[source.code]
            ext_s = external_series[var].dropna()  # type: ignore[index]
            ext_df = pd.DataFrame({
                "period": pd.DatetimeIndex(ext_s.index),
                source.code: pd.to_numeric(ext_s.to_numpy(), errors="raise").astype(float),
            }).sort_values("period").reset_index(drop=True)
            aligned_cols[source.code], notices = _align(ext_df, source, plan_freq, fetch_start, end_date)
            warnings.extend(notices)
            continue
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
        aggregations=resolved_aggs,
        warnings=warnings,
        aligned=aligned_df,
        raw=raw_frames,
        metadata=metadata_map,
        units=resolved_units,
        start=start_date,
        end=end_date,
        retrieved_at=datetime.now(timezone.utc).isoformat(),
    )


def _infer_output_unit(formula: str, input_units: Mapping[str, str]) -> str:
    """Best-effort canonical output unit label from an AST formula and source units."""
    try:
        tree = ast.parse(formula, mode="eval")
    except SyntaxError:
        return "source units"

    def infer(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant):
            return ""
        if isinstance(node, ast.UnaryOp):
            return infer(node.operand)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            if fn == "series" and node.args and isinstance(node.args[0], ast.Constant):
                return input_units.get(str(node.args[0].value), "source units")
            if fn == "pct_change":
                return "%"
            if fn == "rebase":
                return "index"
            if fn in {"lag", "rolling_mean", "rolling_sum", "sa", "trend", "real"} and node.args:
                return infer(node.args[0])
        if isinstance(node, ast.BinOp):
            left, right = infer(node.left), infer(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                return left if left and left == right else (left or right)
            if isinstance(node.op, ast.Div):
                if left and right and left == right:
                    return "ratio"
                if left and not right:
                    return left
                if left and right and "/" in right:
                    num, den = (part.strip() for part in right.split("/", 1))
                    if num == left:
                        return den
            if isinstance(node.op, ast.Mult):
                if left == "ratio" and isinstance(node.right, ast.Constant) and node.right.value == 100:
                    return "%"
                if right == "ratio" and isinstance(node.left, ast.Constant) and node.left.value == 100:
                    return "%"
                if left and right and "/" in right:
                    num, den = (part.strip() for part in right.split("/", 1))
                    if den == left:
                        return num
                if left and right and "/" in left:
                    num, den = (part.strip() for part in left.split("/", 1))
                    if den == right:
                        return num
                if left and not right:
                    return left
                if right and not left:
                    return right
        return None

    return infer(tree.body) or "source units"


def calculate_manual(
    formula: str,
    start: date,
    end: date,
    *,
    name: str = "",
    unit: str = "",
    description: str = "",
    frequency: str | None = None,
    output_root: Path | None = None,
) -> CalculationResult:
    """Evaluate a user-written formula or multi-line block directly against EVDS and return a CalculationResult.

    Used by the dashboard's *Write your own formula* editor so any EVDS ticker can be
    calculated, plotted, downloaded, and saved without AI discovery.
    """
    from evdschat import evds, paths
    from evdschat.calculation import (
        FREQUENCIES,
        PERIODS,
        RANK,
        CalculationResult,
        calculate_indicator,
        source_unit,
        validate_calculation,
    )
    from evdschat.indicators import CalculationPlan, Indicator, OutputSeries, SeriesInput, validate_formula

    if not isinstance(formula, str) or not formula.strip():
        raise ValueError("Enter a formula using series(\"CODE\").")
    if start > end:
        raise ValueError("Start date must not be after end date.")
    if frequency is not None and frequency not in _VALID_FREQUENCIES:
        raise ValueError("frequency must be 'native', 'monthly', 'quarterly', or 'annual'.")

    clean_name = name.strip() or "Manual indicator"
    formulas, inline_aggs = parse_dsl(formula, default_name=clean_name)
    if len(formulas) > 6:
        raise ValueError("A manual formula block supports at most 6 output series.")

    codes: list[str] = []
    seen: set[str] = set()
    for expr_str in formulas.values():
        expr_codes = extract_series_codes(expr_str)
        validate_formula(expr_str, expr_codes)
        for code in expr_codes:
            if code not in seen:
                seen.add(code)
                codes.append(code)
    if not codes:
        raise ValueError("Formula must reference at least one series(\"CODE\").")

    paths.load_env()
    metadata_map: dict[str, dict[str, str]] = {}
    native_freqs: dict[str, str] = {}
    for code in codes:
        meta = evds.fetch_series_metadata(code)
        metadata_map[code] = meta
        freq_str = meta.get("FREQUENCY.STR", "").strip().upper()
        native = FREQUENCIES.get(freq_str)
        if native is None:
            raise ValueError(f"{code}: unsupported or missing native frequency in EVDS metadata ({freq_str!r}).")
        native_freqs[code] = native

    coarsest = max(native_freqs.values(), key=RANK.__getitem__)
    if frequency is None:
        target = coarsest if (len(set(native_freqs.values())) == 1 or coarsest in PERIODS) else "monthly"
        plan_freq = "native" if len(set(native_freqs.values())) == 1 and target not in PERIODS else target
    elif frequency == "native":
        if len(set(native_freqs.values())) != 1:
            raise ValueError("Mixed native frequencies require an explicit target frequency ('monthly', 'quarterly', or 'annual').")
        target, plan_freq = coarsest, "native"
    else:
        target, plan_freq = frequency, frequency

    for code, native in native_freqs.items():
        if RANK[target] < RANK[native]:
            raise ValueError(f"{code}: cannot upsample {native} series to {target} target frequency.")

    series_inputs: list[SeriesInput] = []
    canonical_units: dict[str, str] = {}
    for code in codes:
        meta = metadata_map[code]
        native = native_freqs[code]
        agg = resolve_aggregation(code, native, target, inline_agg=inline_aggs.get(code))
        series_name = _series_name(code, meta)
        freq_str = meta["FREQUENCY.STR"]
        raw_unit = _metadata_unit(meta) or "source units"
        raw_datagroup = meta.get("DATAGROUP.CODE", "").strip()
        datagroup = raw_datagroup if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", raw_datagroup) else ""
        candidate = SeriesInput(
            code=code, name=series_name, frequency=freq_str, unit=raw_unit, aggregation=agg, datagroup=datagroup,
        )
        series_inputs.append(candidate)
        try:
            _, _, canonical_units[code] = source_unit(candidate)
        except ValueError:
            canonical_units[code] = raw_unit

    items = list(formulas.items())
    first_label, first_formula = items[0]
    resolved_name = name.strip() or (first_label if len(items) == 1 else "Manual indicator")
    resolved_desc = description.strip() or f"Manual EVDS formula ({', '.join(codes)})."
    output_items: list[OutputSeries] = []
    for idx, (label, expr_str) in enumerate(items):
        inferred = _infer_output_unit(expr_str, canonical_units)
        item_unit = (unit.strip() if idx == 0 and unit.strip() else "") or inferred
        output_items.append(OutputSeries(label=label, formula=expr_str, unit=item_unit))

    primary_unit = output_items[0].unit
    plan = CalculationPlan(
        frequency=plan_freq,
        inputs=tuple(series_inputs),
        assumptions=(
            f"Manual EVDS formula evaluated locally at {target} frequency.",
            "Source metadata resolved via evdspy.get_metadata; missing periods are never filled.",
        ),
        series=tuple(output_items) if len(output_items) > 1 else (),
    )
    indicator = Indicator(resolved_name, first_formula, primary_unit, resolved_desc, plan)
    target_root = output_root or (paths.data_dir() / "indicator_runs")

    try:
        validate_calculation(indicator)
    except ValueError:
        res = calc(formula, start=start, end=end, frequency=frequency, name=resolved_name)
        fallback_indicator = Indicator(resolved_name, first_formula, primary_unit, resolved_desc, None)
        return CalculationResult(
            indicator=fallback_indicator,
            raw=res.raw,
            aligned=res.aligned,
            values=res.values.rename("value"),
            warnings=res.warnings,
            retrieved_at=res.retrieved_at,
            directory=None,
            start=res.start,
            end=res.end,
            series=res.series if len(res.series) > 1 else None,
        )

    return calculate_indicator(indicator, start, end, output_root=target_root)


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
