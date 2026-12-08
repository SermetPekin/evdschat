import ast
import sqlite3
import json
import re
from collections.abc import Callable
from datetime import date
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pandas as pd
import streamlit as st

from evdschat import ai, config, dsl, paths, report, saved, seasonal, stats
from evdschat.charts import line_chart
from evdschat.compare import compare
from evdschat.calculation import CalculationResult, calculate_indicator, source_unit, validate_calculation
from evdschat.discovery import DiscoveryResult
from evdschat.evds_mcp import MCPError, connect as connect_tcmb
from evdschat.indicators import (
    Indicator,
    delete_indicator,
    evaluate_formula,
    export_indicators,
    import_indicators,
    list_pinned_names,
    load_indicators,
    output_series,
    save_indicator,
    set_indicator_pinned,
    set_latest_run_dir,
    update_indicator,
    uses_seasonal,
    validate_formula,
)
from evdschat.workflow import Conversation, run_followup, run_indicator_request


INDICATORS_PATH = paths.data_dir() / "indicators.sqlite3"
RUNS_PATH = paths.data_dir() / "indicator_runs"
AUTO_DISCOVERY_DEFAULT = True
AUTO_DOWNLOAD_DEFAULT = True
DEFAULT_START = date(2010, 1, 1)
EXAMPLES = {
    "Annual inflation": "Annual consumer price inflation",
    "Policy rate vs CPI": "Compare the CBRT 1-week repo policy rate and annual CPI inflation on one chart",
    "Seasonally adjusted IP": "Get monthly industrial production index and seasonally adjust it with TRAMO/SEATS",
    "USD/TRY & EUR/TRY": "Plot monthly USD/TRY and EUR/TRY selling rates together",
    "Current account / GDP": "Current account balance as a percentage of GDP",
}


FOLLOWUPS = {
    "In USD": "Show it in US dollars, converting TRY amounts with the matching period USD/TRY rate.",
    "Quarterly": "Make it quarterly.",
    "Inflation-adjusted": "Adjust it for inflation with the general CPI index (real values).",
    "Seasonally adjusted": "Seasonally adjust it (TRAMO/SEATS) and show the seasonally adjusted series.",
    "Year-on-year change": "Show the year-on-year percentage change instead of levels.",
    "Last 5 years": "Limit it to the last five complete years.",
}

PLAYGROUND_EXAMPLES: dict[str, tuple[str, str]] = {
    "KKO (raw vs SA)": (
        '# Manufacturing capacity utilization — raw vs seasonally adjusted\n'
        'raw    = series("TP.KKO2.IS.TOP")\n'
        'kko_sa = sa(raw)',
        "Auto (finest common)",
    ),
    "Tourism YoY": (
        '# Germany & France quarterly tourist arrivals (YoY % = 4 quarters)\n'
        '_de = series("TP.TURIZMYZSY.GK378331476")\n'
        '_fr = series("TP.TURIZMYZSY.GK378331474")\n'
        'germany_yoy = pct_change(_de, 4)\n'
        'france_yoy  = pct_change(_fr, 4)',
        "Auto (finest common)",
    ),
    "KKO spread": (
        '# Investment goods minus consumer goods capacity utilization (monthly)\n'
        'spread = series("TP.KKO2.IS.INVE") - series("TP.KKO2.IS.CONS")',
        "Auto (finest common)",
    ),
    "Annual sum vs mean": (
        '# Downsampling to annual requires explicit agg=\n'
        'tourists_annual = series("TP.TURIZMYZSY.GK378331476", agg="sum")\n'
        'kko_annual      = series("TP.KKO2.IS.TOP", agg="mean")',
        "annual",
    ),
}


def _start_followup() -> None:
    text = st.session_state.get("followup_text", "").strip()
    if text:
        st.session_state["followup_request"] = text
        st.session_state["followup_text"] = ""


def _use_followup() -> None:
    choice = st.session_state.get("followup_choice")
    if choice:
        st.session_state["followup_request"] = FOLLOWUPS[choice]
        st.session_state["followup_choice"] = None


def _followup_box(conversation: Conversation) -> None:
    """Refine the current answer in place; keeps its verified sources unless new ones are needed."""
    with st.container(key="followup", border=True):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.markdown(":material/auto_awesome: **Refine this result**")
            if len(conversation.questions) > 1:
                st.caption(
                    " · " + " → ".join(
                        question if len(question) <= 50 else question[:47] + "…" for question in conversation.questions
                    )
                )
        with st.form("followup_form", border=False):
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                st.text_input(
                    "Ask a follow-up", key="followup_text", max_chars=500, label_visibility="collapsed",
                    placeholder="Refine this result — e.g. in USD, quarterly, since 2015, real terms…",
                )
                st.form_submit_button("Refine", icon=":material/subdirectory_arrow_right:", on_click=_start_followup)
        st.pills(
            "Suggested follow-ups", list(FOLLOWUPS), key="followup_choice", on_change=_use_followup,
            label_visibility="collapsed",
        )
        notice = st.session_state.get("followup_notice")
        if isinstance(notice, ai.IndicatorNeedsData):
            st.info(notice.message, title="That refinement needs more", icon=":material/help:")


def _source_catalog(discovery: DiscoveryResult | None) -> dict[str, str]:
    catalog: dict[str, str] = {}
    if discovery is not None:
        catalog.update({item.code: item.catalog_description() for item in discovery.series})
    return catalog


def _flag(name: str) -> None:
    st.session_state[name] = True


def _start_search() -> None:
    st.session_state["search_submitted"] = True
    st.session_state["has_searched"] = True


def _use_example() -> None:
    choice = st.session_state.get("example_choice")
    if choice:
        st.session_state["indicator_request"] = EXAMPLES[choice]
        st.session_state["example_choice"] = None
        _start_search()


def _format(value: float) -> str:
    return f"{value:,.2f}"


def _format_delta(diff: float) -> str | int:
    if diff == 0:
        return 0
    return f"{diff:+,.2f}"


def _period_format(frequency: str | None) -> str:
    if frequency == "annual":
        return "YYYY"
    if frequency == "monthly":
        return "YYYY-MM"
    return "YYYY-MM-DD"


def _set_date_preset(years: int | None = None, since_year: int | None = None) -> None:
    today = date.today()
    if years is not None:
        st.session_state["start_date"] = date(max(1900, today.year - years), today.month, 1)
    elif since_year is not None:
        st.session_state["start_date"] = date(since_year, 1, 1)
    st.session_state["end_date"] = today


def _period_label(period: pd.Timestamp, frequency: str | None) -> str:
    if frequency == "annual":
        return f"{period:%Y}"
    if frequency == "quarterly":
        return f"{period.year} Q{period.quarter}"
    return f"{period:%b %Y}"


def _show_preview(
    indicator: Indicator, data: pd.DataFrame, key: str, approve: Callable[[bool], None] | None = None,
    *, framed: bool = True,
) -> bool:
    try:
        values, warnings = evaluate_formula(indicator.formula, data)
    except ValueError as exc:
        st.error(f"Calculation failed: {exc}")
        return False
    return _result_card(indicator, values, warnings, key, approve=approve, framed=framed)


def _show_calculation(
    result: CalculationResult, key: str, approve: Callable[[bool], None] | None = None, *, framed: bool = True,
) -> bool:
    if result.indicator.plan is None:
        st.error("This calculation has no verified source plan.")
        return False
    return _result_card(
        result.indicator, result.values, result.warnings, key, approve=approve, calculation=result, framed=framed,
    )


def _source_archive(result: CalculationResult) -> bytes:
    archive = BytesIO()
    with ZipFile(archive, "w") as bundle:
        for code, frame in result.raw.items():
            bundle.writestr(f"{code}.csv", frame.to_csv(index=False).encode("utf-8-sig"))
        if result.directory is not None:
            bundle.write(result.directory / "definition.json", arcname="definition.json")
            research = result.directory / "research.json"
            if research.exists():
                bundle.write(research, arcname="research.json")
    return archive.getvalue()


