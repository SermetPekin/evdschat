"""Human-readable standalone Python script and Jupyter notebook code generator.

Compiles a verified CalculationResult (inputs, unit scaling, alignment, and AST formulas)
into clean, idiomatic Python using `evdspy`, `pandas`, `python-dotenv`, and (when seasonal
adjustment is used) `demetrapy` — with no opaque JSON blobs and no hardcoded credentials.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import date

import pandas as pd

from evdschat.calculation import CalculationResult, FREQUENCIES, PERIODS, SERVER_AGGREGATED, source_unit
from evdschat.evds import SERVER_AGGREGATIONS, SERVER_FREQUENCIES
from evdschat.indicators import (
    Indicator,
    OutputSeries,
    formula_base_dates,
    formula_lookback,
    output_series,
    validate_formula,
)


def _var_name(code: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", code.lower()).strip("_") or "series"
    if base[0].isdigit():
        base = f"s_{base}"
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}_{n}", n + 1
    used.add(candidate)
    return candidate


def _format_scale(factor: float) -> str:
    if factor == 1.0:
        return ""
    if factor == int(factor):
        return f" * {int(factor):_}"
    return f" * {factor:g}"


def _format_number(value: int | float) -> str:
    if isinstance(value, int):
        return f"{value:_}" if abs(value) >= 10_000 else str(value)
    return repr(value)


def compile_formula(
    formula: str, var_map: dict[str, str], frequency: str | None,
) -> tuple[str, set[str]]:
    """Compile a validated indicator formula AST into readable Python/pandas code."""
    tree = validate_formula(formula, var_map)
    helpers: set[str] = set()
    period_freq = PERIODS.get(frequency or "", "M")
    start_alias = "MS" if frequency == "monthly" else "QS-JAN"

    _BIN_OPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}
    _PREC = {ast.Add: 1, ast.Sub: 1, ast.Mult: 2, ast.Div: 2}

    def emit(node: ast.AST, parent_prec: int = 0, is_right: bool = False) -> str:
        if isinstance(node, ast.Constant):
            return _format_number(node.value)
        if isinstance(node, ast.UnaryOp):
            op = "-" if isinstance(node.op, ast.USub) else "+"
            return f"{op}{emit(node.operand, 3)}"
        if isinstance(node, ast.BinOp):
            prec = _PREC[type(node.op)]
            left = emit(node.left, prec, False)
            right = emit(node.right, prec, True)
            text = f"{left} {_BIN_OPS[type(node.op)]} {right}"
            need_parens = prec < parent_prec or (
                is_right and prec == parent_prec and isinstance(node.op, (ast.Sub, ast.Div))
            )
            return f"({text})" if need_parens else text
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name, args = node.func.id, node.args
            if name == "series":
                return var_map[args[0].value]
            if name == "lag":
                helpers.add("lag")
                return f"cal_lag({emit(args[0])}, {args[1].value}, {period_freq!r})"
            if name == "pct_change":
                helpers.add("lag")
                helpers.add("pct_change")
                return f"cal_pct_change({emit(args[0])}, {args[1].value}, {period_freq!r})"
            if name in {"rolling_mean", "rolling_sum"}:
                helpers.add("rolling")
                how = name.removeprefix("rolling_")
                return f"cal_rolling({emit(args[0])}, {args[1].value}, {how!r}, {period_freq!r})"
            if name == "rebase":
                helpers.add("rebase")
                return f"cal_rebase({emit(args[0])}, {args[1].value!r}, {period_freq!r})"
            if name == "real":
                helpers.add("real")
                return f"cal_real({emit(args[0])}, {emit(args[1])}, {args[2].value!r}, {period_freq!r})"
            if name in {"sa", "trend"}:
                helpers.add("seasonal")
                component = "seasonally_adjusted" if name == "sa" else "trend"
                method = args[1].value if len(args) > 1 else "tramoseats"
                return f"seasonal_adjust({emit(args[0])}, freq={start_alias!r}, component={component!r}, method={method!r})"
        raise ValueError("Unsupported formula node for code generation.")

    return emit(tree.body), helpers


def _compute_fetch_start(indicator: Indicator, start: date, frequency: str) -> tuple[date, int]:
    plan = indicator.plan
    if plan is None:
        return start, 0
    codes = {s.code for s in plan.inputs}
    outputs = output_series(indicator)
    lookback = max(formula_lookback(item.formula, codes) for item in outputs)
    fetch_start = start
    if lookback and frequency in {"monthly", "quarterly", "annual"}:
        months = lookback * {"monthly": 1, "quarterly": 3, "annual": 12}[frequency]
        fetch_start = (pd.Timestamp(start) - pd.DateOffset(months=months)).date()
    for item in outputs:
        for base in formula_base_dates(item.formula, codes):
            if frequency in PERIODS:
                base_start = pd.Period(base, freq=PERIODS[frequency]).start_time.date()
                fetch_start = min(fetch_start, base_start)
    return fetch_start, lookback


def _top_level_seasonal_inner(formula: str, codes: set[str]) -> str | None:
    try:
        tree = validate_formula(formula, codes)
    except ValueError:
        return None
    if isinstance(tree.body, ast.Call) and isinstance(tree.body.func, ast.Name) and tree.body.func.id in {"sa", "trend"}:
        return ast.unparse(tree.body.args[0])
    return None


def _build_sections(result: CalculationResult) -> dict[str, str]:
    """Assemble readable imports, helpers, fetch block, calculation block, and summary."""
    indicator = result.indicator
    plan = indicator.plan
    if plan is None:
        raise ValueError("Code export requires a verified calculation plan.")

    outputs = output_series(indicator)
    frequency = FREQUENCIES[plan.inputs[0].frequency.strip().upper()] if plan.frequency == "native" else plan.frequency
    start = result.start or date(2010, 1, 1)
    end = result.end or date.today()
    fetch_start, lookback = _compute_fetch_start(indicator, start, frequency)

    used_vars: set[str] = {"df", "result", "series", "aligned", "start", "end"}
    var_map: dict[str, str] = {}
    for source in plan.inputs:
        var_map[source.code] = _var_name(source.code, used_vars)

    compiled_outputs: list[tuple[OutputSeries, str, str]] = []
    helpers: set[str] = set()
    for item in outputs:
        expr, used_helpers = compile_formula(item.formula, var_map, frequency)
        helpers.update(used_helpers)
        compiled_outputs.append((item, _var_name(item.label, used_vars), expr))

    # Optional raw unadjusted companion for single-series top-level sa()/trend()
    raw_companion_expr: str | None = None
    if len(outputs) == 1:
        inner = _top_level_seasonal_inner(outputs[0].formula, set(var_map))
        if inner is not None:
            raw_companion_expr, raw_helpers = compile_formula(inner, var_map, frequency)
            helpers.update(raw_helpers)

    needs_align = any(
        FREQUENCIES[s.frequency.strip().upper()] != frequency
        and FREQUENCIES[s.frequency.strip().upper()] not in SERVER_AGGREGATED
        for s in plan.inputs
    )
    needs_server_agg = any(
        FREQUENCIES[s.frequency.strip().upper()] in SERVER_AGGREGATED
        and FREQUENCIES[s.frequency.strip().upper()] != frequency
        and s.aggregation != "none"
        for s in plan.inputs
    )
    uses_demetrapy = "seasonal" in helpers

    # --- Imports block ---
    deps = "evdspy pandas python-dotenv" + (" demetrapy" if uses_demetrapy else "")
    import_lines = [
        "from datetime import date, datetime",
        "import re",
        "",
        "import pandas as pd",
        "from dotenv import load_dotenv",
        "",
        "# Load EVDS_API_KEY from .env if present (evdspy 2.4+ resolves it lazily per request).",
        "load_dotenv()",
        "from evdspy import get_series  # noqa: E402",
    ]
    if uses_demetrapy:
        import_lines.append("from demetrapy import TramoSeatsConfig, X13Config, adjust_dataframe  # noqa: E402")

    # --- Helper functions block (only what this indicator needs) ---
    helper_blocks: list[str] = [
        '''def parse_evds_period(value) -> pd.Timestamp:
    """Parse EVDS Tarih strings (YYYY-MM, YYYY-Q1, DD-MM-YYYY, YYYY) to period-start timestamps."""
    if isinstance(value, (date, datetime, pd.Timestamp)):
        return pd.Timestamp(value)
    text = str(value).strip()
    quarter = re.fullmatch(r"(\\d{4})-Q([1-4])", text)
    if quarter:
        return pd.Timestamp(int(quarter[1]), 3 * (int(quarter[2]) - 1) + 1, 1)
    for fmt in ("%Y-%m", "%d-%m-%Y", "%Y-%m-%d", "%Y"):
        try:
            return pd.Timestamp(datetime.strptime(text, fmt))
        except ValueError:
            continue
    raise ValueError(f"Unrecognized EVDS period: {value!r}")''',
        '''def fetch_evds(
    code: str,
    start: date,
    end: date,
    *,
    frequency: str | None = None,
    aggregation: str | None = None,
) -> pd.Series:
    """Download one EVDS series via evdspy (auto-paginated with normalized period-start dates)."""
    server = (
        {"frequency": frequency, "aggregation": aggregation, "align_start_date": True}
        if frequency and aggregation
        else {}
    )
    frame = get_series(
        index=(code,),
        start_date=start.strftime("%d-%m-%Y"),
        end_date=end.strftime("%d-%m-%Y"),
        cache=False,
        formulas="level",
        paginate=True,
        parse_dates=True,
        **server,
    )
    if "Tarih" not in frame.columns and "index" in frame.columns:
        frame = frame.rename(columns={"index": "Tarih"})
    periods = pd.DatetimeIndex(frame["Tarih"].map(parse_evds_period), name="period")
    values = pd.to_numeric(frame[code].replace(r"^\\s*$", float("nan"), regex=True), errors="coerce")
    return pd.Series(values.to_numpy(dtype=float), index=periods, name=code).sort_index()''',
    ]

    if needs_align:
        helper_blocks.append(
            '''def align_to_target(series: pd.Series, native_freq: str, target_freq: str, how: str) -> pd.Series:
    """Downsample to complete calendar target periods only (missing constituents stay NaN)."""
    parents = series.index.to_period(target_freq)
    grouped = series.groupby(parents)
    agg = grouped.last() if how == "last" else grouped.agg(how)
    for period, group in grouped:
        children = group.index.to_period(native_freq)
        expected = pd.period_range(period.start_time, period.end_time, freq=native_freq)
        complete = (
            children[-1] == expected[-1] and pd.notna(group.iloc[-1])
            if how == "last"
            else set(children) == set(expected) and group.notna().all()
        )
        if not complete:
            agg.loc[period] = float("nan")
    agg.index = agg.index.to_timestamp()
    agg.index.name = "period"
    return agg'''
        )

    if needs_server_agg:
        helper_blocks.append(
            '''def to_calendar_period(series: pd.Series, target_freq: str) -> pd.Series:
    """Normalize EVDS server-aggregated dates to period-start timestamps."""
    periods = series.index.to_period(target_freq)
    out = pd.Series(series.to_numpy(dtype=float), index=periods.to_timestamp(), name=series.name)
    out.index.name = "period"
    return out[~out.index.duplicated(keep="last")].sort_index()'''
        )

    if "lag" in helpers:
        helper_blocks.append(
            '''def cal_lag(series: pd.Series, n: int, freq: str) -> pd.Series:
    """Calendar-period lag (missing periods stay NaN)."""
    periods = series.index.to_period(freq)
    indexed = pd.Series(series.to_numpy(dtype=float), index=periods)
    return pd.Series(indexed.reindex(periods - n).to_numpy(), index=series.index)'''
        )

    if "pct_change" in helpers:
        helper_blocks.append(
            '''def cal_pct_change(series: pd.Series, n: int, freq: str) -> pd.Series:
    """Calendar-period percentage change: 100 * (x / lag(x, n) - 1)."""
    prev = cal_lag(series, n, freq)
    return 100.0 * (series / prev.mask(prev.eq(0)) - 1.0)'''
        )

    if "rolling" in helpers:
        helper_blocks.append(
            '''def cal_rolling(series: pd.Series, n: int, how: str, freq: str) -> pd.Series:
    """Complete-window calendar rolling sum or mean (partial windows stay NaN)."""
    periods = series.index.to_period(freq)
    full = pd.period_range(periods.min(), periods.max(), freq=freq)
    window = pd.Series(series.to_numpy(dtype=float), index=periods).reindex(full).rolling(n, min_periods=n)
    rolled = window.sum() if how == "sum" else window.mean()
    return pd.Series(rolled.reindex(periods).to_numpy(), index=series.index)'''
        )

    if "rebase" in helpers:
        helper_blocks.append(
            '''def cal_rebase(series: pd.Series, base_date: str, freq: str) -> pd.Series:
    """Rebase series so base_date's calendar period equals 100."""
    periods = series.index.to_period(freq)
    target = pd.Period(date.fromisoformat(base_date), freq=freq)
    base_val = float(series[periods == target].iloc[0])
    return 100.0 * series / base_val'''
        )

    if "real" in helpers:
        helper_blocks.append(
            '''def cal_real(series: pd.Series, price_index: pd.Series, base_date: str, freq: str) -> pd.Series:
    """Deflate nominal series to base_date prices using a price index."""
    periods = price_index.index.to_period(freq)
    target = pd.Period(date.fromisoformat(base_date), freq=freq)
    base_price = float(price_index[periods == target].iloc[0])
    return series * (base_price / price_index.mask(price_index.eq(0)))'''
        )

    if uses_demetrapy:
        helper_blocks.append(
            '''def seasonal_adjust(
    series: pd.Series,
    *,
    freq: str = "MS",
    component: str = "seasonally_adjusted",
    method: str = "tramoseats",
) -> pd.Series:
    """Run JDemetra+ TRAMO/SEATS or X13 locally via demetrapy on the latest gap-free span."""
    period_code = "M" if freq == "MS" else "Q-DEC"
    observed = series.dropna()
    periods = observed.index.to_period(period_code)
    full = pd.period_range(periods.min(), periods.max(), freq=period_code)
    contiguous = pd.Series(observed.to_numpy(dtype=float), index=periods).reindex(full)
    if contiguous.isna().any():
        last_gap = int(contiguous.isna().to_numpy().nonzero()[0].max())
        contiguous = contiguous.iloc[last_gap + 1:]
    span_index = pd.DatetimeIndex(contiguous.index.start_time, freq=freq, name="period")
    frame = pd.DataFrame({"value": contiguous.to_numpy(dtype=float)}, index=span_index)
    config = TramoSeatsConfig(spec="RSAfull") if method == "tramoseats" else X13Config(spec="RSA5")
    kwargs: dict = {"config": config, "detailed": True}
    # Use Turkish working-day & Ramazan/Kurban Bayramı regressors if evdschat is installed.
    try:
        from evdschat.turkish_calendar import REGRESSOR_COLUMNS, turkish_calendar_pool
        kwargs["calendar_pool"] = turkish_calendar_pool(span_index[0], span_index[-1], "monthly" if freq == "MS" else "quarterly")
        kwargs["user_defined_calendars"] = {"value": REGRESSOR_COLUMNS}
    except ImportError:
        pass
    adjusted = adjust_dataframe(frame, **kwargs).components["value"][component]
    adjusted.index = span_index
    return adjusted.reindex(series.index)'''
        )

    # --- Fetch & align block ---
    fetch_lines = [
        f"# 1. Fetch EVDS source series via evdspy (fetch starts {fetch_start} to cover lookback)"
        if fetch_start < start
        else "# 1. Fetch EVDS source series via evdspy",
    ]
    for source in plan.inputs:
        vname = var_map[source.code]
        native = FREQUENCIES[source.frequency.strip().upper()]
        factor, _, canonical = source_unit(source)
        scale_str = _format_scale(factor)
        scale_note = f" -> {canonical} (x{int(factor):,})" if factor != 1.0 else f" ({canonical})"
        fetch_lines.append(f"# {source.code}: {source.name} [{source.frequency}, {source.unit}{scale_note}]")
        if native in SERVER_AGGREGATED and native != frequency and source.aggregation != "none":
            srv_freq = SERVER_FREQUENCIES[frequency]
            srv_agg = SERVER_AGGREGATIONS[source.aggregation]
            fetch_lines.append(
                f"{vname} = to_calendar_period(\n"
                f"    fetch_evds({source.code!r}, FETCH_START, END_DATE, frequency={srv_freq!r}, aggregation={srv_agg!r}){scale_str},\n"
                f"    {PERIODS[frequency]!r},\n"
                f")"
            )
        elif native != frequency and source.aggregation != "none":
            fetch_lines.append(
                f"{vname} = align_to_target(\n"
                f"    fetch_evds({source.code!r}, FETCH_START, END_DATE){scale_str},\n"
                f"    native_freq={PERIODS[native]!r}, target_freq={PERIODS[frequency]!r}, how={source.aggregation!r},\n"
                f")"
            )
        else:
            if frequency in PERIODS:
                fetch_lines.append(
                    f"{vname} = fetch_evds({source.code!r}, FETCH_START, END_DATE){scale_str}"
                )
            else:
                fetch_lines.append(
                    f"{vname} = fetch_evds({source.code!r}, FETCH_START, END_DATE){scale_str}"
                )
        fetch_lines.append("")

    # Align all fetched series onto a shared chronological DatetimeIndex before formula arithmetic
    fetch_lines.append("# Align all inputs on one sorted period index (no interpolation or forward-fill)")
    align_dict = ", ".join(f"{s.code!r}: {var_map[s.code]}" for s in plan.inputs)
    fetch_lines.append(f"aligned = pd.concat({{{align_dict}}}, axis=1, sort=True).sort_index()")
    fetch_lines.append('aligned.index.name = "period"')
    for source in plan.inputs:
        fetch_lines.append(f"{var_map[source.code]} = aligned[{source.code!r}]")

    # --- Calculation block ---
    calc_lines = ["# 2. Calculate indicator locally"]
    if len(compiled_outputs) == 1:
        item, vname, expr = compiled_outputs[0]
        calc_lines.append(f"# Formula ({item.unit}): {item.formula}")
        calc_lines.append(f"{vname} = {expr}")
        if raw_companion_expr is not None:
            calc_lines.append(f"unadjusted_raw = {raw_companion_expr}")
            calc_lines.append(
                f"df = pd.DataFrame({{{item.label!r}: {vname}, 'Unadjusted (raw)': unadjusted_raw}})"
                ".loc[DISPLAY_START:pd.Timestamp(END_DATE)].reset_index()"
            )
        else:
            calc_lines.append(
                f"df = {vname}.rename({item.label!r}).loc[DISPLAY_START:pd.Timestamp(END_DATE)].reset_index()"
            )
    else:
        for item, vname, expr in compiled_outputs:
            calc_lines.append(f"# {item.label} ({item.unit}): {item.formula}")
            calc_lines.append(f"{vname} = {expr}")
        cols_dict = ", ".join(f"{item.label!r}: {vname}" for item, vname, _ in compiled_outputs)
        calc_lines.append(
            f"df = pd.DataFrame({{{cols_dict}}}).loc[DISPLAY_START:pd.Timestamp(END_DATE)].reset_index()"
        )

    return {
        "deps": deps,
        "imports": "\n".join(import_lines),
        "helpers": "\n\n\n".join(helper_blocks),
        "dates": (
            f"FETCH_START = date.fromisoformat({fetch_start.isoformat()!r})"
            + (f"  # includes {lookback}-period lookback" if lookback else "")
            + f"\nDISPLAY_START = pd.Timestamp({start.isoformat()!r})"
            + f"\nEND_DATE = date.fromisoformat({end.isoformat()!r})  # change to date.today() for latest data"
        ),
        "fetch": "\n".join(fetch_lines),
        "calc": "\n".join(calc_lines),
        "start_iso": start.isoformat(),
        "fetch_start_iso": fetch_start.isoformat(),
        "end_iso": end.isoformat(),
        "lookback": str(lookback),
        "frequency": frequency,
        "uses_demetrapy": "1" if uses_demetrapy else "",
    }


def generate_python_script(result: CalculationResult) -> str:
    """Generate a clean, human-readable standalone Python script using evdspy, pandas, and demetrapy."""
    sec = _build_sections(result)
    indicator = result.indicator
    doc_title = indicator.name.replace('"""', "'''")
    assumptions_doc = ""
    if indicator.plan and indicator.plan.assumptions:
        assumptions_doc = "\nAssumptions:\n" + "\n".join(f"- {a}" for a in indicator.plan.assumptions) + "\n"

    lookback_months = int(sec["lookback"]) * {"monthly": 1, "quarterly": 3, "annual": 12}.get(sec["frequency"], 0)
    fetch_start_expr = (
        f"(pd.Timestamp(args.start) - pd.DateOffset(months={lookback_months})).date()"
        if lookback_months
        else "args.start"
    )
    return f'''#!/usr/bin/env python3
"""{doc_title}

{indicator.description}
{assumptions_doc}
Generated by EVDSChat — standalone, human-readable refresh script.
Dependencies: pip install {sec["deps"]}
Requires EVDS_API_KEY in your environment or local .env file.
"""

import argparse
from pathlib import Path
{sec["imports"]}


{sec["helpers"]}


def run(fetch_start: date, display_start: date, end_date: date) -> pd.DataFrame:
    FETCH_START = fetch_start
    DISPLAY_START = pd.Timestamp(display_start)
    END_DATE = end_date

{_indent(sec["fetch"], 4)}

{_indent(sec["calc"], 4)}
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description={indicator.name!r})
    parser.add_argument("--start", type=date.fromisoformat, default=date.fromisoformat({sec["start_iso"]!r}), help="YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, default=date.fromisoformat({sec["end_iso"]!r}), help="YYYY-MM-DD")
    parser.add_argument("--csv", type=Path, default=None, help="Optional CSV output path")
    args = parser.parse_args()

    fetch_start = min(date.fromisoformat({sec["fetch_start_iso"]!r}), {fetch_start_expr})
    df = run(fetch_start, args.start, args.end)
    print({indicator.name!r}, f"({{args.start}} to {{args.end}})\\n")
    print(df.tail(12).to_string(index=False))

    if args.csv is not None:
        df.to_csv(args.csv, index=False, date_format="%Y-%m-%d", encoding="utf-8-sig")
        print(f"\\nSaved CSV to {{args.csv.resolve()}}")


if __name__ == "__main__":
    main()
'''


