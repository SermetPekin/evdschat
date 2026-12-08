"""Jupyter-style sequential research notebook engine, cell chaining, persistence, and export."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from evdschat import dsl, paths

if TYPE_CHECKING:
    import pandas as pd
    from evdschat.calculation import CalculationResult
    from evdschat.discovery import DiscoveryResult
    from evdschat.indicators import Indicator
    from evdschat.workflow import Conversation

CELL_KINDS = ("question", "formula", "markdown", "saved")
NOTEBOOK_SUFFIX = ".evdsnb.json"
MAX_CELLS = 50


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_cell_id() -> str:
    return uuid4().hex[:8]


def safe_var_name(label: str, fallback: str = "cell_out") -> str:
    """Turn a cell title or series label into a safe Python identifier for downstream chaining."""
    trans = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", label.translate(trans).strip()).strip("_").lower()
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit() or cleaned == "period" or not cleaned.isidentifier():
        cleaned = f"v_{cleaned}"
    return cleaned


@dataclass
class NotebookCell:
    """One sequential cell in an EVDSChat research notebook."""

    id: str
    kind: str
    title: str = ""
    content: str = ""
    frequency: str | None = None
    scale_units: bool = True
    unit_overrides: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in CELL_KINDS:
            raise ValueError(f"Unsupported cell kind: {self.kind!r}. Use one of {', '.join(CELL_KINDS)}.")
        if self.frequency is not None and self.frequency not in {"monthly", "quarterly", "annual", "native"}:
            raise ValueError(f"Unsupported cell frequency: {self.frequency!r}.")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "content": self.content,
        }
        if self.kind == "formula":
            payload["frequency"] = self.frequency
            payload["scale_units"] = self.scale_units
            if self.unit_overrides:
                payload["unit_overrides"] = dict(self.unit_overrides)
        return payload

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> NotebookCell:
        kind = str(raw.get("kind", "formula"))
        if kind not in CELL_KINDS:
            raise ValueError(f"Unsupported cell kind in notebook file: {kind!r}.")
        freq = raw.get("frequency")
        if freq in {"", "Auto (finest common)"}:
            freq = None
        overrides = raw.get("unit_overrides")
        clean_overrides = (
            {str(k): str(v) for k, v in overrides.items() if k and v}
            if isinstance(overrides, Mapping)
            else {}
        )
        return cls(
            id=str(raw.get("id") or new_cell_id()),
            kind=kind,
            title=str(raw.get("title", "")),
            content=str(raw.get("content", "")),
            frequency=str(freq) if freq is not None else None,
            scale_units=bool(raw.get("scale_units", True)),
            unit_overrides=clean_overrides,
        )


@dataclass
class CellOutput:
    """Runtime execution output for a single notebook cell (kept in session state)."""

    kind: str
    status: str  # "ok" | "needs_data" | "error"
    message: str = ""
    calculation: CalculationResult | None = None
    calc_result: dsl.CalcResult | None = None
    discovery: DiscoveryResult | None = None
    conversation: Conversation | None = None
    exported_vars: dict[str, pd.Series] = field(default_factory=dict)
    exported_units: dict[str, str] = field(default_factory=dict)
    exported_frequency: str | None = None
    ran_at: str = ""
    execution_count: int = 0


@dataclass
class Notebook:
    """An ordered collection of Question, Formula, Markdown, and Saved-indicator cells."""

    name: str
    cells: list[NotebookCell] = field(default_factory=list)
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": "evdschat-notebook/1",
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "cells": [cell.to_dict() for cell in self.cells],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Notebook:
        if not isinstance(raw, Mapping):
            raise ValueError("Notebook JSON must be an object.")
        name = str(raw.get("name", "")).strip() or "Untitled notebook"
        raw_cells = raw.get("cells")
        if not isinstance(raw_cells, list):
            raise ValueError("Notebook JSON must contain a 'cells' list.")
        if len(raw_cells) > MAX_CELLS:
            raise ValueError(f"Notebook supports at most {MAX_CELLS} cells.")
        cells = [NotebookCell.from_dict(item) for item in raw_cells if isinstance(item, Mapping)]
        return cls(
            name=name,
            cells=cells,
            created_at=str(raw.get("created_at") or _now_iso()),
            updated_at=str(raw.get("updated_at") or _now_iso()),
        )


def new_cell(
    kind: str,
    *,
    title: str = "",
    content: str = "",
    frequency: str | None = None,
    scale_units: bool = True,
    unit_overrides: Mapping[str, str] | None = None,
) -> NotebookCell:
    return NotebookCell(
        id=new_cell_id(),
        kind=kind,
        title=title,
        content=content,
        frequency=frequency,
        scale_units=scale_units,
        unit_overrides=dict(unit_overrides or {}),
    )


def default_notebook() -> Notebook:
    """Clean initial notebook with a brief note, an AI question cell, and a chained Formula cell."""
    return Notebook(
        name="Macro Research Notebook",
        cells=[
            new_cell(
                "markdown",
                title="Overview",
                content=(
                    "### Turkish Macro Research Brief\n"
                    "Combine **AI Question** cells, zero-AI **Formula** cells, **Saved indicators**, "
                    "and **Notes** in sequence. Later Formula cells can reuse named outputs from earlier cells."
                ),
            ),
            new_cell(
                "question",
                title="cpi_yoy",
                content="Annual consumer price inflation",
            ),
            new_cell(
                "formula",
                title="kko_analysis",
                content=(
                    "# Capacity utilization (raw vs seasonally adjusted) — zero AI\n"
                    'kko_raw = series("TP.KKO2.IS.TOP")\n'
                    "kko_sa  = sa(kko_raw)"
                ),
            ),
        ],
    )


def starter_template(template_name: str) -> Notebook:
    """Create a fresh notebook from a named starter template."""
    if template_name == "Blank":
        return Notebook(name="Untitled notebook", cells=[new_cell("formula", title="cell_1", content="")])
    if template_name == "Zero-AI Macro Brief (Chained)":
        return Notebook(
            name="Zero-AI Macro Brief",
            cells=[
                new_cell(
                    "markdown",
                    title="Intro",
                    content=(
                        "### Zero-AI EVDS Macro Brief\n"
                        "Runs directly against EVDS with `EVDS_API_KEY` only (no AI or TCMB MCP required). "
                        "Cell 2 chains directly off Cell 1's variables."
                    ),
                ),
                new_cell(
                    "formula",
                    title="kko_sectors",
                    content=(
                        "# Monthly manufacturing capacity utilization: investment vs consumer goods\n"
                        'kko_inv  = series("TP.KKO2.IS.INVE")\n'
                        'kko_cons = series("TP.KKO2.IS.CONS")'
                    ),
                ),
                new_cell(
                    "formula",
                    title="kko_spread",
                    content=(
                        "# Chained from Cell 2 above — no extra EVDS download needed!\n"
                        "spread      = kko_inv - kko_cons\n"
                        "spread_3m   = rolling_mean(spread, 3)"
                    ),
                ),
                new_cell(
                    "formula",
                    title="tourism_yoy",
                    content=(
                        "# Quarterly tourist arrivals YoY % (4 quarters)\n"
                        'germany_yoy = pct_change(series("TP.TURIZMYZSY.GK378331476"), 4)\n'
                        'france_yoy  = pct_change(series("TP.TURIZMYZSY.GK378331474"), 4)'
                    ),
                ),
            ],
        )
    return default_notebook()


STARTER_TEMPLATES = ("Macro Research (AI + Formula)", "Zero-AI Macro Brief (Chained)", "Blank")


# ---------------------------------------------------------------------------
# Cell chaining & execution
# ---------------------------------------------------------------------------


def extract_exports(
    cell: NotebookCell,
    index: int,
    *,
    calculation: CalculationResult | None = None,
    calc_result: dsl.CalcResult | None = None,
) -> tuple[dict[str, pd.Series], dict[str, str], str | None]:
    """Extract named output series, canonical units, and frequency from an executed cell."""
    fallback = f"cell_{index + 1}"
    vars_map: dict[str, pd.Series] = {}
    units_map: dict[str, str] = {}

    if calc_result is not None:
        freq = calc_result.frequency
        cols = list(calc_result.series.items())
        for label, values in cols:
            if len(cols) == 1 and label == "value":
                var = safe_var_name(cell.title, fallback)
            else:
                var = safe_var_name(label, fallback)
            vars_map[var] = values.rename(var)
            expr = calc_result.formulas.get(label, "")
            units_map[var] = dsl._infer_output_unit(expr, calc_result.units) if expr else "source units"
        return vars_map, units_map, freq

    if calculation is not None:
        plan = calculation.indicator.plan
        freq = plan.frequency if plan is not None else None
        if calculation.is_multi_series:
            series_map = calculation.output_series_map()
            out_units = calculation.output_units()
            for label, values in series_map.items():
                var = safe_var_name(label, fallback)
                vars_map[var] = values.rename(var)
                units_map[var] = out_units.get(label, calculation.indicator.unit)
        else:
            var = safe_var_name(cell.title or calculation.indicator.name, fallback)
            vars_map[var] = calculation.values.rename(var)
            units_map[var] = calculation.indicator.unit
        return vars_map, units_map, freq

    return {}, {}, None


def upstream_context(
    cells: Sequence[NotebookCell],
    outputs: Mapping[str, CellOutput],
    up_to_index: int,
) -> tuple[dict[str, pd.Series], dict[str, str], dict[str, str]]:
    """Collect exported variables from all successfully executed cells strictly before `up_to_index`."""
    series_map: dict[str, pd.Series] = {}
    units_map: dict[str, str] = {}
    freqs_map: dict[str, str] = {}
    for cell in cells[:up_to_index]:
        out = outputs.get(cell.id)
        if out is None or out.status != "ok":
            continue
        for var, values in out.exported_vars.items():
            series_map[var] = values
            units_map[var] = out.exported_units.get(var, "source units")
            if out.exported_frequency:
                freqs_map[var] = out.exported_frequency
    return series_map, units_map, freqs_map


def formula_from_calculation(indicator: Indicator) -> tuple[str, str | None, dict[str, str]]:
    """Convert an AI-planned Indicator into a Formula cell's `(code, frequency, unit_overrides)`."""
    from evdschat.indicators import output_series

    plan = indicator.plan
    aggs = {item.code: item.aggregation for item in plan.inputs} if plan is not None else {}

    def inject(formula: str) -> str:
        updated = formula
        for code, agg in aggs.items():
            if agg and agg != "none":
                updated = updated.replace(f'series("{code}")', f'series("{code}", agg="{agg}")')
                updated = updated.replace(f"series('{code}')", f'series("{code}", agg="{agg}")')
        return updated

    outputs = output_series(indicator)
    if len(outputs) > 1:
        used: set[str] = set()
        lines = [f"# {indicator.name}"]
        for item in outputs:
            base = safe_var_name(item.label, "series_out")
            ident, n = base, 2
            while ident in used:
                ident, n = f"{base}_{n}", n + 1
            used.add(ident)
            lines.append(f"{ident} = {inject(item.formula)}")
        code = "\n".join(lines)
    else:
        code = f"# {indicator.name}\n{inject(indicator.formula)}"

    freq = plan.frequency if plan is not None and plan.frequency in {"monthly", "quarterly", "annual", "native"} else None
    overrides = {item.code: item.unit for item in plan.inputs if item.unit} if plan is not None else {}
    return code, freq, overrides