def _downloads(result: CalculationResult, key: str) -> None:
    """Files are generated only when clicked (callables), so reruns with many cards stay fast."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", result.indicator.name).strip("-").lower()[:60] or "indicator"
    st.download_button(
        "Methodology report", lambda: report.html_report(result).encode("utf-8"), icon=":material/description:",
        file_name=f"{slug}-report.html", mime="text/html", key=f"{key}-report", width="stretch", type="primary",
        help="One printable page: result, formula, sources, assumptions and checks. Print it to PDF from your browser.",
    )
    st.download_button(
        "Excel workbook", lambda: report.workbook(result), icon=":material/table_view:",
        file_name=f"{slug}.xlsx", key=f"{key}-xlsx", width="stretch",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    st.download_button(
        "Python script (.py)", lambda: report.python_script(result).encode("utf-8"), icon=":material/code:",
        file_name=f"{slug}.py", mime="text/x-python", key=f"{key}-py", width="stretch",
        help="Standalone deterministic Python script to refresh this indicator from EVDS without AI.",
    )
    st.download_button(
        "Jupyter notebook (.ipynb)", lambda: report.notebook(result).encode("utf-8"), icon=":material/terminal:",
        file_name=f"{slug}.ipynb", mime="application/x-ipynb+json", key=f"{key}-ipynb", width="stretch",
        help="Reproducible Jupyter notebook to refresh, summarize and plot this indicator locally.",
    )
    st.download_button(
        "Methodology (Markdown)", lambda: report.markdown(result).encode("utf-8"), icon=":material/markdown:",
        file_name=f"{slug}-methodology.md", mime="text/markdown", key=f"{key}-md", width="stretch",
    )
    st.download_button(
        "Indicator CSV",
        lambda: (
            result.output_frame().to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8-sig")
            if result.is_multi_series
            else result.values.to_csv(date_format="%Y-%m-%d").encode("utf-8-sig")
        ),
        icon=":material/download:", file_name="indicator.csv", mime="text/csv",
        key=f"{key}-values", width="stretch",
    )
    st.download_button(
        "Aligned inputs CSV",
        lambda: result.aligned.to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8-sig"),
        icon=":material/download:", file_name="aligned_inputs.csv", mime="text/csv",
        key=f"{key}-aligned", width="stretch",
    )
    st.download_button(
        "Source observations ZIP", lambda: _source_archive(result), icon=":material/folder_zip:",
        file_name="source_observations.zip", mime="application/zip", key=f"{key}-sources", width="stretch",
    )


def _unadjusted_overlay(indicator: Indicator, calculation: CalculationResult | None, frequency: str | None) -> pd.Series | None:
    """For top-level sa(expr) or trend(expr) indicators, evaluate the unadjusted inner expression for comparison."""
    if calculation is None or indicator.plan is None or frequency not in seasonal.FREQUENCIES:
        return None
    codes = {source.code for source in indicator.plan.inputs}
    try:
        tree = validate_formula(indicator.formula, codes)
    except ValueError:
        return None
    if not (isinstance(tree.body, ast.Call) and isinstance(tree.body.func, ast.Name) and tree.body.func.id in {"sa", "trend"}):
        return None
    inner_formula = ast.unparse(tree.body.args[0])
    try:
        raw_values, _ = evaluate_formula(inner_formula, calculation.aligned, frequency=frequency)
    except ValueError:
        return None
    if calculation.start is not None and calculation.end is not None:
        raw_values = raw_values.loc[
            (raw_values.index.date >= calculation.start) & (raw_values.index.date <= calculation.end)
        ]
    return raw_values if not raw_values.dropna().empty else None


def _result_card(
    indicator: Indicator, values: pd.Series, warnings: list[str], key: str, *,
    approve: Callable[[bool], None] | None = None, calculation: CalculationResult | None = None,
    framed: bool = True,
) -> bool:
    """One answer: headline number, chart, actions, and the evidence behind it in tabs.

    framed=False drops the card border and title, for use inside an expander that already names it.
    """
    plan = indicator.plan
    frequency = plan.frequency if plan is not None else None
    is_multi = calculation is not None and calculation.is_multi_series
    outputs = output_series(indicator)
    observed = values.dropna()
    ready = (
        any(not series.dropna().empty for series in calculation.output_series_map().values())
        if is_multi and calculation is not None
        else not observed.empty
    )
    with st.container(border=framed, key=f"card-{key}"):
        if framed:
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                st.subheader(indicator.name, anchor=False, width="content")
                st.space("stretch")
                if approve is not None:
                    approve(ready)
                if calculation is not None:
                    st.button(
                        "Open in playground",
                        icon=":material/code:",
                        type="tertiary",
                        key=f"send-playground-{key}",
                        on_click=_send_to_playground,
                        args=(indicator,),
                        help="Copy this formula into the free Formula Playground to tweak or combine with other EVDS tickers.",
                    )
                    with st.popover("Download", icon=":material/download:"):
                        _downloads(calculation, key)
        with st.container(horizontal=True, gap="small"):
            if frequency:
                st.badge(frequency.capitalize(), icon=":material/calendar_month:", color="gray")
            if is_multi:
                st.badge(f"{len(outputs)} series", icon=":material/stacked_line_chart:", color="gray")
                unit_summary = " · ".join(dict.fromkeys(item.unit for item in outputs))
                st.badge(unit_summary, icon=":material/straighten:", color="gray")
            else:
                st.badge(indicator.unit, icon=":material/straighten:", color="gray")
            if calculation is not None:
                st.badge("Calculated locally from EVDS", icon=":material/verified:", color="green")
                if calculation.start and calculation.end:
                    st.badge(f"{calculation.start:%b %Y} – {calculation.end:%b %Y}", color="gray")
            available_codes = {source.code for source in plan.inputs} if plan is not None else set()
            try:
                is_seasonal_formula = any(uses_seasonal(item.formula, available_codes) for item in outputs)
            except ValueError:
                is_seasonal_formula = False
            if is_seasonal_formula:
                st.badge("Seasonally adjusted (TRAMO/SEATS)", icon=":material/waterfall_chart:", color="blue")
            if warnings:
                st.badge(
                    f"{len(warnings)} note{'s' if len(warnings) > 1 else ''} · see Checks",
                    icon=":material/info:", color="orange",
                )
        raw_overlay: pd.Series | None = None
        if not ready:
            st.error("This formula has no available results in the loaded range.")
        elif is_multi and calculation is not None:
            series_map = calculation.output_series_map()
            units_map = calculation.output_units()
            with st.grid(min(len(outputs), 3), gap="small"):
                for item in outputs:
                    item_obs = series_map[item.label].dropna()
                    if item_obs.empty:
                        st.metric(item.label, "—", border=True, height="stretch", help=f"No values ({item.unit}).")
                        continue
                    item_latest = item_obs.iloc[-1]
                    item_prev = item_obs.iloc[-2] if len(item_obs) > 1 else None
                    st.metric(
                        f"{item.label} · {_period_label(item_obs.index[-1], frequency)}",
                        _format(item_latest),
                        delta=_format_delta(item_latest - item_prev) if item_prev is not None else None,
                        delta_color="off",
                        delta_description=f"{item.unit} · vs {_period_label(item_obs.index[-2], frequency)}" if item_prev is not None else item.unit,
                        border=True, height="stretch",
                        help=(
                            f"Range: {_format(item_obs.min())} – {_format(item_obs.max())} {item.unit} · "
                            f"{len(item_obs)} of {len(series_map[item.label])} periods."
                        ),
                    )
            line_chart(
                calculation.output_frame(), units_map, height=350,
                alt=f"{indicator.name}: {', '.join(item.label for item in outputs)}",
            )
        else:
            latest = observed.iloc[-1]
            previous = observed.iloc[-2] if len(observed) > 1 else None
            low_period = _period_label(observed.idxmin(), frequency)
            high_period = _period_label(observed.idxmax(), frequency)
            span_label = f"{_period_label(observed.index[0], frequency)} – {_period_label(observed.index[-1], frequency)}"
            with st.grid(3, gap="small"):
                st.metric(
                    f"Latest · {_period_label(observed.index[-1], frequency)}",
                    _format(latest),
                    delta=_format_delta(latest - previous) if previous is not None else None,
                    delta_color="off",
                    delta_description=f"vs {_period_label(observed.index[-2], frequency)}" if previous is not None else None,
                    border=True, height="stretch",
                    help=f"Latest observed value ({indicator.unit}). Change versus the previous available period.",
                )
                st.metric(
                    "Range (low – high)",
                    f"{_format(observed.min())} – {_format(observed.max())}",
                    border=True, height="stretch",
                    help=f"Low in {low_period} · High in {high_period} ({indicator.unit}).",
                )
                st.metric(
                    "Periods with results",
                    f"{len(observed)} of {len(values)}",
                    border=True, height="stretch",
                    help=f"Observed span: {span_label}. Missing input periods are never filled.",
                )
            raw_overlay = _unadjusted_overlay(indicator, calculation, frequency)
            show_raw = False
            if raw_overlay is not None:
                show_raw = st.toggle(
                    "Show unadjusted (raw) series on chart", value=True, key=f"overlay-raw-{key}",
                )
            if show_raw and raw_overlay is not None:
                chart_frame = pd.concat(
                    {indicator.name: values, "Unadjusted (raw)": raw_overlay}, axis=1, sort=True,
                ).reset_index()
                line_chart(
                    chart_frame,
                    {indicator.name: indicator.unit, "Unadjusted (raw)": indicator.unit},
                    muted={"Unadjusted (raw)"},
                    alt=f"{indicator.name} compared with unadjusted raw values: latest {_format(latest)} "
                        f"{indicator.unit} in {_period_label(observed.index[-1], frequency)}",
                )
            else:
                line_chart(
                    values.rename(indicator.name).reset_index(), {indicator.name: indicator.unit},
                    alt=f"{indicator.name}: latest {_format(latest)} {indicator.unit} "
                        f"in {_period_label(observed.index[-1], frequency)}",
                )
        if not framed and (approve is not None or calculation is not None):
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                if approve is not None:
                    approve(ready)
                if calculation is not None:
                    st.button(
                        "Open in playground",
                        icon=":material/code:",
                        type="tertiary",
                        key=f"send-playground-{key}",
                        on_click=_send_to_playground,
                        args=(indicator,),
                        help="Copy this formula into the free Formula Playground to tweak or combine with other EVDS tickers.",
                    )
                    with st.popover("Download", icon=":material/download:"):
                        _downloads(calculation, key)
        tabs = ["How it's calculated", "Stats", "Sources", "Checks", "Data"]
        research = calculation.directory / "research.json" if calculation and calculation.directory else None
        if research is not None and research.exists():
            tabs.append("Evidence")
        if frequency in seasonal.FREQUENCIES and ready and not is_multi:
            tabs.append("Seasonality")
        panes = dict(zip(tabs, st.tabs(tabs, key=f"tabs-{key}")))
        with panes["How it's calculated"]:
            if is_multi:
                for item in outputs:
                    st.markdown(f"**{item.label}** :gray-badge[{item.unit}]")
                    st.code(item.formula, language=None, wrap_lines=True)
            else:
                st.code(indicator.formula, language=None, wrap_lines=True)
            st.markdown(indicator.description)
            if plan is not None and plan.assumptions:
                st.markdown("**Assumptions**\n" + "\n".join(f"- {item}" for item in plan.assumptions))
            st.caption("Dates label period starts, not release dates. Missing inputs are never filled.")
        with panes["Stats"]:
            _stats_pane(indicator, values, frequency, calculation=calculation)
        with panes["Sources"]:
            if plan is None:
                st.caption("Uses locally loaded EVDS observations.")
            else:
                st.dataframe(
                    pd.DataFrame({
                        "Code": source.code, "Name": source.name, "Native frequency": source.frequency,
                        "Source unit": source.unit, "Canonical unit": source_unit(source)[2],
                        "Scaling factor": source_unit(source)[0], "Aggregation": source.aggregation,
                    } for source in plan.inputs),
                    hide_index=True, width="stretch",
                    column_config={
                        "Code": st.column_config.TextColumn("Code", width="small"),
                        "Scaling factor": st.column_config.NumberColumn("Scale", format="compact", width="small"),
                    },
                    alt="Source series used in this calculation",
                )
        with panes["Checks"]:
            for warning in warnings:
                st.warning(warning, icon=":material/info:")
            if plan is not None and plan.checks:
                st.markdown("\n".join(f"- {check}" for check in plan.checks))
            if not warnings and not (plan is not None and plan.checks):
                st.caption(":material/check_circle: No warnings. Every result period has complete inputs.")
            if calculation is not None:
                st.caption(f"Retrieved {calculation.retrieved_at}")
        with panes["Data"]:
            if is_multi and calculation is not None:
                units_map = calculation.output_units()
                st.dataframe(
                    calculation.output_frame(), hide_index=True, width="stretch",
                    column_config={
                        "period": st.column_config.DateColumn("Period", format=_period_format(frequency)),
                        **{
                            label: st.column_config.NumberColumn(f"{label} ({unit})", format="localized")
                            for label, unit in units_map.items()
                        },
                    },
                    alt=f"Calculated series values of {indicator.name}",
                )
            elif ready and raw_overlay is not None:
                table_frame = pd.concat(
                    {"value": values, "unadjusted": raw_overlay}, axis=1, sort=True,
                ).reset_index()
                st.dataframe(
                    table_frame, hide_index=True, width="stretch",
                    column_config={
                        "period": st.column_config.DateColumn("Period", format=_period_format(frequency)),
                        "value": st.column_config.NumberColumn(f"Adjusted ({indicator.unit})", format="localized"),
                        "unadjusted": st.column_config.NumberColumn(f"Unadjusted ({indicator.unit})", format="localized"),
                    },
                    alt=f"Adjusted and unadjusted values of {indicator.name}",
                )
            else:
                st.dataframe(
                    values.rename("value").reset_index(), hide_index=True, width="stretch",
                    column_config={
                        "period": st.column_config.DateColumn("Period", format=_period_format(frequency)),
                        "value": st.column_config.NumberColumn(f"Value ({indicator.unit})", format="localized"),
                    },
                    alt=f"Calculated values of {indicator.name}",
                )
        if "Evidence" in panes and research is not None:
            with panes["Evidence"]:
                st.caption("Source metadata and the discovery rationale the model used.")
                st.json(json.loads(research.read_text(encoding="utf-8")), expanded=1)
        if "Seasonality" in panes and frequency is not None:
            with panes["Seasonality"]:
                _seasonality_pane(indicator, values, frequency, key, calculation=calculation, already_adjusted=is_seasonal_formula)
    return ready


def _stats_pane(
    indicator: Indicator, values: pd.Series, frequency: str | None, *, calculation: CalculationResult | None = None,
) -> None:
    """Deterministic momentum, YoY, acceleration and distribution stats (computed locally, zero LLM)."""
    items = (
        [(item.label, calculation.output_series_map()[item.label], item.unit) for item in output_series(indicator)]
        if calculation is not None and calculation.is_multi_series
        else [(indicator.name, values, indicator.unit)]
    )
    rendered = False
    for label, series, unit in items:
        summary = stats.summarize_stats(series, frequency, unit)
        if summary is None:
            continue
        rendered = True
        if len(items) > 1:
            st.markdown(f"**{label}** :gray-badge[{unit}]")
        cards: list[tuple[str, str, str | None]] = []
        if summary.yoy_pct is not None:
            cards.append(("Year-on-year", f"{summary.yoy_pct:+.2f}%", f"{summary.yoy_change:+,.2f} {unit}"))
        elif summary.yoy_change is not None:
            delta_unit = "pp" if unit.strip() == "%" else unit
            cards.append(("Year-on-year", f"{summary.yoy_change:+,.2f} {delta_unit}", None))
        if summary.momentum_short_label and summary.momentum_short_saar is not None:
            cards.append((summary.momentum_short_label, f"{summary.momentum_short_saar:+.2f}%", "annualized"))
        if summary.acceleration_label:
            cards.append(("Momentum pace", summary.acceleration_label, f"vs prior window"))
        z_desc = f"z-score {summary.z_score:+.2f}" if summary.z_score is not None else f"{summary.observations} periods"
        cards.append(("Historical rank", f"{summary.percentile:.0f}th pct", z_desc))
        with st.grid(min(len(cards), 4), gap="small"):
            for card_label, card_val, desc in cards:
                st.metric(card_label, card_val, delta=None, delta_description=desc, border=True, height="stretch")
        for bullet in stats.narrative_bullets(summary, unit, frequency):
            st.markdown(f"- {bullet}")
    if not rendered:
        st.caption("No complete observations available for summary statistics.")
    else:
        st.caption("Computed locally on complete calendar periods; missing periods are never interpolated.")


def _seasonality_pane(
    indicator: Indicator, values: pd.Series, frequency: str, key: str, *,
    calculation: CalculationResult | None = None, already_adjusted: bool = False,
) -> None:
    """Decompose this result with demetrapy (JDemetra+) on request; results stay for the session."""
    reason = seasonal.unavailable_reason()
    if reason:
        st.caption(f":material/info: {reason}")
        return
    target_values = values
    source_label: str | None = None
    if already_adjusted and calculation is not None and indicator.plan is not None and len(indicator.plan.inputs) == 1:
        source_code = indicator.plan.inputs[0].code
        if source_code in calculation.aligned.columns and "period" in calculation.aligned.columns:
            raw_series = pd.Series(
                pd.to_numeric(calculation.aligned[source_code], errors="coerce").to_numpy(),
                index=pd.DatetimeIndex(calculation.aligned["period"], name="period"),
                name="value",
            )
            if calculation.start is not None and calculation.end is not None:
                raw_series = raw_series.loc[
                    (raw_series.index.date >= calculation.start) & (raw_series.index.date <= calculation.end)
                ]
            if not raw_series.dropna().empty:
                target_values = raw_series
                source_label = source_code
    if already_adjusted:
        if source_label:
            st.caption(
                f":material/waterfall_chart: The result card above already shows the seasonally adjusted series "
                f"from `demetrapy`. Decompose below inspects the underlying unadjusted source (`{source_label}`)."
            )
        else:
            st.caption(
                ":material/waterfall_chart: This indicator's formula already applies `sa()`/`trend()` via `demetrapy`."
            )
    state_key = f"seasonal-{key}"
    with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
        method = st.segmented_control(
            "Method", list(seasonal.METHODS), default=seasonal.DEFAULT_METHOD, key=f"{state_key}-method",
            format_func=lambda name: seasonal.METHODS[name][0],
        ) or seasonal.DEFAULT_METHOD
        use_tr_calendar = st.toggle(
            "Turkish Bayram calendar", value=True, key=f"{state_key}-tr-cal",
            help="Models Turkish working days, official public holidays, and Ramazan/Kurban Bayramı moving holidays.",
        )
        run = st.button("Decompose", icon=":material/waterfall_chart:", key=f"{state_key}-run",
                        help="Runs JDemetra+ locally through demetrapy; the first run starts Java (a few seconds).")
    stored = st.session_state.get(state_key)
    if run:
        try:
            with st.spinner(f"Running {seasonal.METHODS[method][0]}…"):
                stored = (
                    indicator, method, use_tr_calendar,
                    seasonal.decompose(target_values, frequency, method, turkish_calendar=use_tr_calendar),
                )
        except seasonal.SeasonalError as exc:
            stored = (indicator, method, use_tr_calendar, str(exc))
        st.session_state[state_key] = stored
    if stored is None or len(stored) < 4 or stored[0] != indicator or stored[1] != method or stored[2] != use_tr_calendar:
        st.caption(
            "Split this series into seasonally adjusted, trend, seasonal and irregular components, "
            "with model diagnostics. Use sa(x) or trend(x) in a formula (or the follow-up "
            "**Seasonally adjusted**) to calculate with the adjusted series."
        )
        return
    result = stored[3]
    if isinstance(result, str):
        st.warning(result, icon=":material/info:")
        return
    components = result.components.reset_index()
    with st.container(horizontal=True, gap="small"):
        st.badge(f"{result.method} {result.specification}", icon=":material/tune:", color="gray")
        if result.turkish_calendar:
            st.badge("Turkish Bayram calendar", icon=":material/event:", color="blue")
        if result.arima:
            st.badge(result.arima, color="gray")
        if result.seasonality_detected is not None:
            st.badge(
                "Seasonality present" if result.seasonality_detected else "No significant seasonality",
                icon=":material/check:" if result.seasonality_detected else ":material/remove:",
                color="green" if result.seasonality_detected else "orange",
            )
        if result.residual_seasonality is not None:
            st.badge(
                "Residual seasonality in SA" if result.residual_seasonality else "No residual seasonality",
                icon=":material/close:" if result.residual_seasonality else ":material/check:",
                color="red" if result.residual_seasonality else "green",
            )
    line_chart(
        components.rename(columns={
            "observed": "Observed", "seasonally_adjusted": "Seasonally adjusted", "trend": "Trend",
        }),
        {"Observed": indicator.unit, "Seasonally adjusted": indicator.unit, "Trend": indicator.unit},
        height=300, key=f"{state_key}-main",
        alt=f"{indicator.name}: observed, seasonally adjusted and trend ({result.method})",
    )
    line_chart(
        components.rename(columns={"seasonal": "Seasonal", "irregular": "Irregular"}),
        {"Seasonal": "component", "Irregular": "component"}, height=200, key=f"{state_key}-parts",
        alt=f"{indicator.name}: seasonal and irregular components",
    )
    st.caption(
        "Seasonal and irregular are factors around 1 when a log model is used, otherwise deviations "
        f"in {indicator.unit}. Log transform: {'yes' if result.log_transform else 'no'} · "
        f"Outliers: {result.outliers['total']} (AO {result.outliers['AO']}, LS {result.outliers['LS']}, "
        f"TC {result.outliers['TC']}) · Trading-day regressors: {result.trading_day_regressors} · "
        f"Easter: {'yes' if result.easter else 'no'}"
    )
    for note in result.notes():
        st.caption(f":material/info: {note}")
    st.caption(f":material/event: {seasonal.CALENDAR_NOTE if result.turkish_calendar else seasonal.DEFAULT_CALENDAR_NOTE}")
    with st.container(horizontal=True, gap="small"):
        st.download_button(
            "Components CSV",
            lambda: result.components.to_csv(date_format="%Y-%m-%d").encode("utf-8-sig"),
            file_name="seasonal_components.csv", mime="text/csv", icon=":material/download:",
            type="tertiary", key=f"{state_key}-csv",
        )
        with st.popover("All diagnostics", icon=":material/analytics:", type="tertiary"):
            st.dataframe(
                pd.DataFrame(
                    [(name, str(value)) for name, value in result.diagnostics.items()], columns=["Diagnostic", "Value"],
                ),
                hide_index=True, width="stretch", alt="JDemetra+ diagnostics for this adjustment",
            )


def _search_bar() -> tuple[date, date]:
    st.session_state.setdefault("start_date", DEFAULT_START)
    st.session_state.setdefault("end_date", date.today())
    # Composer: one bordered card holding a growing text area and its actions, like a message box.
    with st.container(key="search_controls"):
        with st.container(key="composer", border=True), st.form("ai_indicator_form", border=False):
            st.text_area(
                "Ask about the economy", key="indicator_request", height="content",
                placeholder="Ask about the economy — e.g. annual CPI inflation, USD/TRY vs EUR/TRY, "
                            "or seasonally adjusted industrial production",
                max_chars=2000, label_visibility="collapsed",
            )
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                st.caption(":material/keyboard_command_key: Ctrl/⌘ + Enter to search")
                st.space("stretch")
                st.form_submit_button(
                    "Search", type="primary", icon=":material/arrow_upward:", on_click=_start_search,
                )
        with st.container(
            key="search_tools", horizontal=True, horizontal_alignment="center",
            vertical_alignment="center", gap="small",
        ):
            st.pills(
                "Try an example", list(EXAMPLES), key="example_choice", on_change=_use_example,
                label_visibility="collapsed", wrap=True,
            )
            start, end = st.session_state["start_date"], st.session_state["end_date"]
            with st.popover(f"{start:%Y} – {end:%Y}", icon=":material/date_range:", type="tertiary",
                            help="Date range for searches and saved indicators"):
                start = st.date_input(
                    "Start date", key="start_date", min_value=date(1900, 1, 1), max_value=date.today(),
                )
                end = st.date_input(
                    "End date", key="end_date", min_value=date(1900, 1, 1), max_value=date.today(),
                )
                with st.container(horizontal=True, gap="small"):
                    st.button("5Y", key="preset-5y", type="tertiary", on_click=_set_date_preset, kwargs={"years": 5})
                    st.button("10Y", key="preset-10y", type="tertiary", on_click=_set_date_preset, kwargs={"years": 10})
                    st.button("2010+", key="preset-2010", type="tertiary", on_click=_set_date_preset, kwargs={"since_year": 2010})
                    st.button("2000+", key="preset-2000", type="tertiary", on_click=_set_date_preset, kwargs={"since_year": 2000})
                st.caption("Only complete calendar periods inside this range are calculated.")
            playground_active = bool(
                st.session_state.get("playground_open") or st.session_state.get("playground-expander")
            )
            st.button(
                "Hide playground" if playground_active else "Formula playground",
                icon=":material/code:",
                type="primary" if playground_active else "secondary",
                key="toggle-playground-hero",
                on_click=_toggle_playground,
                help="Open the free EVDS formula box — write ticker formulas directly with zero AI calls.",
            )
    return start, end


def _error_recovery_actions(exc: Exception, key_prefix: str, open_setup: Callable[[], None] | None) -> None:
    message = str(exc)
    is_tcmb = isinstance(exc, MCPError) or "TCMB" in message
    is_key = any(token in message for token in ("API_KEY", "authentication", "provider", "setup"))
    if not (is_tcmb or is_key or open_setup is not None):
        return
    with st.container(horizontal=True, gap="small"):
        if open_setup is not None:
            if st.button("Open setup & AI settings", icon=":material/tune:", key=f"{key_prefix}-open-setup"):
                open_setup()
        if is_tcmb:
            st.button(
                "Open Formula playground",
                icon=":material/code:",
                key=f"{key_prefix}-open-playground",
                on_click=_open_playground,
                help="Run EVDS ticker formulas directly without TCMB MCP or AI.",
            )
        if is_tcmb and st.button("Connect TCMB now", icon=":material/link:", key=f"{key_prefix}-connect-tcmb"):
            try:
                with st.spinner("Connecting to TCMB (browser sign-in opens if reachable)…"):
                    connect_tcmb()
            except (MCPError, ValueError, RuntimeError, OSError) as connect_exc:
                st.error(f"TCMB sign-in failed: {connect_exc}")
            else:
                st.success("TCMB connected. Try your search again.", icon=":material/check_circle:")
    if is_tcmb:
        st.caption(
            "TCMB MCP is only needed for AI series discovery — Formula playground, Write your own formula, "
            "and Saved indicators work directly with your EVDS API key."
        )


def render_indicator_panel(
    data: pd.DataFrame | None,
    *,
    setup: config.Status | None = None,
    open_setup: Callable[[], None] | None = None,
) -> tuple[date, date]:
    """Google-style search: one box, one answer card, everything else one click away."""
    start, end = _search_bar()
    if st.session_state.get("playground_open") or st.session_state.get("playground-expander"):
        _formula_playground_panel(start, end)
    prompt = st.session_state.get("indicator_request", "")
    ask = st.session_state.pop("search_submitted", False)
    find = st.session_state.pop("find_submitted", False)
    preview = st.session_state.pop("preview_submitted", False)
    # Permissions are granted for this local app: searches use the model and EVDS automatically.
    consent, automatic, download = True, AUTO_DISCOVERY_DEFAULT, AUTO_DOWNLOAD_DEFAULT

    if (ask or find) and setup is not None and not setup.ready:
        st.info(
            "Finish connecting your EVDS key, AI provider key, and TCMB catalog before searching."
            + (
                " Formula playground, Write your own formula, and Saved indicators already work with your EVDS key."
                if setup.evds_key
                else ""
            ),
            title="Setup required", icon=":material/key:",
        )
        if open_setup is not None:
            open_setup()
        ask = False
        find = False

    if find:
        st.session_state.pop("evds_discovery", None)
        try:
            with st.spinner("Looking up EVDS series through the CBRT catalog…"):
                st.session_state["evds_discovery"] = ai.discover_series(prompt, consent=consent)
        except (ai.AIError, MCPError, ValueError, RuntimeError, OSError) as exc:
            st.error(f"Series discovery failed: {exc}")
            _error_recovery_actions(exc, "find-error", open_setup)

    discovery = st.session_state.get("evds_discovery")
    catalog = _source_catalog(discovery)
    if ask:
        st.session_state.pop("indicator_preview", None)
        st.session_state.pop("indicator_preview_editor", None)
        st.session_state.pop("indicator_ai_result", None)
        st.session_state.pop("conversation", None)
        st.session_state.pop("followup_notice", None)
        try:
            with st.status("Searching EVDS…", expanded=False) as status:
                if automatic and download:
                    def show_progress(message: str) -> None:
                        status.update(label=message)
                    outcome = run_indicator_request(prompt, start, end, consent=consent, progress=show_progress)
                    discovery, proposal = outcome.discovery, outcome.proposal
                    st.session_state["evds_discovery"] = discovery
                    catalog = _source_catalog(discovery)
                    if outcome.calculation is not None:
                        st.session_state["indicator_calculation"] = outcome.calculation
                        st.session_state["indicator_preview"] = proposal
                        st.session_state["conversation"] = Conversation((prompt.strip(),), proposal, discovery)
                else:
                    proposal = (
                        ai.suggest_indicator(prompt, consent=consent, catalog=catalog)
                        if discovery is not None and discovery.series
                        else ai.suggest_indicator(prompt, consent=consent)
                    )
                    if automatic and isinstance(proposal, ai.IndicatorNeedsData):
                        discovery = ai.discover_series(prompt, consent=consent)
                        st.session_state["evds_discovery"] = discovery
                        catalog = _source_catalog(discovery)
                        if discovery.series:
                            proposal = ai.suggest_indicator(prompt, consent=consent, catalog=catalog)
                status.update(
                    label="Done" if isinstance(proposal, Indicator) else "Search finished · more data needed",
                    state="complete",
                )
        except (ValueError, RuntimeError, OSError) as exc:
            status.update(label="Search stopped", state="error")
            st.error(f"Indicator research failed: {exc}")
            _error_recovery_actions(exc, "search-error", open_setup)
            if "indicator_calculation" in st.session_state:
                st.warning("The previous successful calculation has not been replaced.")
        else:
            st.session_state["indicator_ai_result"] = proposal

    refined = False
    followup = st.session_state.pop("followup_request", None)
    conversation = st.session_state.get("conversation")
    if followup and conversation is not None:
        st.session_state.pop("followup_notice", None)
        try:
            with st.status("Refining the result…", expanded=False) as status:
                def show_followup_progress(message: str) -> None:
                    status.update(label=message)
                outcome = run_followup(
                    followup, conversation, start, end, consent=consent, progress=show_followup_progress,
                )
                discovery = outcome.discovery
                st.session_state["evds_discovery"] = discovery
                catalog = _source_catalog(discovery)
                if outcome.calculation is not None and isinstance(outcome.proposal, Indicator):
                    st.session_state["indicator_calculation"] = outcome.calculation
                    st.session_state["indicator_preview"] = outcome.proposal
                    st.session_state.pop("indicator_preview_editor", None)
                    st.session_state["indicator_ai_result"] = outcome.proposal
                    st.session_state["conversation"] = Conversation(
                        (*conversation.questions, followup), outcome.proposal, discovery,
                    )
                    refined = True
                else:
                    st.session_state["followup_notice"] = outcome.proposal
                status.update(
                    label="Refined" if refined else "Refinement needs more information", state="complete",
                )
        except (ValueError, RuntimeError, OSError) as exc:
            status.update(label="Refinement stopped", state="error")
            st.error(f"Follow-up failed: {exc}")
            _error_recovery_actions(exc, "followup-error", open_setup)
            st.caption("The current result is unchanged.")

    result = st.session_state.get("indicator_ai_result")
    if isinstance(result, ai.IndicatorNeedsData):
        st.info(result.message, title="More data or a clarification is needed", icon=":material/help:")
        st.caption("No formula was created. Existing editor text, if any, is unchanged.")
    elif (ask or refined) and isinstance(result, Indicator):
        st.session_state["indicator_name"] = result.name
        st.session_state["indicator_formula"] = result.formula
        st.session_state["indicator_unit"] = result.unit
        st.session_state["indicator_description"] = result.description
        st.success(
            "Calculated locally from verified EVDS sources. Review it, then save."
            if result.plan is not None
            else "Formula proposed. Validate & preview it after verifying sources, then save.",
            icon=":material/check_circle:",
        )

    editor = tuple(
        st.session_state.get(field, "")
        for field in ("indicator_name", "indicator_formula", "indicator_unit", "indicator_description")
    )
    if preview:
        st.session_state.pop("indicator_preview", None)
        st.session_state.pop("indicator_preview_editor", None)
        try:
            plan = result.plan if isinstance(result, Indicator) else None
            selected_freq = st.session_state.get("manual_frequency", "Auto (finest common)")
            manual_freq = None if selected_freq == "Auto (finest common)" else selected_freq
            use_existing_plan = False
            if plan is not None and manual_freq is None:
                try:
                    parsed_formulas, inline_aggs = dsl.parse_dsl(
                        editor[1], default_name=editor[0].strip() or "value",
                    )
                except ValueError:
                    parsed_formulas, inline_aggs = {}, {}
                if len(parsed_formulas) == 1 and not inline_aggs:
                    plan_codes = {item.code for item in plan.inputs}
                    ref_codes = set(dsl.extract_series_codes(next(iter(parsed_formulas.values()))))
                    use_existing_plan = bool(ref_codes) and ref_codes == plan_codes
            if use_existing_plan:
                indicator = Indicator(*editor, plan)
                validate_formula(indicator.formula, {item.code for item in plan.inputs})
                validate_calculation(indicator)
                st.session_state["indicator_calculation"] = calculate_indicator(indicator, start, end)
            elif AUTO_DOWNLOAD_DEFAULT:
                with st.spinner("Fetching EVDS metadata & observations and calculating locally…"):
                    calc_result = dsl.calculate_manual(
                        editor[1],
                        start,
                        end,
                        name=editor[0],
                        unit=editor[2],
                        description=editor[3],
                        frequency=manual_freq,
                        output_root=RUNS_PATH,
                    )
                indicator = calc_result.indicator
                st.session_state["indicator_calculation"] = calc_result
                st.session_state["indicator_name"] = indicator.name
                st.session_state["indicator_unit"] = indicator.unit
                st.session_state["indicator_description"] = indicator.description
                editor = (indicator.name, editor[1], indicator.unit, indicator.description)
            else:
                indicator = Indicator(*editor, None)
                validate_formula(indicator.formula, catalog)
        except (ValueError, RuntimeError, OSError) as exc:
            st.error(str(exc))
        else:
            st.session_state["indicator_preview"] = indicator
            st.session_state["indicator_preview_editor"] = editor

    draft = st.session_state.get("indicator_preview")
    expected_editor = st.session_state.get("indicator_preview_editor")
    if draft is not None and (
        (expected_editor is not None and editor != expected_editor)
        or (expected_editor is None and editor != (draft.name, draft.formula, draft.unit, draft.description))
    ):
        st.session_state.pop("indicator_preview", None)
        st.session_state.pop("indicator_preview_editor", None)
        draft = None
        st.caption(":material/edit: The formula changed. Preview it again before saving.")
    if draft is not None:
        calculation = st.session_state.get("indicator_calculation")
        def _save_draft(*, pin: bool) -> None:
            run_name = (
                calculation.directory.name
                if calculation is not None and calculation.indicator == draft and calculation.directory is not None
                else None
            )
            try:
                save_indicator(
                    draft, INDICATORS_PATH,
                    {source.code for source in draft.plan.inputs} if draft.plan else set(catalog),
                    latest_run=run_name,
                )
                if pin:
                    set_indicator_pinned(draft.name, True, INDICATORS_PATH)
            except (ValueError, OSError, sqlite3.Error) as exc:
                st.error(f"Save failed: {exc}")
            else:
                st.success(
                    f"Saved & pinned to Macro monitor: {draft.name}" if pin else f"Saved: {draft.name}",
                    icon=":material/check_circle:",
                )

        def approve(ready: bool) -> None:
            can_save = ready and (draft.plan is not None or bool(catalog))
            if st.button("Approve & save indicator", disabled=not can_save, type="primary", icon=":material/bookmark_add:"):
                _save_draft(pin=False)
            if st.button("Save & pin", disabled=not can_save, type="secondary", icon=":material/push_pin:", key="save-and-pin"):
                _save_draft(pin=True)

        if calculation is not None and calculation.indicator == draft:
            _show_calculation(calculation, "preview", approve)
            conversation = st.session_state.get("conversation")
            if conversation is not None and conversation.indicator == draft:
                _followup_box(conversation)
        elif data is None:
            with st.container(border=True):
                st.subheader(draft.name, anchor=False)
                st.code(draft.formula, language=None, wrap_lines=True)
                st.caption("The formula is valid. Run an automatic search to fetch observations and preview values.")
                approve(False)
        else:
            _show_preview(draft, data, "preview", approve)

    calculation = st.session_state.get("indicator_calculation")
    if calculation is not None and (draft is None or draft != calculation.indicator):
        with st.expander("Previous successful calculation · not the current draft", icon=":material/history:"):
            _show_calculation(calculation, "previous")

    if discovery is not None:
        with st.expander(
            f"EVDS series explored · {len(discovery.series)} verified", icon=":material/travel_explore:",
            expanded=find,
        ):
            if discovery.limited:
                st.warning(
                    "The search reached its budget limit. Candidates are source-verified, "
                    "but the search may be incomplete; narrow the request for further discovery."
                )
            st.markdown(discovery.message)
            if discovery.series:
                st.dataframe(
                    pd.DataFrame({
                        "Code": item.code, "Name": item.name,
                        "Native frequency": item.frequency, "Resolved source unit": item.unit,
                        "Frequency origin": item.frequency_origin, "Unit origin": item.unit_origin,
                        "Datagroup": item.datagroup,
                    } for item in discovery.series),
                    hide_index=True, width="stretch", alt="Verified EVDS series matching the request",
                )
            else:
                st.warning("No matching source series were confirmed. Refine your request.")

    saved_list = _saved_indicators(data, start, end)
    _compare(saved_list)
    _formula_playground(start, end)
    _formula_editor(catalog)
    return start, end


def _saved_runs() -> dict[str, CalculationResult]:
    return st.session_state.setdefault("saved_indicator_runs", {})


def _run_for(indicator: Indicator) -> CalculationResult | None:
    """This session's run, else the latest matching run on disk (O(1) via SQLite index, no download)."""
    runs = _saved_runs()
    if indicator.name not in runs:
        loaded = saved.latest_run(indicator, RUNS_PATH, db_path=INDICATORS_PATH)
        if loaded is not None:
            runs[indicator.name] = loaded
    run = runs.get(indicator.name)
    return run if run is not None and run.indicator == indicator else None


