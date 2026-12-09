"""Jupyter-style sequential research notebook UI for EVDSChat."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date
from io import BytesIO

import pandas as pd
import streamlit as st

from evdschat import config, dsl, notebook as nb_mod, saved
from evdschat.charts import line_chart
from evdschat.compare import compare
from evdschat.indicator_ui import (
    DEFAULT_START,
    INDICATORS_PATH,
    PLAYGROUND_EXAMPLES,
    PLAYGROUND_FUNCTIONS,
    RUNS_PATH,
    _format,
    _format_delta,
    _period_format,
    _period_label,
    _playground_excel,
    _set_date_preset,
)
from evdschat.indicators import Indicator, load_indicators, output_series
from evdschat.workflow import Conversation, run_followup

_CELL_BADGE = {
    "question": ("Question · AI", ":material/auto_awesome:", "blue"),
    "formula": ("Formula · Zero AI", ":material/code:", "green"),
    "markdown": ("Note", ":material/notes:", "gray"),
    "saved": ("Saved indicator", ":material/bookmark:", "violet"),
}

_FREQ_OPTIONS = ["Auto (finest common)", "monthly", "quarterly", "annual", "native"]


def _ensure_notebook_state() -> tuple[nb_mod.Notebook, dict[str, nb_mod.CellOutput]]:
    st.session_state.setdefault("start_date", DEFAULT_START)
    st.session_state.setdefault("end_date", date.today())
    if "nb_doc" not in st.session_state:
        st.session_state["nb_doc"] = nb_mod.default_notebook()
    if "nb_outputs" not in st.session_state:
        st.session_state["nb_outputs"] = {}
    if "nb_exec_counter" not in st.session_state:
        st.session_state["nb_exec_counter"] = 0
    if "nb_editing_notes" not in st.session_state:
        st.session_state["nb_editing_notes"] = set()
    return st.session_state["nb_doc"], st.session_state["nb_outputs"]


def _next_exec_count() -> int:
    count = int(st.session_state.get("nb_exec_counter", 0)) + 1
    st.session_state["nb_exec_counter"] = count
    return count


def _sync_widget_values_to_notebook(doc: nb_mod.Notebook) -> None:
    """Pull latest edited text/title/options from widget keys back onto NotebookCell objects."""
    title_val = st.session_state.get("nb_title_input")
    if isinstance(title_val, str) and title_val.strip():
        doc.name = title_val.strip()
    for cell in doc.cells:
        t_key = f"nb_cell_title_{cell.id}"
        c_key = f"nb_cell_content_{cell.id}"
        f_key = f"nb_cell_freq_{cell.id}"
        s_key = f"nb_cell_scale_{cell.id}"
        if t_key in st.session_state:
            cell.title = str(st.session_state[t_key])
        if c_key in st.session_state:
            cell.content = str(st.session_state[c_key])
        if cell.kind == "formula":
            if f_key in st.session_state:
                val = st.session_state[f_key]
                cell.frequency = None if val == "Auto (finest common)" else str(val)
            if s_key in st.session_state:
                cell.scale_units = bool(st.session_state[s_key])


def _seed_cell_widgets(cell: nb_mod.NotebookCell) -> None:
    st.session_state.setdefault(f"nb_cell_title_{cell.id}", cell.title)
    st.session_state.setdefault(f"nb_cell_content_{cell.id}", cell.content)
    if cell.kind == "formula":
        st.session_state.setdefault(
            f"nb_cell_freq_{cell.id}",
            cell.frequency if cell.frequency in _FREQ_OPTIONS else "Auto (finest common)",
        )
        st.session_state.setdefault(f"nb_cell_scale_{cell.id}", cell.scale_units)


def _load_notebook_into_session(doc: nb_mod.Notebook) -> None:
    old_doc: nb_mod.Notebook | None = st.session_state.get("nb_doc")
    if old_doc is not None:
        for cell in old_doc.cells:
            for prefix in ("nb_cell_title_", "nb_cell_content_", "nb_cell_freq_", "nb_cell_scale_"):
                st.session_state.pop(f"{prefix}{cell.id}", None)
    st.session_state["nb_doc"] = doc
    st.session_state["nb_title_input"] = doc.name
    st.session_state["nb_outputs"] = {}
    st.session_state["nb_exec_counter"] = 0
    st.session_state["nb_editing_notes"] = {
        cell.id for cell in doc.cells if cell.kind == "markdown" and not cell.content.strip()
    }
    for cell in doc.cells:
        _seed_cell_widgets(cell)


def _apply_pending_notebook_load() -> None:
    pending: nb_mod.Notebook | None = st.session_state.pop("nb_pending_load", None)
    if pending is not None:
        _load_notebook_into_session(pending)


def _add_cell(kind: str, *, insert_at: int | None = None, saved_default: str = "") -> None:
    doc, _ = _ensure_notebook_state()
    if len(doc.cells) >= nb_mod.MAX_CELLS:
        st.warning(f"A notebook supports at most {nb_mod.MAX_CELLS} cells.")
        return
    idx = len(doc.cells) if insert_at is None else max(0, min(insert_at, len(doc.cells)))
    default_title = f"cell_{idx + 1}" if kind in {"question", "formula"} else ""
    cell = nb_mod.new_cell(
        kind,
        title=default_title,
        content=saved_default if kind == "saved" else "",
    )
    doc.cells.insert(idx, cell)
    _seed_cell_widgets(cell)
    if kind == "markdown":
        st.session_state.setdefault("nb_editing_notes", set()).add(cell.id)


def _delete_cell(cell_id: str) -> None:
    doc, outputs = _ensure_notebook_state()
    doc.cells = [c for c in doc.cells if c.id != cell_id]
    outputs.pop(cell_id, None)
    st.session_state.get("nb_editing_notes", set()).discard(cell_id)
    for prefix in ("nb_cell_title_", "nb_cell_content_", "nb_cell_freq_", "nb_cell_scale_"):
        st.session_state.pop(f"{prefix}{cell_id}", None)


def _move_cell(cell_id: str, delta: int) -> None:
    doc, _ = _ensure_notebook_state()
    positions = [i for i, c in enumerate(doc.cells) if c.id == cell_id]
    if not positions:
        return
    idx = positions[0]
    target = idx + delta
    if 0 <= target < len(doc.cells):
        doc.cells[idx], doc.cells[target] = doc.cells[target], doc.cells[idx]


def _duplicate_cell(cell_id: str) -> None:
    doc, _ = _ensure_notebook_state()
    _sync_widget_values_to_notebook(doc)
    for idx, cell in enumerate(doc.cells):
        if cell.id == cell_id:
            if len(doc.cells) >= nb_mod.MAX_CELLS:
                return
            copy_cell = nb_mod.new_cell(
                cell.kind,
                title=f"{cell.title}_copy" if cell.title else "",
                content=cell.content,
                frequency=cell.frequency,
                scale_units=cell.scale_units,
                unit_overrides=cell.unit_overrides,
            )
            doc.cells.insert(idx + 1, copy_cell)
            _seed_cell_widgets(copy_cell)
            if copy_cell.kind == "markdown":
                st.session_state.setdefault("nb_editing_notes", set()).add(copy_cell.id)
            return


def _convert_question_to_formula(cell_id: str) -> None:
    doc, outputs = _ensure_notebook_state()
    out = outputs.get(cell_id)
    if out is None or out.calculation is None:
        return
    for idx, cell in enumerate(doc.cells):
        if cell.id == cell_id:
            code, freq, overrides = nb_mod.formula_from_calculation(out.calculation.indicator)
            new_c = nb_mod.new_cell(
                "formula",
                title=nb_mod.safe_var_name(cell.title or out.calculation.indicator.name, f"cell_{idx + 2}"),
                content=code,
                frequency=freq,
                scale_units=True,
                unit_overrides=overrides,
            )
            doc.cells.insert(idx + 1, new_c)
            _seed_cell_widgets(new_c)
            return


def _find_cell(cell_id: str) -> nb_mod.NotebookCell | None:
    doc: nb_mod.Notebook | None = st.session_state.get("nb_doc")
    if doc is None:
        return None
    for cell in doc.cells:
        if cell.id == cell_id:
            return cell
    return None


def _insert_var_into_formula(cell_id: str, pill_key: str) -> None:
    var_name = st.session_state.get(pill_key)
    if not var_name or not isinstance(var_name, str):
        return
    content_key = f"nb_cell_content_{cell_id}"
    current = str(st.session_state.get(content_key, ""))
    sep = "\n" if current.strip() and not current.endswith(("\n", " ", "(", "+", "-", "*", "/")) else ""
    updated = f"{current}{sep}{var_name}" if current else var_name
    st.session_state[content_key] = updated
    cell = _find_cell(cell_id)
    if cell is not None:
        cell.content = updated
    st.session_state[pill_key] = None


def _insert_fn_into_formula(cell_id: str, pill_key: str) -> None:
    choice = st.session_state.get(pill_key)
    if choice and choice in PLAYGROUND_FUNCTIONS:
        template = PLAYGROUND_FUNCTIONS[choice][2]
        content_key = f"nb_cell_content_{cell_id}"
        current = str(st.session_state.get(content_key, "")).rstrip()
        updated = f"{current}\n{template}" if current else template
        st.session_state[content_key] = updated
        cell = _find_cell(cell_id)
        if cell is not None:
            cell.content = updated
        st.session_state[pill_key] = None


def _apply_example_to_formula(cell_id: str, pill_key: str) -> None:
    choice = st.session_state.get(pill_key)
    if choice and choice in PLAYGROUND_EXAMPLES:
        snippet, freq = PLAYGROUND_EXAMPLES[choice]
        st.session_state[f"nb_cell_content_{cell_id}"] = snippet
        st.session_state[f"nb_cell_freq_{cell_id}"] = freq
        cell = _find_cell(cell_id)
        if cell is not None:
            cell.content = snippet
            cell.frequency = None if freq == "Auto (finest common)" else freq
        st.session_state[pill_key] = None


def _execute_single_cell(
    doc: nb_mod.Notebook,
    outputs: dict[str, nb_mod.CellOutput],
    index: int,
    *,
    start: date,
    end: date,
    setup: config.Status | None,
    saved_map: dict[str, Indicator],
) -> None:
    cell = doc.cells[index]
    if cell.kind == "question" and setup is not None and not setup.ready:
        outputs[cell.id] = nb_mod.CellOutput(
            kind="question",
            status="error",
            message=(
                "AI Question cells require EVDS key, AI provider key, and TCMB catalog sign-in. "
                "Formula, Note, and Saved indicator cells work right now with your EVDS key."
            ),
            execution_count=_next_exec_count(),
        )
        return
    exec_n = _next_exec_count()
    if cell.kind == "markdown":
        st.session_state.get("nb_editing_notes", set()).discard(cell.id)
        outputs[cell.id] = nb_mod.run_cell(
            cell, index, doc.cells, outputs, start=start, end=end, execution_count=exec_n,
        )
        return
    label = f"Running cell [{index + 1}] ({cell.kind})…"
    with st.status(label, expanded=False) as status:
        def report_progress(msg: str) -> None:
            status.update(label=f"[{index + 1}] {msg}")

        out = nb_mod.run_cell(
            cell,
            index,
            doc.cells,
            outputs,
            start=start,
            end=end,
            execution_count=exec_n,
            progress=report_progress if cell.kind == "question" else None,
            saved_indicators=saved_map,
            runs_root=RUNS_PATH,
        )
        outputs[cell.id] = out
        status.update(
            label=f"[{index + 1}] Done" if out.status == "ok" else f"[{index + 1}] {out.status}",
            state="complete" if out.status == "ok" else "error",
        )


def _render_calc_result_output(cell: nb_mod.NotebookCell, out: nb_mod.CellOutput) -> None:
    result = out.calc_result
    if result is None:
        return
    cols = list(result.series)
    col_units = {
        label: dsl._infer_output_unit(expr, result.units)
        for label, expr in result.formulas.items()
    }
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if result.frequency:
            st.badge(result.frequency.capitalize(), icon=":material/calendar_month:", color="gray")
        st.badge(f"{len(cols)} series" if len(cols) > 1 else "1 series", color="gray")
        if out.exported_vars:
            exported_names = ", ".join(out.exported_vars)
            st.badge(f"Exports: {exported_names}", icon=":material/output:", color="green")
        if result.warnings:
            st.badge(f"{len(result.warnings)} note(s)", icon=":material/info:", color="orange")

    with st.grid(min(len(cols), 3), gap="small"):
        for label in cols:
            obs = result.series[label].dropna()
            unit_label = col_units[label]
            if obs.empty:
                st.metric(label, "—", border=True, height="stretch", help=f"No values ({unit_label}).")
                continue
            latest = obs.iloc[-1]
            prev = obs.iloc[-2] if len(obs) > 1 else None
            st.metric(
                label=label,
                value=_format(latest),
                delta=_format_delta(latest - prev) if prev is not None else None,
                delta_color="off",
                delta_description=f"{_period_label(obs.index[-1], result.frequency)} · {unit_label}",
                border=True,
                height="stretch",
            )

    chart_tab, data_tab, details_tab = st.tabs(["Chart", "Data", "Details"], key=f"nb-tabs-{cell.id}")
    with chart_tab:
        distinct_units = list(dict.fromkeys(col_units.values()))
        mode = "Values"
        if len(cols) > 1:
            default_mode = "Indexed (100)" if len(distinct_units) > 2 else "Values"
            mode = st.segmented_control(
                "Chart scale",
                ["Values", "Indexed (100)"],
                default=default_mode,
                key=f"nb_chart_mode_{cell.id}",
                label_visibility="collapsed",
            ) or default_mode
        if mode == "Values" and len(distinct_units) > 2:
            mode = "Indexed (100)"
        if mode == "Indexed (100)" and len(cols) > 1:
            try:
                compared = compare(
                    {label: (result.series[label], col_units[label]) for label in cols},
                    indexed=True,
                )
            except ValueError as exc:
                st.warning(str(exc))
            else:
                if compared.units:
                    line_chart(
                        compared.frame,
                        compared.units,
                        height=300,
                        key=f"nb_chart_idx_{cell.id}",
                        alt=f"Indexed comparison of {', '.join(cols)} in cell {cell.title or cell.id}",
                    )
        else:
            line_chart(
                result.frame.reset_index(),
                col_units,
                height=300,
                key=f"nb_chart_val_{cell.id}",
                alt=f"Calculated time series for {', '.join(cols)} in cell {cell.title or cell.id}",
            )
    with data_tab:
        display_df = result.frame.reset_index()
        st.dataframe(
            display_df,
            hide_index=True,
            width="stretch",
            column_config={
                "period": st.column_config.DateColumn("Period", format=_period_format(result.frequency)),
                **{
                    label: st.column_config.NumberColumn(f"{label} ({col_units[label]})", format="localized")
                    for label in cols
                },
            },
            alt=f"Calculated values table for cell {cell.title or cell.id}",
        )
        with st.container(horizontal=True, gap="small"):
            st.download_button(
                "CSV",
                data=display_df.to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8-sig"),
                file_name=f"{nb_mod.safe_var_name(cell.title, cell.id)}.csv",
                mime="text/csv",
                icon=":material/download:",
                type="tertiary",
                key=f"nb-csv-{cell.id}",
            )
            st.download_button(
                "Excel",
                data=lambda r=result: _playground_excel(r),
                file_name=f"{nb_mod.safe_var_name(cell.title, cell.id)}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                icon=":material/table_view:",
                type="tertiary",
                key=f"nb-xlsx-{cell.id}",
            )
    with details_tab:
        for label, expr in result.formulas.items():
            st.markdown(f"**{label}** :gray-badge[{col_units[label]}]")
            st.code(expr, language=None, wrap_lines=True)
        if result.metadata:
            st.dataframe(
                pd.DataFrame({
                    "Code": meta.get("SERIE.CODE", code),
                    "Name": meta.get("SERIE.NAME.ENG") or meta.get("SERIE.NAME") or code,
                    "Native frequency": meta.get("FREQUENCY.STR", ""),
                    "Aggregation": result.aggregations.get(code, "none"),
                    "Unit": result.units.get(code, ""),
                } for code, meta in result.metadata.items()),
                hide_index=True,
                width="stretch",
                alt=f"Source metadata resolved for cell {cell.title or cell.id}",
            )
        for warning in result.warnings:
            st.warning(warning, icon=":material/info:")


def _render_calculation_output(
    cell: nb_mod.NotebookCell,
    out: nb_mod.CellOutput,
    *,
    doc: nb_mod.Notebook,
    outputs: dict[str, nb_mod.CellOutput],
    index: int,
    start: date,
    end: date,
) -> None:
    calc_res = out.calculation
    if calc_res is None:
        return
    indicator = calc_res.indicator
    plan = indicator.plan
    freq = plan.frequency if plan is not None else None
    is_multi = calc_res.is_multi_series
    outs = output_series(indicator)

    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if freq:
            st.badge(freq.capitalize(), icon=":material/calendar_month:", color="gray")
        st.badge(indicator.unit if not is_multi else f"{len(outs)} series", icon=":material/straighten:", color="gray")
        if out.exported_vars:
            st.badge(f"Exports: {', '.join(out.exported_vars)}", icon=":material/output:", color="green")
        if calc_res.warnings:
            st.badge(f"{len(calc_res.warnings)} note(s)", icon=":material/info:", color="orange")

    if is_multi:
        smap = calc_res.output_series_map()
        umap = calc_res.output_units()
        with st.grid(min(len(outs), 3), gap="small"):
            for item in outs:
                obs = smap[item.label].dropna()
                if obs.empty:
                    st.metric(item.label, "—", border=True, height="stretch")
                    continue
                prev = obs.iloc[-2] if len(obs) > 1 else None
                st.metric(
                    f"{item.label} · {_period_label(obs.index[-1], freq)}",
                    _format(obs.iloc[-1]),
                    delta=_format_delta(obs.iloc[-1] - prev) if prev is not None else None,
                    delta_color="off",
                    delta_description=item.unit,
                    border=True,
                    height="stretch",
                )
    else:
        obs = calc_res.values.dropna()
        if not obs.empty:
            prev = obs.iloc[-2] if len(obs) > 1 else None
            with st.grid(3, gap="small"):
                st.metric(
                    f"Latest · {_period_label(obs.index[-1], freq)}",
                    _format(obs.iloc[-1]),
                    delta=_format_delta(obs.iloc[-1] - prev) if prev is not None else None,
                    delta_color="off",
                    delta_description=indicator.unit,
                    border=True,
                    height="stretch",
                )
                st.metric(
                    "Range (low – high)",
                    f"{_format(obs.min())} – {_format(obs.max())}",
                    border=True,
                    height="stretch",
                )
                st.metric("Periods", f"{len(obs)} of {len(calc_res.values)}", border=True, height="stretch")

    chart_tab, data_tab, sources_tab = st.tabs(["Chart", "Data", "Formula & sources"], key=f"nb-qtabs-{cell.id}")
    with chart_tab:
        if is_multi:
            line_chart(
                calc_res.output_frame(),
                calc_res.output_units(),
                height=300,
                key=f"nb_qchart_{cell.id}",
                alt=f"{indicator.name}: {', '.join(item.label for item in outs)}",
            )
        else:
            line_chart(
                calc_res.values.rename(indicator.name).reset_index(),
                {indicator.name: indicator.unit},
                height=300,
                key=f"nb_qchart_{cell.id}",
                alt=f"{indicator.name} ({indicator.unit}) over the selected range",
            )
    with data_tab:
        df = calc_res.output_frame() if is_multi else calc_res.values.rename(indicator.name).reset_index()
        st.dataframe(
            df,
            hide_index=True,
            width="stretch",
            alt=f"Calculated values for {indicator.name}",
        )
        st.download_button(
            "CSV",
            data=df.to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8-sig"),
            file_name=f"{nb_mod.safe_var_name(indicator.name, cell.id)}.csv",
            mime="text/csv",
            icon=":material/download:",
            type="tertiary",
            key=f"nb-qcsv-{cell.id}",
        )
    with sources_tab:
        st.markdown(f"**{indicator.name}** — {indicator.description}")
        if is_multi:
            for item in outs:
                st.code(f"{item.label} = {item.formula}", language=None, wrap_lines=True)
        else:
            st.code(indicator.formula, language=None, wrap_lines=True)
        if plan is not None and plan.inputs:
            st.dataframe(
                pd.DataFrame({
                    "Code": item.code,
                    "Name": item.name,
                    "Native frequency": item.frequency,
                    "Unit": item.unit,
                    "Aggregation": item.aggregation,
                } for item in plan.inputs),
                hide_index=True,
                width="stretch",
                alt=f"Verified EVDS source series for {indicator.name}",
            )
        for warning in calc_res.warnings:
            st.warning(warning, icon=":material/info:")

    if cell.kind == "question" and out.conversation is not None:
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            refine_text = st.text_input(
                "Refine this cell",
                key=f"nb_refine_{cell.id}",
                placeholder="Refine this cell — e.g. in USD, quarterly, seasonally adjusted…",
                label_visibility="collapsed",
            )
            if st.button("Refine", icon=":material/subdirectory_arrow_right:", key=f"nb-refine-btn-{cell.id}"):
                if refine_text.strip():
                    with st.status("Refining cell…", expanded=False) as status:
                        try:
                            refined = run_followup(
                                refine_text.strip(),
                                out.conversation,
                                start,
                                end,
                                consent=True,
                                output_root=RUNS_PATH,
                                progress=lambda m: status.update(label=m),
                            )
                        except (ValueError, RuntimeError, OSError) as exc:
                            status.update(label="Refinement failed", state="error")
                            st.error(str(exc))
                        else:
                            if refined.calculation is not None and isinstance(refined.proposal, Indicator):
                                exp_vars, exp_units, exp_freq = nb_mod.extract_exports(
                                    cell, index, calculation=refined.calculation,
                                )
                                outputs[cell.id] = nb_mod.CellOutput(
                                    kind="question",
                                    status="ok",
                                    calculation=refined.calculation,
                                    discovery=refined.discovery,
                                    conversation=Conversation(
                                        (*out.conversation.questions, refine_text.strip()),
                                        refined.proposal,
                                        refined.discovery,
                                    ),
                                    exported_vars=exp_vars,
                                    exported_units=exp_units,
                                    exported_frequency=exp_freq,
                                    ran_at=nb_mod._now_iso(),
                                    execution_count=_next_exec_count(),
                                )
                                status.update(label="Refined", state="complete")
                                st.rerun()
                            else:
                                status.update(label="More information needed", state="complete")
                                st.info(getattr(refined.proposal, "message", "Clarify the refinement."))


def _render_toolbar(
    doc: nb_mod.Notebook,
    outputs: dict[str, nb_mod.CellOutput],
    saved_map: dict[str, Indicator],
    *,
    setup: config.Status | None,
) -> tuple[date, date, bool]:
    st.session_state.setdefault("nb_title_input", doc.name)
    start: date = st.session_state["start_date"]
    end: date = st.session_state["end_date"]
    run_all_clicked = False

    with st.container(border=True, key="nb-toolbar"):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.text_input(
                "Notebook title",
                key="nb_title_input",
                max_chars=120,
                label_visibility="collapsed",
                placeholder="Untitled research notebook",
            )
            with st.popover(
                f"{start:%Y} – {end:%Y}",
                icon=":material/date_range:",
                type="tertiary",
                help="Shared date range for all notebook cells",
            ):
                start = st.date_input(
                    "Start date", key="start_date", min_value=date(1900, 1, 1), max_value=date.today(),
                )
                end = st.date_input(
                    "End date", key="end_date", min_value=date(1900, 1, 1), max_value=date.today(),
                )
                with st.container(horizontal=True, gap="small"):
                    st.button("5Y", key="nb-preset-5y", type="tertiary", on_click=_set_date_preset, kwargs={"years": 5})
                    st.button("10Y", key="nb-preset-10y", type="tertiary", on_click=_set_date_preset, kwargs={"years": 10})
                    st.button("2010+", key="nb-preset-2010", type="tertiary", on_click=_set_date_preset, kwargs={"since_year": 2010})
                    st.button("2000+", key="nb-preset-2000", type="tertiary", on_click=_set_date_preset, kwargs={"since_year": 2000})

            run_all_clicked = st.button(
                "Run all",
                type="primary",
                icon=":material/play_arrow:",
                key="nb-run-all",
                help="Execute all notebook cells sequentially from top to bottom.",
            )

            with st.popover("Notebooks", icon=":material/folder_open:", type="secondary"):
                if st.button("Save notebook locally", icon=":material/save:", key="nb-save-local", width="stretch"):
                    _sync_widget_values_to_notebook(doc)
                    try:
                        saved_path = nb_mod.save_notebook(doc)
                    except (ValueError, OSError) as exc:
                        st.error(str(exc))
                    else:
                        st.success(f"Saved `{saved_path.name}`.", icon=":material/check_circle:")

                st.divider()
                st.caption("Starter templates")
                for tmpl in nb_mod.STARTER_TEMPLATES:
                    if st.button(tmpl, key=f"nb-tmpl-{tmpl}", type="tertiary", width="stretch"):
                        st.session_state["nb_pending_load"] = nb_mod.starter_template(tmpl)
                        st.rerun()

                existing = nb_mod.list_notebooks()
                if existing:
                    st.divider()
                    st.caption("Saved notebooks")
                    for nb_name, nb_path in existing:
                        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                            if st.button(nb_name, key=f"nb-open-{nb_path.name}", type="tertiary"):
                                try:
                                    loaded = nb_mod.load_notebook(nb_path)
                                except (ValueError, OSError) as exc:
                                    st.error(str(exc))
                                else:
                                    st.session_state["nb_pending_load"] = loaded
                                    st.rerun()
                            st.space("stretch")
                            if st.button("", icon=":material/delete:", key=f"nb-del-{nb_path.name}", type="tertiary"):
                                try:
                                    nb_mod.delete_notebook(nb_path)
                                except (ValueError, OSError) as exc:
                                    st.error(str(exc))
                                else:
                                    st.rerun()

                st.divider()
                upload = st.file_uploader(
                    "Open an existing notebook (.evdsnb.json)",
                    type=["json"],
                    key="nb-import-upload",
                    help="Choose a notebook file saved or exported earlier; it opens immediately.",
                )
                if upload is not None and st.session_state.get("nb_last_upload") != upload.file_id:
                    st.session_state["nb_last_upload"] = upload.file_id
                    try:
                        loaded = nb_mod.deserialize_notebook(upload.getvalue().decode("utf-8"))
                    except (ValueError, UnicodeDecodeError) as exc:
                        st.error(f"Could not open `{upload.name}`: {exc}")
                    else:
                        st.session_state["nb_pending_load"] = loaded
                        st.rerun()

            with st.popover("Export", icon=":material/download:", type="tertiary"):
                slug = nb_mod.safe_var_name(doc.name, "evdschat_notebook")
                st.download_button(
                    "Jupyter notebook (.ipynb)",
                    data=lambda: nb_mod.export_ipynb(
                        doc, outputs, start=start, end=end, saved_indicators=saved_map,
                    ).encode("utf-8"),
                    file_name=f"{slug}.ipynb",
                    mime="application/x-ipynb+json",
                    icon=":material/code:",
                    key="nb-export-ipynb",
                    width="stretch",
                )
                st.download_button(
                    "Markdown report (.md)",
                    data=lambda: nb_mod.export_markdown(doc, outputs, start=start, end=end).encode("utf-8"),
                    file_name=f"{slug}.md",
                    mime="text/markdown",
                    icon=":material/markdown:",
                    key="nb-export-md",
                    width="stretch",
                )
                st.download_button(
                    "Notebook JSON (.evdsnb.json)",
                    data=lambda: nb_mod.serialize_notebook(doc).encode("utf-8"),
                    file_name=f"{slug}{nb_mod.NOTEBOOK_SUFFIX}",
                    mime="application/json",
                    icon=":material/data_object:",
                    key="nb-export-json",
                    width="stretch",
                )

            if st.button(
                "",
                icon=":material/clear_all:",
                type="tertiary",
                key="nb-clear-outputs",
                help="Clear all cell outputs",
            ):
                outputs.clear()
                st.session_state["nb_exec_counter"] = 0
                st.rerun()

        st.caption(
            f"{len(doc.cells)} cell{'s' if len(doc.cells) != 1 else ''} · "
            "Add sequential Question, Formula, Note, or Saved indicator cells. "
            "Later Formula cells can reference variables exported by earlier cells."
        )
    return start, end, run_all_clicked


def _render_cell(
    doc: nb_mod.Notebook,
    outputs: dict[str, nb_mod.CellOutput],
    index: int,
    *,
    start: date,
    end: date,
    setup: config.Status | None,
    open_setup: Callable[[], None] | None,
    saved_map: dict[str, Indicator],
) -> None:
    cell = doc.cells[index]
    _seed_cell_widgets(cell)
    out = outputs.get(cell.id)
    badge_label, badge_icon, badge_color = _CELL_BADGE[cell.kind]
    exec_label = f"In [{out.execution_count}]" if out and out.execution_count else "In [ ]"
    editing_notes: set[str] = st.session_state.setdefault("nb_editing_notes", set())

    with st.container(border=True, key=f"nb-cell-{cell.id}"):
        # Header bar
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.caption(f"`{exec_label}`", width="content")
            st.badge(badge_label, icon=badge_icon, color=badge_color)
            if cell.kind != "markdown":
                st.text_input(
                    f"Cell {index + 1} variable name",
                    key=f"nb_cell_title_{cell.id}",
                    max_chars=60,
                    label_visibility="collapsed",
                    placeholder=f"cell_{index + 1}",
                    width=180,
                )
            st.space("stretch")

            run_clicked = False
            if cell.kind == "markdown":
                is_editing = cell.id in editing_notes
                if st.button(
                    "Render" if is_editing else "Edit",
                    icon=":material/visibility:" if is_editing else ":material/edit:",
                    type="tertiary",
                    key=f"nb-toggle-md-{cell.id}",
                ):
                    _sync_widget_values_to_notebook(doc)
                    if is_editing:
                        editing_notes.discard(cell.id)
                    else:
                        editing_notes.add(cell.id)
                    st.rerun()
            else:
                run_clicked = st.button(
                    "Run",
                    icon=":material/play_arrow:",
                    type="secondary",
                    key=f"nb-run-{cell.id}",
                )

            menu_items = []
            if index > 0:
                menu_items.append("Move up")
            if index < len(doc.cells) - 1:
                menu_items.append("Move down")
            menu_items.append("Duplicate")
            if cell.kind == "question" and out is not None and out.calculation is not None:
                menu_items.append("Convert to Formula cell")
            menu_items.extend(["Insert Question below", "Insert Formula below", "Insert Note below", "Delete"])
            action = st.menu_button(
                "",
                menu_items,
                icon=":material/more_vert:",
                type="tertiary",
                key=f"nb-menu-{cell.id}",
                help="Cell actions",
            )

        if action == "Move up":
            _sync_widget_values_to_notebook(doc)
            _move_cell(cell.id, -1)
            st.rerun()
        elif action == "Move down":
            _sync_widget_values_to_notebook(doc)
            _move_cell(cell.id, 1)
            st.rerun()
        elif action == "Duplicate":
            _duplicate_cell(cell.id)
            st.rerun()
        elif action == "Convert to Formula cell":
            _sync_widget_values_to_notebook(doc)
            _convert_question_to_formula(cell.id)
            st.rerun()
        elif action == "Insert Question below":
            _sync_widget_values_to_notebook(doc)
            _add_cell("question", insert_at=index + 1)
            st.rerun()
        elif action == "Insert Formula below":
            _sync_widget_values_to_notebook(doc)
            _add_cell("formula", insert_at=index + 1)
            st.rerun()
        elif action == "Insert Note below":
            _sync_widget_values_to_notebook(doc)
            _add_cell("markdown", insert_at=index + 1)
            st.rerun()
        elif action == "Delete":
            _delete_cell(cell.id)
            st.rerun()

        # Cell editor body
        if cell.kind == "markdown":
            if cell.id in editing_notes:
                st.text_area(
                    f"Markdown note cell {index + 1}",
                    key=f"nb_cell_content_{cell.id}",
                    height=120,
                    max_chars=8000,
                    label_visibility="collapsed",
                    placeholder="Write Markdown commentary, headings, or takeaways…",
                )
            else:
                text = cell.content.strip()
                if text:
                    st.markdown(text)
                else:
                    st.caption("_Empty note — click **Edit** to write commentary._")
            return

        if cell.kind == "question":
            st.text_area(
                f"Question cell {index + 1}",
                key=f"nb_cell_content_{cell.id}",
                height=78,
                max_chars=2000,
                label_visibility="collapsed",
                placeholder="Ask about the Turkish economy — e.g. annual CPI inflation, real policy rate, or seasonally adjusted IP…",
            )

        elif cell.kind == "formula":
            up_series, up_units, _ = nb_mod.upstream_context(doc.cells, outputs, index)
            if up_series:
                pill_key = f"nb_insert_var_{cell.id}"
                with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                    st.caption("From earlier cells:", width="content")
                    st.pills(
                        f"Insert earlier cell variable into cell {index + 1}",
                        list(up_series),
                        key=pill_key,
                        on_change=_insert_var_into_formula,
                        args=(cell.id, pill_key),
                        format_func=lambda var, u=up_units: f"+ {var} ({u.get(var, 'series')})",
                        label_visibility="collapsed",
                    )

            fn_pill_key = f"nb_insert_fn_{cell.id}"
            st.pills(
                f"Insert formula function into cell {index + 1}",
                list(PLAYGROUND_FUNCTIONS),
                key=fn_pill_key,
                on_change=_insert_fn_into_formula,
                args=(cell.id, fn_pill_key),
                format_func=lambda label: f"+ {label}",
                label_visibility="collapsed",
            )

            st.text_area(
                f"Formula cell {index + 1}",
                key=f"nb_cell_content_{cell.id}",
                height=125,
                max_chars=4000,
                label_visibility="collapsed",
                placeholder='# Write EVDS formulas or reuse earlier cell variables\nx = series("TP.KKO2.IS.TOP")',
            )
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                st.selectbox(
                    f"Target frequency for cell {index + 1}",
                    _FREQ_OPTIONS,
                    key=f"nb_cell_freq_{cell.id}",
                    label_visibility="collapsed",
                    width=195,
                )
                st.toggle(
                    "Scale EVDS units",
                    key=f"nb_cell_scale_{cell.id}",
                )
                st.space("stretch")
                with st.popover("Snippets", icon=":material/bolt:", type="tertiary"):
                    st.caption("Load a ready EVDS formula snippet into this cell:")
                    ex_pill_key = f"nb_example_{cell.id}"
                    st.pills(
                        f"Starter snippets for cell {index + 1}",
                        list(PLAYGROUND_EXAMPLES),
                        key=ex_pill_key,
                        on_change=_apply_example_to_formula,
                        args=(cell.id, ex_pill_key),
                        label_visibility="collapsed",
                    )
                with st.popover("Functions", icon=":material/menu_book:", type="tertiary"):
                    st.dataframe(
                        pd.DataFrame(
                            {"Function": sig, "Description": desc, "Example": ex}
                            for sig, desc, ex in PLAYGROUND_FUNCTIONS.values()
                        ),
                        hide_index=True,
                        width="stretch",
                        alt="Available EVDS formula functions and examples",
                    )

        elif cell.kind == "saved":
            saved_names = list(saved_map)
            if not saved_names:
                st.info(
                    "No saved indicators yet. Save an indicator from the Search page first, then embed it here.",
                    icon=":material/bookmark_border:",
                )
            else:
                current_choice = st.session_state.get(f"nb_cell_content_{cell.id}", "")
                if current_choice not in saved_names:
                    st.session_state[f"nb_cell_content_{cell.id}"] = saved_names[0]
                    cell.content = saved_names[0]
                st.selectbox(
                    f"Saved indicator for cell {index + 1}",
                    saved_names,
                    key=f"nb_cell_content_{cell.id}",
                    label_visibility="collapsed",
                )
                # Load latest cached run on disk automatically if not yet executed in session
                if out is None:
                    chosen = saved_map.get(st.session_state[f"nb_cell_content_{cell.id}"])
                    if chosen is not None and chosen.plan is not None:
                        cached = saved.latest_run(chosen, RUNS_PATH, db_path=INDICATORS_PATH)
                        if cached is not None:
                            exp_vars, exp_units, exp_freq = nb_mod.extract_exports(
                                cell, index, calculation=cached,
                            )
                            out = nb_mod.CellOutput(
                                kind="saved",
                                status="ok",
                                calculation=cached,
                                exported_vars=exp_vars,
                                exported_units=exp_units,
                                exported_frequency=exp_freq,
                                ran_at=cached.retrieved_at,
                                execution_count=0,
                            )
                            outputs[cell.id] = out

        # Execute cell if Run was clicked
        if run_clicked:
            _sync_widget_values_to_notebook(doc)
            _execute_single_cell(
                doc, outputs, index, start=start, end=end, setup=setup, saved_map=saved_map,
            )
            st.rerun()

        # Render cell output
        if out is None:
            return
        if out.status == "error":
            st.error(out.message)
            if cell.kind == "question" and open_setup is not None and setup is not None and not setup.ready:
                if st.button("Open setup & AI settings", icon=":material/tune:", key=f"nb-setup-{cell.id}"):
                    open_setup()
        elif out.status == "needs_data":
            st.info(out.message, title="More data or clarification needed", icon=":material/help:")
        elif out.calc_result is not None:
            _render_calc_result_output(cell, out)
        elif out.calculation is not None:
            _render_calculation_output(
                cell, out, doc=doc, outputs=outputs, index=index, start=start, end=end,
            )


def render_notebook_panel(
    *,
    setup: config.Status | None = None,
    open_setup: Callable[[], None] | None = None,
) -> None:
    """Render the full Jupyter-style sequential research notebook page."""
    _apply_pending_notebook_load()
    doc, outputs = _ensure_notebook_state()
    try:
        saved_list = load_indicators(INDICATORS_PATH)
    except (ValueError, OSError, sqlite3.Error):
        saved_list = []
    saved_map = {item.name: item for item in saved_list}

    start, end, run_all_clicked = _render_toolbar(doc, outputs, saved_map, setup=setup)

    if run_all_clicked:
        _sync_widget_values_to_notebook(doc)
        for idx in range(len(doc.cells)):
            _execute_single_cell(
                doc, outputs, idx, start=start, end=end, setup=setup, saved_map=saved_map,
            )
        st.rerun()

    if not doc.cells:
        with st.container(border=True):
            st.caption("This notebook is empty. Add a Question, Formula, Note, or Saved indicator cell below.")
    else:
        for idx in range(len(doc.cells)):
            _render_cell(
                doc,
                outputs,
                idx,
                start=start,
                end=end,
                setup=setup,
                open_setup=open_setup,
                saved_map=saved_map,
            )

    # Bottom Jupyter-style "+ Add cell" bar
    with st.container(horizontal=True, horizontal_alignment="center", gap="small", key="nb-add-bar"):
        st.button(
            "+ Question",
            icon=":material/auto_awesome:",
            type="secondary",
            key="nb-add-question",
            on_click=_add_cell,
            args=("question",),
            help="Add an AI natural-language question cell.",
        )
        st.button(
            "+ Formula",
            icon=":material/code:",
            type="secondary",
            key="nb-add-formula",
            on_click=_add_cell,
            args=("formula",),
            help="Add a zero-AI EVDS formula cell (can reuse variables from earlier cells).",
        )
        st.button(
            "+ Note",
            icon=":material/notes:",
            type="secondary",
            key="nb-add-markdown",
            on_click=_add_cell,
            args=("markdown",),
            help="Add a Markdown commentary cell.",
        )
        st.button(
            "+ Saved indicator",
            icon=":material/bookmark:",
            type="secondary",
            key="nb-add-saved",
            on_click=_add_cell,
            args=("saved",),
            kwargs={"saved_default": saved_list[0].name if saved_list else ""},
            help="Embed a saved indicator from your library.",
        )