def _indent(text: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(f"{prefix}{line}" if line else "" for line in text.splitlines())


def _nb_cell(cell_type: str, source: str) -> dict:
    cell: dict = {"cell_type": cell_type, "metadata": {}, "source": source.splitlines(keepends=True)}
    if cell_type == "code":
        cell["execution_count"] = None
        cell["outputs"] = []
    return cell


def generate_notebook(result: CalculationResult, intro_markdown: str) -> str:
    """Generate a clean, human-readable Jupyter Notebook (.ipynb, nbformat 4.5) using evdspy & demetrapy."""
    sec = _build_sections(result)
    indicator = result.indicator
    setup_cell = f"{sec['imports']}\n\n{sec['dates']}\n"
    helpers_cell = f"{sec['helpers']}\n"
    fetch_and_calc_cell = f"{sec['fetch']}\n\n{sec['calc']}\ndf.tail(12)\n"
    unit_label = ", ".join(dict.fromkeys(result.output_units().values()))
    plot_cell = (
        f"ax = df.set_index('period').plot(figsize=(10, 4.5), grid=True, title={indicator.name!r})\n"
        f"ax.set_xlabel('Period')\n"
        f"ax.set_ylabel({unit_label!r})\n"
        f"ax\n"
    )
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"},
        },
        "cells": [
            _nb_cell("markdown", intro_markdown),
            _nb_cell("code", setup_cell),
            _nb_cell("code", helpers_cell),
            _nb_cell("code", fetch_and_calc_cell),
            _nb_cell("code", plot_cell),
        ],
    }
    return json.dumps(nb, ensure_ascii=False, indent=2)