@st.dialog("Edit indicator", icon=":material/edit:", width="medium")
def _edit_dialog(indicator: Indicator) -> None:
    with st.form("edit_indicator", border=False):
        name = st.text_input("Name", indicator.name, max_chars=120)
        formula = st.text_area("Formula", indicator.formula, max_chars=500)
        unit = st.text_input("Output unit", indicator.unit, max_chars=80)
        description = st.text_area("Description and assumptions", indicator.description, max_chars=2000)
        if indicator.plan is not None:
            st.caption("Formulas with a verified plan must keep the same source series; ask a new question to change sources.")
        if st.form_submit_button("Save changes", type="primary", icon=":material/save:"):
            try:
                edited = Indicator(name, formula, unit, description, indicator.plan)
                if edited.plan is not None:
                    validate_calculation(edited)
                update_indicator(
                    indicator.name, edited, INDICATORS_PATH,
                    {source.code for source in edited.plan.inputs} if edited.plan else (),
                )
            except (ValueError, OSError, sqlite3.Error) as exc:
                st.error(str(exc))
            else:
                _saved_runs().pop(indicator.name, None)
                st.rerun()


@st.dialog("Delete indicator?", icon=":material/delete:")
def _delete_dialog(indicator: Indicator) -> None:
    st.markdown(f"**{indicator.name}** will be removed from saved indicators. Past run files stay on disk.")
    with st.container(horizontal=True, horizontal_alignment="right"):
        if st.button("Cancel", type="tertiary"):
            st.rerun()
        if st.button("Delete", type="primary", icon=":material/delete:"):
            try:
                delete_indicator(indicator.name, INDICATORS_PATH)
            except (ValueError, OSError, sqlite3.Error) as exc:
                st.error(str(exc))
            else:
                _saved_runs().pop(indicator.name, None)
                st.rerun()


