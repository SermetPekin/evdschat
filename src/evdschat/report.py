"""Shareable outputs for one calculation: an Excel workbook and a one-page methodology report."""

import html
import json
import re
from dataclasses import asdict
from io import BytesIO

import pandas as pd

from evdschat.calculation import CalculationResult, source_unit
from evdschat.indicators import output_series
from evdschat.stats import narrative_bullets, summarize_stats

FREQUENCY_NOTE = "Dates label the start of each period, not release dates. Missing inputs are never filled."


def _research(result: CalculationResult) -> dict:
    path = result.directory / "research.json" if result.directory is not None else None
    if path is None or not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sources_table(result: CalculationResult) -> pd.DataFrame:
    plan = result.indicator.plan
    if plan is None:
        return pd.DataFrame(columns=["Code", "Name", "Native frequency", "Source unit", "Canonical unit", "Scaling factor", "Aggregation"])
    return pd.DataFrame([
        {
            "Code": source.code, "Name": source.name, "Native frequency": source.frequency,
            "Source unit": source.unit, "Canonical unit": source_unit(source)[2],
            "Scaling factor": source_unit(source)[0], "Aggregation": source.aggregation,
        }
        for source in plan.inputs
    ])


def summary(result: CalculationResult) -> list[tuple[str, str]]:
    """Ordered (label, value) facts shared by every report format."""
    indicator, plan = result.indicator, result.indicator.plan
    observed = result.values.dropna()
    research = _research(result)
    facts = []
    thread = research.get("thread") or ([research["question"]] if research.get("question") else [])
    if thread:
        facts.append(("Question", str(thread[0])))
    if len(thread) > 1:
        facts.append(("Follow-ups", " → ".join(str(item) for item in thread[1:])))
    facts += [("Indicator", indicator.name), ("Unit", indicator.unit)]
    if plan is not None:
        facts.append(("Frequency", plan.frequency))
    if not observed.empty:
        facts += [
            ("Latest value", f"{observed.iloc[-1]:,.4f} ({observed.index[-1]:%Y-%m-%d})"),
            ("Periods with results", f"{len(observed)} of {len(result.values)}"),
        ]
    if result.start and result.end:
        facts.append(("Requested range", f"{result.start:%Y-%m-%d} to {result.end:%Y-%m-%d}"))
    facts += [("Formula", indicator.formula), ("Retrieved (UTC)", result.retrieved_at), ("Source", "CBRT EVDS")]
    return facts


def series_table(result: CalculationResult) -> pd.DataFrame:
    series_map = result.output_series_map()
    rows = []
    for item in output_series(result.indicator):
        obs = series_map[item.label].dropna()
        latest = f"{obs.iloc[-1]:,.4f} ({obs.index[-1]:%Y-%m-%d})" if not obs.empty else "—"
        rows.append({"Series": item.label, "Unit": item.unit, "Formula": item.formula, "Latest": latest})
    return pd.DataFrame(rows)


def markdown(result: CalculationResult) -> str:
    indicator, plan = result.indicator, result.indicator.plan
    lines = [f"# {indicator.name}", ""]
    lines += [f"- **{label}:** `{value}`" if label == "Formula" else f"- **{label}:** {value}" for label, value in summary(result)]
    lines += ["", "## Description", "", indicator.description, ""]
    if result.is_multi_series:
        stbl = series_table(result)
        lines += ["## Series", "", "| " + " | ".join(stbl.columns) + " |", "|" + "---|" * len(stbl.columns)]
        lines += ["| " + " | ".join(str(value).replace("|", "\\|") for value in row) + " |" for row in stbl.itertuples(index=False)]
        lines.append("")
    if plan is not None and plan.assumptions:
        lines += ["## Assumptions", ""] + [f"- {item}" for item in plan.assumptions] + [""]
    table = sources_table(result)
    if not table.empty:
        lines += ["## Sources", "", "| " + " | ".join(table.columns) + " |", "|" + "---|" * len(table.columns)]
        lines += ["| " + " | ".join(str(value).replace("|", "\\|") for value in row) + " |" for row in table.itertuples(index=False)]
        lines.append("")
    notes = list(result.warnings) + (list(plan.checks) if plan is not None else [])
    if notes:
        lines += ["## Checks and notes", ""] + [f"- {item}" for item in notes] + [""]
    lines += ["## Method", "", FREQUENCY_NOTE,
              "Observations were downloaded from EVDS and every calculation ran locally; "
              "the AI model chose sources and the formula but never saw or produced values.", ""]
    return "\n".join(lines)