def run_cell(
    cell: NotebookCell,
    index: int,
    cells: Sequence[NotebookCell],
    outputs: Mapping[str, CellOutput],
    *,
    start: date,
    end: date,
    execution_count: int,
    progress: Callable[[str], None] | None = None,
    saved_indicators: Mapping[str, Indicator] | None = None,
    runs_root: Path | None = None,
) -> CellOutput:
    """Execute one notebook cell (question, formula, markdown, or saved indicator) and return its CellOutput."""
    ran_at = _now_iso()

    if cell.kind == "markdown":
        return CellOutput(kind="markdown", status="ok", ran_at=ran_at, execution_count=execution_count)

    if cell.kind == "formula":
        if not cell.content.strip():
            return CellOutput(
                kind="formula", status="error", message="Enter a formula using series(\"CODE\") or an earlier cell variable.",
                ran_at=ran_at, execution_count=execution_count,
            )
        ext_series, ext_units, ext_freqs = upstream_context(cells, outputs, index)
        try:
            calc_res = dsl.calc(
                cell.content,
                start=start,
                end=end,
                frequency=cell.frequency,
                scale_units=cell.scale_units,
                unit_overrides=cell.unit_overrides or None,
                external_series=ext_series or None,
                external_units=ext_units or None,
                external_frequencies=ext_freqs or None,
                name=safe_var_name(cell.title, f"cell_{index + 1}") if cell.title.strip() else None,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            return CellOutput(
                kind="formula", status="error", message=str(exc), ran_at=ran_at, execution_count=execution_count,
            )
        exported_vars, exported_units, exported_freq = extract_exports(cell, index, calc_result=calc_res)
        return CellOutput(
            kind="formula",
            status="ok",
            calc_result=calc_res,
            exported_vars=exported_vars,
            exported_units=exported_units,
            exported_frequency=exported_freq,
            ran_at=ran_at,
            execution_count=execution_count,
        )

    if cell.kind == "saved":
        from evdschat.calculation import calculate_indicator

        indicator_name = cell.content.strip()
        indicator = (saved_indicators or {}).get(indicator_name)
        if indicator is None:
            return CellOutput(
                kind="saved", status="error",
                message=f"Saved indicator {indicator_name!r} was not found. Select a saved indicator.",
                ran_at=ran_at, execution_count=execution_count,
            )
        if indicator.plan is None:
            return CellOutput(
                kind="saved", status="error",
                message=f"Saved indicator {indicator.name!r} has no verified calculation plan.",
                ran_at=ran_at, execution_count=execution_count,
            )
        try:
            kwargs: dict[str, Any] = {}
            if runs_root is not None:
                kwargs["output_root"] = runs_root
            calc_result = calculate_indicator(indicator, start, end, **kwargs)
        except (ValueError, RuntimeError, OSError) as exc:
            return CellOutput(
                kind="saved", status="error", message=str(exc), ran_at=ran_at, execution_count=execution_count,
            )
        exported_vars, exported_units, exported_freq = extract_exports(cell, index, calculation=calc_result)
        return CellOutput(
            kind="saved",
            status="ok",
            calculation=calc_result,
            exported_vars=exported_vars,
            exported_units=exported_units,
            exported_frequency=exported_freq,
            ran_at=ran_at,
            execution_count=execution_count,
        )

    # cell.kind == "question"
    from evdschat import ai
    from evdschat.indicators import Indicator
    from evdschat.workflow import Conversation, run_indicator_request

    prompt = cell.content.strip()
    if not prompt:
        return CellOutput(
            kind="question", status="error", message="Enter a question about the Turkish economy.",
            ran_at=ran_at, execution_count=execution_count,
        )
    try:
        kwargs = {"consent": True, "progress": progress}
        if runs_root is not None:
            kwargs["output_root"] = runs_root
        outcome = run_indicator_request(prompt, start, end, **kwargs)
    except (ValueError, RuntimeError, OSError) as exc:
        return CellOutput(
            kind="question", status="error", message=str(exc), ran_at=ran_at, execution_count=execution_count,
        )
    if isinstance(outcome.proposal, ai.IndicatorNeedsData):
        return CellOutput(
            kind="question",
            status="needs_data",
            message=outcome.proposal.message,
            discovery=outcome.discovery,
            ran_at=ran_at,
            execution_count=execution_count,
        )
    if isinstance(outcome.proposal, Indicator) and outcome.calculation is not None:
        conv = Conversation((prompt,), outcome.proposal, outcome.discovery)
        exported_vars, exported_units, exported_freq = extract_exports(cell, index, calculation=outcome.calculation)
        return CellOutput(
            kind="question",
            status="ok",
            calculation=outcome.calculation,
            discovery=outcome.discovery,
            conversation=conv,
            exported_vars=exported_vars,
            exported_units=exported_units,
            exported_frequency=exported_freq,
            ran_at=ran_at,
            execution_count=execution_count,
        )
    return CellOutput(
        kind="question",
        status="error",
        message="Indicator research completed without a calculation result.",
        discovery=outcome.discovery,
        ran_at=ran_at,
        execution_count=execution_count,
    )


# ---------------------------------------------------------------------------
# Local JSON persistence (owner-safe filenames under <home>/data/notebooks)
# ---------------------------------------------------------------------------


def notebooks_dir(root: Path | None = None) -> Path:
    return root if root is not None else (paths.data_dir() / "notebooks")


_WINDOWS_RESERVED_STEMS = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _slug_filename(name: str) -> str:
    slug = safe_var_name(name, "notebook")[:80]
    if slug.lower() in _WINDOWS_RESERVED_STEMS:
        slug = f"nb_{slug}"
    return f"{slug}{NOTEBOOK_SUFFIX}"


def _resolve_notebook_path(name: str, root: Path) -> Path:
    filename = _slug_filename(name)
    path = (root / filename).resolve()
    root_resolved = root.resolve()
    if root_resolved not in path.parents:
        raise ValueError("Invalid notebook name.")
    return path


def serialize_notebook(nb: Notebook) -> str:
    nb.updated_at = _now_iso()
    return json.dumps(nb.to_dict(), ensure_ascii=False, indent=2)


def deserialize_notebook(text: str) -> Notebook:
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Invalid notebook JSON: {exc}") from None
    return Notebook.from_dict(raw)


def save_notebook(nb: Notebook, root: Path | None = None) -> Path:
    directory = notebooks_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    path = _resolve_notebook_path(nb.name, directory)
    path.write_text(serialize_notebook(nb), encoding="utf-8")
    return path


def list_notebooks(root: Path | None = None) -> list[tuple[str, Path]]:
    directory = notebooks_dir(root)
    if not directory.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for path in sorted(directory.glob(f"*{NOTEBOOK_SUFFIX}")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            name = str(raw.get("name", "")).strip() or path.name.removesuffix(NOTEBOOK_SUFFIX)
        except (OSError, ValueError):
            continue
        found.append((name, path))
    return found


def load_notebook(path: Path) -> Notebook:
    return deserialize_notebook(path.read_text(encoding="utf-8"))


def delete_notebook(path: Path, root: Path | None = None) -> None:
    directory = notebooks_dir(root).resolve()
    resolved = path.resolve()
    if directory not in resolved.parents or not resolved.name.endswith(NOTEBOOK_SUFFIX):
        raise ValueError("Refusing to delete a path outside the notebooks directory.")
    if resolved.exists():
        resolved.unlink()


# ---------------------------------------------------------------------------
# Export to Jupyter (.ipynb) and Markdown (.md)
# ---------------------------------------------------------------------------


def _source_lines(text: str) -> list[str]:
    if not text:
        return []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.splitlines(keepends=True)


_DSL_IMPORT_ORDER = (
    "ask",
    "calc",
    "series",
    "lag",
    "pct_change",
    "rolling_mean",
    "rolling_sum",
    "rebase",
    "real",
    "sa",
    "trend",
)


def _referenced_names(code: str) -> set[str]:
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError:
        return set()
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}


def _result_var_name(preferred: str, reserved: set[str]) -> str:
    candidate = preferred
    if candidate in reserved:
        candidate = f"{preferred}_res"
    n = 2
    while candidate in reserved:
        candidate = f"{preferred}_res_{n}"
        n += 1
    return candidate


def _format_calc_call(
    target_expr: str,
    *,
    result_var: str,
    title: str,
    name_arg: str | None = None,
    frequency: str | None = None,
    scale_units: bool = True,
    unit_overrides: Mapping[str, str] | None = None,
    external_var_names: Sequence[str] = (),
) -> str:
    args = [target_expr]
    if name_arg:
        args.append(f"name={name_arg!r}")
    args.append("start=START")
    args.append("end=END")
    if frequency:
        args.append(f"frequency={frequency!r}")
    if not scale_units:
        args.append("scale_units=False")
    if unit_overrides:
        args.append(f"unit_overrides={dict(unit_overrides)!r}")
    if external_var_names:
        mapping = ", ".join(f"{var!r}: {var}" for var in external_var_names)
        args.append(f"external_series={{{mapping}}}")

    single_line = f"{result_var} = calc({', '.join(args)})"
    if len(single_line) <= 88 and "\n" not in single_line:
        call_block = single_line
    else:
        indented = ",\n    ".join(args)
        call_block = f"{result_var} = calc(\n    {indented},\n)"
    return (
        f"{call_block}\n"
        f"{result_var}.frame.plot(title={title!r})\n"
        f"{result_var}.frame.tail()"
    )


def _compile_dsl_block_to_python(
    body_text: str,
    *,
    cell_var: str,
    display_title: str,
    frequency: str | None = None,
    scale_units: bool = True,
    unit_overrides: Mapping[str, str] | None = None,
    series_vars: set[str] | None = None,
) -> tuple[str, list[str]]:
    """Compile a Formula / verified indicator block into idiomatic Python using evdschat DSL."""
    import textwrap

    cleaned = textwrap.dedent(body_text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not cleaned:
        return f"# Empty formula cell ({cell_var})", []

    try:
        module = ast.parse(cleaned, mode="exec")
    except SyntaxError:
        res_var = f"{cell_var}_res"
        code = _format_calc_call(
            f'"""\n{cleaned}\n"""',
            result_var=res_var,
            title=display_title,
            name_arg=cell_var,
            frequency=frequency,
            scale_units=scale_units,
            unit_overrides=unit_overrides,
        )
        return code, [cell_var]

    used_series_vars = sorted(_referenced_names(cleaned) & (series_vars or set()))

    # If the cell chains off a pd.Series from an un-executed ask() cell, keep string block + external_series
    if used_series_vars:
        res_var = f"{cell_var}_res"
        code = _format_calc_call(
            f'"""\n{cleaned}\n"""',
            result_var=res_var,
            title=display_title,
            name_arg=cell_var,
            frequency=frequency,
            scale_units=scale_units,
            unit_overrides=unit_overrides,
            external_var_names=used_series_vars,
        )
        exported = [
            stmt.targets[0].id
            for stmt in module.body
            if isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and not stmt.targets[0].id.startswith("_")
        ] or [cell_var]
        if len(exported) == 1:
            code += f"\n{exported[0]} = {res_var}.values"
        else:
            code += "\n" + "\n".join(f"{name} = {res_var}[{name!r}]" for name in exported)
        return code, exported

    # Single expression -> bind to `cell_var = <expr>` while preserving leading `#` comments
    if len(module.body) == 1 and isinstance(module.body[0], ast.Expr):
        lines = cleaned.splitlines()
        comment_lines: list[str] = []
        expr_lines: list[str] = []
        for line in lines:
            if not expr_lines and (not line.strip() or line.lstrip().startswith("#")):
                comment_lines.append(line)
            else:
                expr_lines.append(line)
        expr_body = "\n".join(expr_lines).strip()
        prefix = ("\n".join(comment_lines).rstrip() + "\n") if any(l.strip() for l in comment_lines) else ""
        if "\n" in expr_body:
            binding = f"{prefix}{cell_var} = (\n    " + "\n    ".join(expr_body.splitlines()) + "\n)"
        else:
            binding = f"{prefix}{cell_var} = {expr_body}"
        res_var = _result_var_name(cell_var, {cell_var})
        calc_block = _format_calc_call(
            cell_var,
            result_var=res_var,
            title=display_title,
            name_arg=cell_var,
            frequency=frequency,
            scale_units=scale_units,
            unit_overrides=unit_overrides,
        )
        return f"{binding}\n\n{calc_block}", [cell_var]

    # Multi-line `name = expr` block -> already valid Python DSL!
    assigned = [
        stmt.targets[0].id
        for stmt in module.body
        if isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
    ]
    public = [name for name in assigned if not name.startswith("_")]
    reserved = set(assigned)
    res_var = _result_var_name(cell_var, reserved)

    if len(public) == 1:
        target_expr = public[0]
        name_arg = public[0]
    else:
        pairs = ", ".join(f"{name!r}: {name}" for name in public)
        target_expr = f"{{{pairs}}}"
        name_arg = None

    calc_block = _format_calc_call(
        target_expr,
        result_var=res_var,
        title=display_title,
        name_arg=name_arg,
        frequency=frequency,
        scale_units=scale_units,
        unit_overrides=unit_overrides,
    )
    return f"{cleaned}\n\n{calc_block}", public


def export_ipynb(
    nb: Notebook,
    outputs: Mapping[str, CellOutput],
    *,
    start: date,
    end: date,
    saved_indicators: Mapping[str, Indicator] | None = None,
) -> str:
    """Export the research notebook as a clean, idiomatic nbformat 4.5 Jupyter `.ipynb` file."""
    body_cells: list[dict[str, Any]] = []
    used_symbols: set[str] = set()
    series_vars: set[str] = set()

    for idx, cell in enumerate(nb.cells):
        out = outputs.get(cell.id)
        if cell.kind == "markdown":
            body_cells.append({
                "cell_type": "markdown",
                "metadata": {},
                "source": _source_lines(cell.content),
            })
            continue

        cell_var = safe_var_name(cell.title, f"cell_{idx + 1}")
        display_title = cell.title.strip() or cell_var

        if cell.kind == "formula":
            code, exported = _compile_dsl_block_to_python(
                cell.content,
                cell_var=cell_var,
                display_title=display_title,
                frequency=cell.frequency,
                scale_units=cell.scale_units,
                unit_overrides=cell.unit_overrides or None,
                series_vars=series_vars,
            )
            if _referenced_names(cell.content) & series_vars:
                series_vars.update(exported)
            else:
                series_vars.difference_update(exported)
            used_symbols.update(_referenced_names(code))
            body_cells.append({
                "cell_type": "code",
                "execution_count": out.execution_count if out and out.execution_count else None,
                "metadata": {},
                "outputs": [],
                "source": _source_lines(code),
            })
            continue

        if cell.kind == "question":
            if out is not None and out.calculation is not None:
                indicator = out.calculation.indicator
                formula_text, freq, overrides = formula_from_calculation(indicator)
                header = f"# Question: {cell.content.strip()}\n" if cell.content.strip() else ""
                code, exported = _compile_dsl_block_to_python(
                    formula_text,
                    cell_var=cell_var,
                    display_title=indicator.name,
                    frequency=freq,
                    scale_units=True,
                    unit_overrides=overrides or None,
                    series_vars=set(),
                )
                code = f"{header}{code}"
                series_vars.difference_update(exported)
            else:
                run_var = f"{cell_var}_run"
                prompt_text = cell.content.strip()
                code = (
                    f"# Question: {prompt_text}\n"
                    f"{run_var} = ask({prompt_text!r}, start=START, end=END)\n"
                    f"{cell_var} = {run_var}.calculation.values\n"
                    f"{cell_var}.plot(title={display_title!r})\n"
                    f"{cell_var}.tail()"
                )
                series_vars.add(cell_var)
            used_symbols.update(_referenced_names(code))
            body_cells.append({
                "cell_type": "code",
                "execution_count": out.execution_count if out and out.execution_count else None,
                "metadata": {},
                "outputs": [],
                "source": _source_lines(code),
            })
            continue

        if cell.kind == "saved":
            indicator = (saved_indicators or {}).get(cell.content.strip())
            if indicator is None and out is not None and out.calculation is not None:
                indicator = out.calculation.indicator
            if indicator is not None:
                formula_text, freq, overrides = formula_from_calculation(indicator)
                var_name = safe_var_name(cell.title or indicator.name, f"cell_{idx + 1}")
                code, exported = _compile_dsl_block_to_python(
                    formula_text,
                    cell_var=var_name,
                    display_title=indicator.name,
                    frequency=freq,
                    scale_units=True,
                    unit_overrides=overrides or None,
                    series_vars=set(),
                )
                series_vars.difference_update(exported)
                used_symbols.update(_referenced_names(code))
            else:
                code = f"# Saved indicator: {cell.content.strip()}"
            body_cells.append({
                "cell_type": "code",
                "execution_count": out.execution_count if out and out.execution_count else None,
                "metadata": {},
                "outputs": [],
                "source": _source_lines(code),
            })

    imports = [name for name in _DSL_IMPORT_ORDER if name in used_symbols]
    import_line = f"from evdschat import {', '.join(imports)}\n\n" if imports else "import evdschat\n\n"
    setup_source = (
        f"{import_line}"
        f'START = "{start.isoformat()}"\n'
        f'END = "{end.isoformat()}"\n'
    )

    jupyter_cells: list[dict[str, Any]] = [
        {
            "cell_type": "markdown",
            "metadata": {},
            "source": _source_lines(
                f"# {nb.name}\n\n"
                f"Generated by **EVDSChat** · Date range: `{start.isoformat()}` to `{end.isoformat()}`"
            ),
        },
        {
            "cell_type": "code",
            "execution_count": None,
            "metadata": {},
            "outputs": [],
            "source": _source_lines(setup_source),
        },
        *body_cells,
    ]

    payload = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python", "version": "3.11"},
        },
        "cells": jupyter_cells,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def export_markdown(
    nb: Notebook,
    outputs: Mapping[str, CellOutput],
    *,
    start: date,
    end: date,
) -> str:
    """Export the notebook and latest calculated outputs as a clean Markdown research brief."""
    lines = [
        f"# {nb.name}",
        "",
        f"- **Date range:** {start.isoformat()} to {end.isoformat()}",
        f"- **Exported:** {_now_iso()}",
        "",
    ]
    for idx, cell in enumerate(nb.cells, 1):
        out = outputs.get(cell.id)
        if cell.kind == "markdown":
            lines.append(cell.content.strip())
            lines.append("")
            continue
        heading = cell.title.strip() or f"Cell {idx}"
        lines.append(f"## {idx}. {heading} ({cell.kind})")
        lines.append("")
        if cell.kind == "question":
            lines.append(f"> {cell.content.strip()}")
            lines.append("")
        elif cell.kind == "formula":
            lines.append("```python")
            lines.append(cell.content.strip())
            lines.append("```")
            lines.append("")
        elif cell.kind == "saved":
            lines.append(f"Saved indicator: **{cell.content.strip()}**")
            lines.append("")

        if out is None:
            lines.append("_Not executed._")
            lines.append("")
            continue
        if out.status != "ok":
            lines.append(f"> Status ({out.status}): {out.message}")
            lines.append("")
            continue
        if out.exported_vars:
            lines.append("| Series | Latest period | Latest value | Unit |")
            lines.append("| --- | --- | ---: | --- |")
            for var, values in out.exported_vars.items():
                obs = values.dropna()
                unit = out.exported_units.get(var, "")
                if obs.empty:
                    lines.append(f"| `{var}` | — | — | {unit} |")
                else:
                    period_str = obs.index[-1].strftime("%Y-%m-%d")
                    lines.append(f"| `{var}` | {period_str} | {float(obs.iloc[-1]):,.2f} | {unit} |")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