def _library_tools(saved_list: list[Indicator], start: date, end: date) -> None:
    heading = f"Saved indicators :gray-badge[{len(saved_list)}]" if saved_list else "Saved indicators"
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.subheader(heading, icon=":material/bookmarks:", anchor=False, width="content")
        st.space("stretch")
        if any(item.plan is not None for item in saved_list) and st.button(
            "Refresh all", icon=":material/refresh:", type="tertiary", key="refresh-all",
            help=f"Download fresh observations for every saved plan ({start:%b %Y} – {end:%b %Y}).",
        ):
            for indicator in saved_list:
                if indicator.plan is not None:
                    _recalculate(indicator, start, end, reopen_expander=False)
            st.rerun()
        if saved_list:
            st.download_button(
                "Export", export_indicators(saved_list).encode("utf-8"), file_name="evdschat-indicators.json",
                mime="application/json", icon=":material/ios_share:", type="tertiary", key="export-indicators",
                help="Definitions only (formulas, units, verified source plans); no observations or keys.",
            )
        with st.popover("Import", icon=":material/upload:", type="tertiary"):
            upload = st.file_uploader("Indicator export (JSON)", type="json", key="import-indicators")
            if upload is not None and st.button("Add indicators", icon=":material/add:", key="import-confirm"):
                try:
                    added, skipped = import_indicators(upload.getvalue().decode("utf-8"), INDICATORS_PATH, ())
                except (ValueError, UnicodeDecodeError, OSError, sqlite3.Error) as exc:
                    st.error(f"Import failed: {exc}")
                else:
                    st.success(f"Added {len(added)}." + (f" Skipped existing: {', '.join(skipped)}." if skipped else ""))