def html_report(result: CalculationResult) -> str:
    """Self-contained, print-friendly page (use the browser's Print → Save as PDF)."""
    indicator, plan = result.indicator, result.indicator.plan
    escape = html.escape
    observed = result.values.dropna()
    kpis = []
    if result.is_multi_series:
        series_map = result.output_series_map()
        for item in output_series(indicator)[:4]:
            item_obs = series_map[item.label].dropna()
            if not item_obs.empty:
                kpis.append((f"{item.label} ({item_obs.index[-1]:%Y-%m-%d})", f"{item_obs.iloc[-1]:,.4f} {item.unit}"))
    elif not observed.empty:
        kpis.append((
            f"Latest ({observed.index[-1]:%Y-%m-%d})",
            f"{observed.iloc[-1]:,.4f} {indicator.unit}",
        ))
        kpis.append(("Range", f"{observed.min():,.2f} – {observed.max():,.2f}"))
        kpis.append(("Coverage", f"{len(observed)} of {len(result.values)} periods"))
    kpi_html = (
        "<div class='kpis'>"
        + "".join(
            f"<div class='kpi'><div class='kpi-label'>{escape(label)}</div>"
            f"<div class='kpi-value'>{escape(value)}</div></div>"
            for label, value in kpis
        )
        + "</div>"
        if kpis else ""
    )
    facts = "".join(
        f"<tr><th>{escape(label)}</th><td>{'<code>' + escape(value) + '</code>' if label == 'Formula' else escape(value)}</td></tr>"
        for label, value in summary(result)
    )
    unit_meta = " · ".join(dict.fromkeys(item.unit for item in output_series(indicator))) if result.is_multi_series else indicator.unit
    subtitle_parts = [part for part in (plan.frequency.capitalize() if plan else None, unit_meta, "CBRT EVDS") if part]
    sections = [
        f"<header><div class='eyebrow'>EVDSChat · Methodology Report</div>"
        f"<h1>{escape(indicator.name)}</h1>"
        f"<div class='meta'>{escape(' · '.join(subtitle_parts))}</div></header>",
        kpi_html,
        f"<table class='facts'>{facts}</table>",
        f"<h2>Description</h2><p>{escape(indicator.description)}</p>",
    ]
    if result.is_multi_series:
        sections.append("<h2>Series</h2>" + series_table(result).to_html(index=False, border=0, classes="grid", escape=True))
    if plan is not None and plan.assumptions:
        sections.append("<h2>Assumptions</h2><ul>" + "".join(f"<li>{escape(item)}</li>" for item in plan.assumptions) + "</ul>")
    table = sources_table(result)
    if not table.empty:
        sections.append("<h2>Sources</h2>" + table.to_html(index=False, border=0, classes="grid", escape=True))
    notes = list(result.warnings) + (list(plan.checks) if plan is not None else [])
    if notes:
        sections.append("<h2>Checks and notes</h2><ul>" + "".join(f"<li>{escape(item)}</li>" for item in notes) + "</ul>")
    if result.is_multi_series:
        values = result.output_frame().rename(columns={"period": "Period"})
    else:
        values = result.values.rename("Value").reset_index().rename(columns={"period": "Period"})
    values["Period"] = pd.to_datetime(values["Period"]).dt.strftime("%Y-%m-%d")
    sections.append("<h2>Values</h2>" + values.to_html(index=False, border=0, classes="grid numeric", na_rep="—", float_format=lambda v: f"{v:,.4f}"))
    sections.append(
        f"<h2>Method</h2><p>{escape(FREQUENCY_NOTE)} Observations were downloaded from EVDS and every "
        "calculation ran locally; the AI model chose sources and the formula but never saw or produced values.</p>"
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{escape(indicator.name)} · EVDSChat</title>
<style>
 :root {{ --accent: #0F766E; --ink: #132022; --muted: #526366; --surface: #F4F7F7; --border: #DCE4E5; }}
 body {{ font: 15px/1.6 Inter, system-ui, -apple-system, sans-serif; color: var(--ink); max-width: 860px; margin: 2.5rem auto; padding: 0 1.5rem; }}
 header {{ border-top: 3px solid var(--accent); padding-top: 1.1rem; margin-bottom: 1.5rem; }}
 .eyebrow {{ font-size: 0.78rem; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--accent); margin-bottom: 0.35rem; }}
 h1 {{ font-size: 1.85rem; line-height: 1.2; letter-spacing: -0.025em; margin: 0 0 0.35rem; }}
 .meta {{ font-size: 0.9rem; color: var(--muted); }}
 .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 0.75rem; margin: 1.25rem 0 1.5rem; }}
 .kpi {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 0.85rem 1rem; }}
 .kpi-label {{ font-size: 0.78rem; color: var(--muted); margin-bottom: 0.25rem; }}
 .kpi-value {{ font-size: 1.15rem; font-weight: 650; font-variant-numeric: tabular-nums; }}
 h2 {{ font-size: 1rem; letter-spacing: -0.01em; margin: 1.85rem 0 0.65rem; color: var(--accent); border-bottom: 1px solid var(--border); padding-bottom: 0.3rem; }}
 ul {{ padding-left: 1.25rem; }}
 li {{ margin: 0.25rem 0; }}
 table {{ border-collapse: collapse; width: 100%; font-size: 0.88rem; font-variant-numeric: tabular-nums; }}
 th, td {{ text-align: left; padding: 0.45rem 0.65rem; border-bottom: 1px solid var(--border); vertical-align: top; }}
 .facts th {{ width: 11.5rem; color: var(--muted); font-weight: 500; }}
 .grid th {{ background: var(--surface); color: var(--muted); font-weight: 600; }}
 .grid tbody tr:nth-child(even) {{ background: #FAFDFD; }}
 .numeric th:last-child, .numeric td:last-child {{ text-align: right; }}
 code {{ font: 0.84rem 'JetBrains Mono', ui-monospace, monospace; background: var(--surface); padding: 0.15rem 0.35rem; border-radius: 4px; word-break: break-all; }}
 footer {{ margin-top: 2.5rem; padding-top: 0.85rem; border-top: 1px solid var(--border); color: var(--muted); font-size: 0.8rem; }}
 @media print {{ body {{ margin: 0; padding: 0; }} .kpi {{ break-inside: avoid; }} h2 {{ break-after: avoid; }} }}
</style></head><body>
{''.join(sections)}
<footer>Generated by EVDSChat · Data: CBRT EVDS · Local calculation</footer>
</body></html>"""


def _sheet(name: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]", "_", name)[:31] or "Sheet"
    candidate, number = base, 2
    while candidate.casefold() in used:
        suffix = f" ({number})"
        candidate, number = base[: 31 - len(suffix)] + suffix, number + 1
    used.add(candidate.casefold())
    return candidate


def workbook(result: CalculationResult) -> bytes:
    buffer = BytesIO()
    used: set[str] = set()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        if result.is_multi_series:
            values = result.output_frame()
        else:
            values = result.values.rename(result.indicator.unit).reset_index()
        values.to_excel(writer, sheet_name=_sheet("Indicator", used), index=False)
        pd.DataFrame(summary(result), columns=["Item", "Value"]).to_excel(
            writer, sheet_name=_sheet("Methodology", used), index=False,
        )
        sources_table(result).to_excel(writer, sheet_name=_sheet("Sources", used), index=False)
        result.aligned.to_excel(writer, sheet_name=_sheet("Aligned inputs", used), index=False)
        for code, frame in result.raw.items():
            frame.to_excel(writer, sheet_name=_sheet(code, used), index=False)
        for sheet in writer.book.worksheets:
            for column in sheet.columns:
                width = max(len(str(cell.value)) if cell.value is not None else 0 for cell in column)
                sheet.column_dimensions[column[0].column_letter].width = min(max(10, width + 2), 60)
    return buffer.getvalue()


def python_script(result: CalculationResult) -> str:
    """Standalone, human-readable Python script using evdspy, pandas, and (when needed) demetrapy."""
    from evdschat.codegen import generate_python_script

    return generate_python_script(result)


def notebook(result: CalculationResult) -> str:
    """Reproducible Jupyter Notebook (.ipynb, nbformat 4.5) using evdspy, pandas, and demetrapy."""
    from evdschat.codegen import generate_notebook

    return generate_notebook(result, markdown(result))