def _show_saved_messages() -> None:
    for kind, message in st.session_state.pop("saved_messages", []):
        getattr(st, kind)(message)


def _macro_monitor(
    saved_list: list[Indicator], pinned_names: set[str], data: pd.DataFrame | None, start: date, end: date,
) -> None:
    """Live macro terminal grid for indicators the user pinned from Saved indicators."""
    pinned_items = [item for item in saved_list if item.name in pinned_names]
    if not pinned_items:
        return
    st.space("small")
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.subheader(f"Macro monitor :gray-badge[{len(pinned_items)}]", icon=":material/dashboard:", anchor=False, width="content")
        st.space("stretch")
        if any(item.plan is not None for item in pinned_items) and st.button(
            "Refresh pinned", icon=":material/refresh:", type="tertiary", key="refresh-pinned",
            help=f"Download fresh EVDS observations for all pinned indicators ({start:%b %Y} – {end:%b %Y}).",
        ):
            for indicator in pinned_items:
                if indicator.plan is not None:
                    _recalculate(indicator, start, end, reopen_expander=False)
            st.rerun()
    _show_saved_messages()
    with st.grid(min(len(pinned_items), 2), gap="medium"):
        for indicator in pinned_items:
            run = _run_for(indicator) if indicator.plan is not None else None
            frequency = indicator.plan.frequency if indicator.plan else None
            with st.container(border=True, height="stretch", key=f"monitor-card-{indicator.name}"):
                with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                    st.markdown(f"**{indicator.name}**")
                    st.space("stretch")
                    menu_options = (["Recalculate", "Unpin"] if indicator.plan is not None else ["Unpin"])
                    action = st.menu_button(
                        "", menu_options, key=f"monitor-menu-{indicator.name}", icon=":material/more_vert:",
                        type="tertiary", help="Monitor card actions",
                    )
                if action == "Recalculate":
                    _recalculate(indicator, start, end, reopen_expander=False)
                    st.rerun()
                elif action == "Unpin":
                    try:
                        set_indicator_pinned(indicator.name, False, INDICATORS_PATH)
                    except (ValueError, OSError, sqlite3.Error) as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()
                if run is not None:
                    if run.is_multi_series:
                        units_map = run.output_units()
                        outputs = output_series(indicator)
                        obs = run.values.dropna()
                        if not obs.empty:
                            prev = obs.iloc[-2] if len(obs) > 1 else None
                            st.metric(
                                f"{outputs[0].label} · {_period_label(obs.index[-1], frequency)}",
                                _format(obs.iloc[-1]),
                                delta=_format_delta(obs.iloc[-1] - prev) if prev is not None else None,
                                delta_color="off",
                                delta_description=f"{outputs[0].unit} · {len(outputs)} series",
                            )
                        line_chart(
                            run.output_frame(), units_map, height=210, key=f"monitor-chart-{indicator.name}",
                            alt=f"{indicator.name}: {', '.join(item.label for item in outputs)}",
                        )
                    else:
                        obs = run.values.dropna()
                        if obs.empty:
                            st.caption("No available observations in the loaded range.")
                        else:
                            prev = obs.iloc[-2] if len(obs) > 1 else None
                            st.metric(
                                f"Latest · {_period_label(obs.index[-1], frequency)}",
                                _format(obs.iloc[-1]),
                                delta=_format_delta(obs.iloc[-1] - prev) if prev is not None else None,
                                delta_color="off",
                                delta_description=f"{indicator.unit} · vs {_period_label(obs.index[-2], frequency)}" if prev is not None else indicator.unit,
                            )
                            latest_alt = (
                                f"{indicator.name}: latest {_format(obs.iloc[-1])} {indicator.unit} "
                                f"in {_period_label(obs.index[-1], frequency)}"
                            )
                            raw_overlay = _unadjusted_overlay(indicator, run, frequency)
                            if raw_overlay is not None:
                                frame = pd.concat(
                                    {indicator.name: run.values, "Unadjusted (raw)": raw_overlay}, axis=1, sort=True,
                                ).reset_index()
                                line_chart(
                                    frame, {indicator.name: indicator.unit, "Unadjusted (raw)": indicator.unit},
                                    muted={"Unadjusted (raw)"}, height=210, key=f"monitor-chart-{indicator.name}",
                                    alt=f"{latest_alt}, compared with unadjusted raw values",
                                )
                            else:
                                line_chart(
                                    run.values.rename(indicator.name).reset_index(), {indicator.name: indicator.unit},
                                    height=210, key=f"monitor-chart-{indicator.name}",
                                    alt=latest_alt,
                                )
                elif indicator.plan is None and data is not None:
                    try:
                        vals, _ = evaluate_formula(indicator.formula, data)
                        obs = vals.dropna()
                        if obs.empty:
                            st.caption("No available observations in the loaded EVDS data.")
                        else:
                            st.metric("Latest", _format(obs.iloc[-1]), delta_description=indicator.unit)
                            line_chart(
                                vals.rename(indicator.name).reset_index(), {indicator.name: indicator.unit},
                                height=210, key=f"monitor-chart-{indicator.name}",
                                alt=f"{indicator.name}: latest {_format(obs.iloc[-1])} {indicator.unit}",
                            )
                    except ValueError as exc:
                        st.caption(f"Calculation error: {exc}")
                else:
                    st.caption("No cached run yet. Open menu → Recalculate to load from EVDS.")


def _saved_indicators(data: pd.DataFrame | None, start: date, end: date) -> list[Indicator]:
    try:
        saved_list = load_indicators(INDICATORS_PATH)
    except (ValueError, OSError, sqlite3.Error) as exc:
        st.error(f"Could not load saved indicators: {exc}")
        return []
    pinned_names = list_pinned_names(INDICATORS_PATH) if saved_list else set()
    _macro_monitor(saved_list, pinned_names, data, start, end)
    st.space("small")
    _library_tools(saved_list, start, end)
    if not saved_list:
        with st.container(border=True):
            st.caption(
                ":material/bookmark_border: No saved indicators yet. Approve a search result to pin it here — "
                "saved plans recalculate any time from EVDS without another AI request."
            )
        return []
    visible = saved_list
    if len(saved_list) >= 5:
        query = st.text_input(
            "Filter saved indicators", key="saved_filter", label_visibility="collapsed",
            placeholder="Filter saved indicators by name or formula…",
        ).strip().casefold()
        if query:
            visible = [
                item for item in saved_list
                if query in item.name.casefold() or query in item.formula.casefold()
            ]
            if not visible:
                st.caption("No saved indicators match that filter.")
    for indicator in visible:
        run = _run_for(indicator) if indicator.plan is not None else None
        observed = run.values.dropna() if run is not None else pd.Series(dtype=float)
        frequency = indicator.plan.frequency if indicator.plan else None
        label = f"**{indicator.name}**"
        if indicator.plan is not None and indicator.plan.series:
            label += f" — :gray[{len(indicator.plan.series)} series]"
            if not observed.empty:
                label += f" · :gray[{_period_label(observed.index[-1], frequency)}]"
        elif not observed.empty:
            label += f" — `{_format(observed.iloc[-1])} {indicator.unit}` · :gray[{_period_label(observed.index[-1], frequency)}]"
        else:
            label += f" · :gray[{indicator.unit}]"
        reopen_set = st.session_state.setdefault("reopen_saved_expanders", set())
        expander = st.expander(
            label, icon=":material/monitoring:", expanded=indicator.name in reopen_set,
            key=f"saved-expander-{indicator.name}", on_change="rerun",
        )
        if not expander.open:
            reopen_set.discard(indicator.name)
        if expander.open:
            with expander:
                with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                    if indicator.plan is not None:
                        st.button(
                            "Recalculate" if run is not None else "Calculate", key=f"refresh-{indicator.name}",
                            icon=":material/refresh:" if run is not None else ":material/play_arrow:",
                            on_click=_recalculate, args=(indicator, start, end),
                            help=f"Fresh EVDS observations for {start:%b %Y} – {end:%b %Y}; no AI request.",
                        )
                    if run is not None:
                        st.caption(f"Retrieved {run.retrieved_at[:16].replace('T', ' ')} UTC")
                    st.space("stretch")
                    is_pinned = indicator.name in pinned_names
                    pin_label = "Unpin from monitor" if is_pinned else "Pin to monitor"
                    action = st.menu_button(
                        "", [pin_label, "Edit", "Delete"], key=f"menu-{indicator.name}", icon=":material/more_vert:",
                        type="tertiary", help="More actions",
                    )
                if action == pin_label:
                    try:
                        set_indicator_pinned(indicator.name, not is_pinned, INDICATORS_PATH)
                    except (ValueError, OSError, sqlite3.Error) as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()
                elif action == "Edit":
                    _edit_dialog(indicator)
                elif action == "Delete":
                    _delete_dialog(indicator)
                st.caption(indicator.description)
                if run is not None:
                    _show_calculation(run, f"saved-{indicator.name}", framed=False)
                elif indicator.plan is None:
                    if data is None:
                        st.caption("This legacy formula has no verified source plan; run a search to recreate it with verified EVDS sources.")
                    else:
                        _show_preview(indicator, data, f"saved-{indicator.name}", framed=False)
    _show_saved_messages()
    return saved_list


def _recalculate(indicator: Indicator, start: date, end: date, *, reopen_expander: bool = True) -> None:
    runs = _saved_runs()
    if reopen_expander:
        st.session_state.setdefault("reopen_saved_expanders", set()).add(indicator.name)
    try:
        with st.spinner(f"Downloading and recalculating {indicator.name}…"):
            result = calculate_indicator(indicator, start, end)
            runs[indicator.name] = result
            if result.directory is not None:
                try:
                    set_latest_run_dir(indicator.name, result.directory.name, INDICATORS_PATH)
                except (OSError, sqlite3.Error, ValueError):
                    pass
    except (ValueError, RuntimeError, OSError) as exc:
        messages = st.session_state.setdefault("saved_messages", [])
        messages.append(("error", f"{indicator.name}: refresh failed: {exc}"))
        if indicator.name in runs:
            messages.append(("warning", f"{indicator.name}: showing the previous successful run; it has not been updated."))


def _compare(saved_list: list[Indicator]) -> None:
    candidates: dict[str, tuple[pd.Series, str]] = {}
    current = st.session_state.get("indicator_calculation")
    if current is not None:
        candidates[f"{current.indicator.name} (current result)"] = (current.values, current.indicator.unit)
    for indicator in saved_list:
        run = _run_for(indicator) if indicator.plan is not None else None
        if run is not None:
            candidates[indicator.name] = (run.values, indicator.unit)
    if len(candidates) < 2:
        return
    expander = st.expander(
        "Compare indicators", icon=":material/compare_arrows:", key="compare-expander", on_change="rerun",
    )
    if not expander.open:
        return
    with expander:
        chosen = st.multiselect(
            "Indicators", list(candidates), default=list(candidates)[:2], key="compare_choice",
            max_selections=6, placeholder="Choose indicators to compare",
        )
        if not chosen:
            st.caption("Choose at least one indicator.")
            return
        units = {candidates[name][1] for name in chosen}
        options = ["Indexed", "Values"]
        mode = st.segmented_control(
            "Scale", options, default="Indexed" if len(units) > 2 else "Values", key="compare_mode",
            help="Indexed sets every indicator to 100 at their first common period. "
                 "Values shows original units (at most two different units, on two axes).",
        ) or "Values"
        if mode == "Values" and len(units) > 2:
            st.caption(":material/info: More than two units — showing indexed values instead.")
            mode = "Indexed"
        try:
            result = compare({name: candidates[name] for name in chosen}, indexed=mode == "Indexed")
        except ValueError as exc:
            st.warning(str(exc))
            return
        for note in result.notes:
            st.caption(f":material/info: {note}")
        if len(result.units) < 1:
            return
        line_chart(
            result.frame, result.units, connect_gaps=True, height=360, key="compare_chart",
            alt=f"Comparison of {', '.join(result.units)}"
                + (f", indexed to 100 in {result.base:%b %Y}" if result.base is not None else ""),
        )
        st.caption(
            "Mixed frequencies are joined on their period dates; lines connect observed points only, "
            "no values are filled."
        )
        st.download_button(
            "Comparison CSV", result.frame.to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8-sig"),
            file_name="comparison.csv", mime="text/csv", icon=":material/download:", type="tertiary",
            key="compare-csv",
        )


PLAYGROUND_FUNCTIONS: dict[str, tuple[str, str, str]] = {
    "series()": (
        'series("CODE")',
        'Fetch an EVDS series level; add `agg="sum"|"mean"|"last"` when downsampling.',
        'x = series("TP.KKO2.IS.TOP")',
    ),
    "lag()": (
        "lag(x, n)",
        "Value `n` calendar periods earlier (`1..120`).",
        'lag_12 = lag(series("TP.KKO2.IS.TOP"), 12)',
    ),
    "pct_change()": (
        "pct_change(x, n)",
        "Percentage change over `n` calendar periods (`1..120`): `100 * (x / lag(x, n) - 1)`.",
        'yoy = pct_change(series("TP.TURIZMYZSY.GK378331476"), 4)',
    ),
    "rolling_mean()": (
        "rolling_mean(x, n)",
        "Trailing `n`-period calendar mean (`2..120`, complete windows only).",
        'avg_3m = rolling_mean(series("TP.KKO2.IS.29"), 3)',
    ),
    "rolling_sum()": (
        "rolling_sum(x, n)",
        "Trailing `n`-period calendar sum (`2..120`, complete windows only).",
        'sum_4q = rolling_sum(series("TP.TURIZMYZSY.GK378331476"), 4)',
    ),
    "rebase()": (
        'rebase(x, "YYYY-MM-DD")',
        "Index `x` so that the chosen base period equals `100`.",
        'idx = rebase(series("TP.KKO2.IS.TOP"), "2020-01-01")',
    ),
    "real()": (
        'real(x, cpi, "YYYY-MM-DD")',
        "Deflate `x` into base-period prices using a price index `cpi`.",
        'real_x = real(x, cpi, "2020-01-01")',
    ),
    "sa()": (
        'sa(x) / sa(x, "x13")',
        "Seasonally adjusted series via JDemetra+ (`demetrapy`, TRAMO/SEATS default or X-13).",
        'kko_sa = sa(series("TP.KKO2.IS.TOP"))',
    ),
    "trend()": (
        'trend(x) / trend(x, "x13")',
        "Trend-cycle component via JDemetra+ (`demetrapy`, TRAMO/SEATS default or X-13).",
        'kko_trend = trend(series("TP.KKO2.IS.TOP"))',
    ),
}


def _open_playground() -> None:
    st.session_state["playground_open"] = True
    st.session_state.pop("playground-expander", None)


def _toggle_playground() -> None:
    is_open = bool(st.session_state.get("playground_open") or st.session_state.get("playground-expander"))
    st.session_state["playground_open"] = not is_open
    st.session_state.pop("playground-expander", None)


def _close_playground() -> None:
    st.session_state["playground_open"] = False
    st.session_state.pop("playground-expander", None)


def _safe_identifier(label: str, used: set[str]) -> str:
    base = re.sub(r"[^a-zA-Z0-9_]+", "_", label.strip()).strip("_").lower() or "series_out"
    if base[0].isdigit() or base == "period":
        base = f"s_{base}"
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}_{n}", n + 1
    used.add(candidate)
    return candidate


def _inject_agg(formula: str, aggs: dict[str, str]) -> str:
    updated = formula
    for code, agg in aggs.items():
        if agg and agg != "none":
            updated = updated.replace(f'series("{code}")', f'series("{code}", agg="{agg}")')
            updated = updated.replace(f"series('{code}')", f'series("{code}", agg="{agg}")')
    return updated


def _send_to_playground(indicator: Indicator) -> None:
    plan = indicator.plan
    aggs = {item.code: item.aggregation for item in plan.inputs} if plan is not None else {}
    outputs = output_series(indicator)
    if len(outputs) > 1:
        used: set[str] = set()
        lines = [f"# {indicator.name}"]
        for item in outputs:
            ident = _safe_identifier(item.label, used)
            lines.append(f"{ident} = {_inject_agg(item.formula, aggs)}")
        code = "\n".join(lines)
    else:
        code = f"# {indicator.name}\n{_inject_agg(indicator.formula, aggs)}"
    st.session_state["playground_code"] = code
    freq = plan.frequency if plan is not None else None
    st.session_state["playground_frequency"] = (
        freq if freq in {"monthly", "quarterly", "annual", "native"} else "Auto (finest common)"
    )
    st.session_state["playground_open"] = True
    st.session_state["playground_sent_notice"] = indicator.name
    if plan is not None:
        known = dict(st.session_state.get("playground_unit_overrides") or {})
        for item in plan.inputs:
            if item.unit:
                known[item.code] = item.unit
        st.session_state["playground_unit_overrides"] = known
    st.session_state.pop("playground-expander", None)


def _use_playground_example() -> None:
    choice = st.session_state.get("playground_example")
    if choice and choice in PLAYGROUND_EXAMPLES:
        snippet, freq = PLAYGROUND_EXAMPLES[choice]
        st.session_state["playground_code"] = snippet
        st.session_state["playground_frequency"] = freq
        st.session_state["playground_example"] = None


def _insert_playground_function() -> None:
    choice = st.session_state.get("playground_insert_fn")
    if choice and choice in PLAYGROUND_FUNCTIONS:
        template = PLAYGROUND_FUNCTIONS[choice][2]
        current = st.session_state.get("playground_code", "").rstrip()
        st.session_state["playground_code"] = f"{current}\n{template}" if current else template
        st.session_state["playground_insert_fn"] = None


def _playground_excel(result: dsl.CalcResult) -> bytes:
    buffer = BytesIO()
    data_frame = result.frame.reset_index()
    meta_rows = [
        {
            "Series code": code,
            "Name": meta.get("SERIE.NAME.ENG") or meta.get("SERIE.NAME") or code,
            "Native frequency": meta.get("FREQUENCY.STR", ""),
            "Aggregation": result.aggregations.get(code, "none"),
            "Unit": result.units.get(code, ""),
        }
        for code, meta in result.metadata.items()
    ]
    formula_rows = [{"Output": label, "Formula": expr} for label, expr in result.formulas.items()]
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        data_frame.to_excel(writer, sheet_name="Data", index=False)
        pd.DataFrame(formula_rows).to_excel(writer, sheet_name="Formulas", index=False)
        if meta_rows:
            pd.DataFrame(meta_rows).to_excel(writer, sheet_name="Sources", index=False)
    return buffer.getvalue()


def _formula_playground(start: date, end: date) -> None:
    if st.session_state.get("playground_open") or st.session_state.get("playground-expander"):
        # The expander widget is not rendered while the panel is open, so Streamlit drops its state on this
        # run; persist the open flag now or the panel (and the pasted formula) vanishes on the next rerun.
        st.session_state["playground_open"] = True
        return
    expander = st.expander(
        "Formula playground · free EVDS box",
        icon=":material/code:",
        key="playground-expander",
        on_change="rerun",
    )
    if expander.open:
        st.session_state["playground_open"] = True


def _formula_playground_panel(start: date, end: date) -> None:
    sent_name = st.session_state.pop("playground_sent_notice", None)
    if sent_name:
        st.toast(
            f"**{sent_name}** loaded into [Formula playground ↑](#formula-playground) at the top of the page.",
            icon=":material/arrow_upward:",
        )
        try:
            import streamlit.components.v1 as components

            components.html(
                "<script>try { window.parent.document.querySelector('.st-key-playground-panel')"
                "?.scrollIntoView({behavior: 'smooth', block: 'start'}); } catch (e) {}</script>",
                height=0,
            )
        except Exception:
            pass
    with st.container(border=True, key="playground-panel"):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.subheader("Formula playground", icon=":material/code:", anchor="formula-playground", width="content")
            st.badge("Zero AI · Free EVDS box", color="green")
            st.space("stretch")
            st.button("Close", icon=":material/close:", type="tertiary", key="playground-close", on_click=_close_playground)
        if sent_name:
            st.info(
                f"Loaded **{sent_name}** into the Formula playground — edit below and click **Run formula**.",
                icon=":material/code:",
            )
        st.caption(
            'Write any EVDS ticker expression or multi-line `name = expr` block (`#` comments and `_` helpers supported) '
            'to fetch data and plot immediately — uses your selected date range '
            f'({start:%Y-%m-%d} → {end:%Y-%m-%d}).'
        )
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.pills(
                "Starter snippets",
                list(PLAYGROUND_EXAMPLES),
                key="playground_example",
                on_change=_use_playground_example,
                label_visibility="collapsed",
            )
            st.space("stretch")
            with st.popover("Functions & syntax", icon=":material/menu_book:"):
                st.markdown("**Available functions** — click any function chip below the snippets to insert a template.")
                st.dataframe(
                    pd.DataFrame(
                        {
                            "Function": sig,
                            "What it does": desc,
                            "Example": example,
                        }
                        for sig, desc, example in PLAYGROUND_FUNCTIONS.values()
                    ),
                    hide_index=True,
                    width="stretch",
                    alt="Available formula functions and examples",
                )
                st.caption(
                    "Operators: `+`, `-`, `*`, `/`, `( )`. Multi-line blocks support `#` comments, "
                    "`name = expr` output lines, and `_helper = expr` private variables."
                )
        st.pills(
            "Insert function",
            list(PLAYGROUND_FUNCTIONS),
            key="playground_insert_fn",
            on_change=_insert_playground_function,
            format_func=lambda label: f"+ {label}",
            label_visibility="collapsed",
        )
        with st.form("formula_playground_form", border=False):
            st.text_area(
                "Formula box",
                key="playground_code",
                height=160,
                max_chars=4000,
                label_visibility="collapsed",
                placeholder=(
                    '# Example: write one expression or multiple named lines\n'
                    'raw    = series("TP.KKO2.IS.TOP")\n'
                    'kko_sa = sa(raw)'
                ),
            )
            with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
                st.selectbox(
                    "Target frequency",
                    ["Auto (finest common)", "monthly", "quarterly", "annual", "native"],
                    key="playground_frequency",
                    width=200,
                )
                st.toggle(
                    "Scale EVDS units",
                    value=True,
                    key="playground_scale_units",
                    help="Automatically scale prefixes such as bin TL → TRY or milyon USD → USD.",
                )
                st.space("stretch")
                submitted = st.form_submit_button(
                    "Run formula",
                    type="primary",
                    icon=":material/play_arrow:",
                    key="playground-run",
                )

        if submitted:
            code_text = st.session_state.get("playground_code", "")
            selected_freq = st.session_state.get("playground_frequency", "Auto (finest common)")
            target_freq = None if selected_freq == "Auto (finest common)" else selected_freq
            scale_units = bool(st.session_state.get("playground_scale_units", True))
            try:
                with st.spinner("Fetching EVDS metadata & observations and calculating locally…"):
                    st.session_state["playground_result"] = dsl.calc(
                        code_text,
                        start=start,
                        end=end,
                        frequency=target_freq,
                        scale_units=scale_units,
                        unit_overrides=st.session_state.get("playground_unit_overrides"),
                    )
            except (ValueError, RuntimeError, OSError) as exc:
                st.error(str(exc))

        result: dsl.CalcResult | None = st.session_state.get("playground_result")
        if result is None:
            return

        with st.container(border=True):
            cols = list(result.series)
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                if result.frequency:
                    st.badge(result.frequency.capitalize(), icon=":material/calendar_month:", color="gray")
                st.badge(f"{len(cols)} series" if len(cols) > 1 else "1 series", color="gray")
                st.badge("Zero AI · Calculated locally from EVDS", icon=":material/verified:", color="green")
                if result.start and result.end:
                    st.badge(f"{result.start:%b %Y} – {result.end:%b %Y}", color="gray")
                if result.warnings:
                    st.badge(
                        f"{len(result.warnings)} note{'s' if len(result.warnings) > 1 else ''}",
                        icon=":material/info:",
                        color="orange",
                    )
                st.space("stretch")
                if st.button("Clear", type="tertiary", key="playground-clear"):
                    st.session_state.pop("playground_result", None)
                    st.rerun()

            col_units = {
                label: dsl._infer_output_unit(expr, result.units)
                for label, expr in result.formulas.items()
            }
            with st.grid(min(len(cols), 3), gap="small"):
                for label in cols:
                    obs = result.series[label].dropna()
                    unit_label = col_units[label]
                    if obs.empty:
                        st.metric(label, "—", border=True, height="stretch", help=f"No values ({unit_label}).")
                        continue
                    latest = obs.iloc[-1]
                    prev = obs.iloc[-2] if len(obs) > 1 else None
                    delta = _format_delta(latest - prev) if prev is not None else None
                    st.metric(
                        label=label,
                        value=_format(latest),
                        delta=delta,
                        delta_color="off",
                        delta_description=f"{_period_label(obs.index[-1], result.frequency)} · {unit_label}",
                        border=True,
                        height="stretch",
                    )

            chart_tab, data_tab, details_tab = st.tabs(["Chart", "Data", "Details"], key="playground-tabs")
            with chart_tab:
                distinct_units = list(dict.fromkeys(col_units.values()))
                mode = "Values"
                if len(cols) > 1:
                    default_mode = "Indexed (100)" if len(distinct_units) > 2 else "Values"
                    mode = st.segmented_control(
                        "Scale",
                        ["Values", "Indexed (100)"],
                        default=default_mode,
                        key="playground_chart_mode",
                        label_visibility="collapsed",
                    ) or default_mode
                if mode == "Values" and len(distinct_units) > 2:
                    st.caption(":material/info: More than two distinct units — showing indexed (100) view.")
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
                        for note in compared.notes:
                            st.caption(f":material/info: {note}")
                        if compared.units:
                            line_chart(
                                compared.frame,
                                compared.units,
                                height=340,
                                key="playground_chart_indexed",
                                alt="Indexed comparison of formula playground outputs",
                            )
                else:
                    plot_df = result.frame.reset_index()
                    line_chart(
                        plot_df,
                        col_units,
                        height=340,
                        key="playground_chart_values",
                        alt="Chart of formula playground outputs",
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
                            label: st.column_config.NumberColumn(
                                f"{label} ({col_units[label]})", format="localized"
                            )
                            for label in cols
                        },
                    },
                    alt="Calculated values from the formula playground",
                )
                with st.container(horizontal=True, gap="small"):
                    st.download_button(
                        "Download CSV",
                        data=display_df.to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8-sig"),
                        file_name="evdschat-playground.csv",
                        mime="text/csv",
                        icon=":material/download:",
                        key="playground-csv",
                    )
                    st.download_button(
                        "Download Excel",
                        data=lambda: _playground_excel(result),
                        file_name="evdschat-playground.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        icon=":material/table_view:",
                        key="playground-xlsx",
                    )
            with details_tab:
                for label, expr in result.formulas.items():
                    st.markdown(f"**{label}** :gray-badge[{col_units[label]}]")
                    st.code(expr, language=None, wrap_lines=True)
                if result.metadata:
                    st.dataframe(
                        pd.DataFrame({
                            "Code": code,
                            "Name": meta.get("SERIE.NAME.ENG") or meta.get("SERIE.NAME") or code,
                            "Native frequency": meta.get("FREQUENCY.STR", ""),
                            "Aggregation": result.aggregations.get(code, "none"),
                            "Unit": result.units.get(code, ""),
                        } for code, meta in result.metadata.items()),
                        hide_index=True,
                        width="stretch",
                        alt="EVDS source metadata resolved for the formula playground",
                    )
                for warning in result.warnings:
                    st.warning(warning, icon=":material/info:")


def _formula_editor(catalog: dict[str, str]) -> None:
    with st.expander("Write your own formula", icon=":material/function:"):
        st.caption(
            'Enter any EVDS ticker directly (no AI key needed): `series("CODE")`, optional `agg="sum"|"mean"|"last"` '
            'when downsampling, `+ - * /`, calendar functions (`lag`, `pct_change`, `rolling_mean`, `rolling_sum`, '
            '`rebase`, `real`), seasonal adjustment (`sa(x)`, `trend(x)`), or multi-line `name = expr` blocks.'
        )
        with st.container(horizontal=True, gap="small"):
            with st.popover("Browse series", icon=":material/menu_book:"):
                if catalog:
                    st.dataframe(
                        pd.DataFrame(catalog.items(), columns=["Code", "Description"]),
                        hide_index=True, width="stretch", alt="Series codes available to formulas",
                    )
                else:
                    st.caption("Run a search or click Find EVDS series via MCP to browse verified series codes.")
            st.button(
                "Find EVDS series via MCP", icon=":material/travel_explore:",
                on_click=_flag, args=("find_submitted",),
                disabled=not st.session_state.get("indicator_request", "").strip(),
                help="List verified EVDS series for your last search without calculating.",
            )
        with st.form("indicator_editor", border=False):
            with st.container(horizontal=True):
                st.text_input(
                    "Indicator name", key="indicator_name", max_chars=120,
                    placeholder="Optional — auto-filled if blank",
                )
                st.text_input(
                    "Output unit", key="indicator_unit", max_chars=80, width=180,
                    placeholder="Auto",
                )
                st.selectbox(
                    "Target frequency",
                    ["Auto (finest common)", "monthly", "quarterly", "annual", "native"],
                    key="manual_frequency",
                    width=190,
                )
            st.text_area(
                "Formula", key="indicator_formula", max_chars=1000,
                placeholder='series("TP.KKO2.IS.INVE") - series("TP.KKO2.IS.CONS")',
            )
            st.text_area(
                "Description and assumptions", key="indicator_description", max_chars=2000,
                placeholder="Optional",
            )
            st.form_submit_button(
                "Validate & preview", icon=":material/play_arrow:", on_click=_flag, args=("preview_submitted",),
            )
