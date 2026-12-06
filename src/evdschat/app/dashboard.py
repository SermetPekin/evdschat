"""Streamlit entry point. Run with: evdschat app."""

from datetime import datetime, timezone
from urllib.parse import urlparse

import pandas as pd
import streamlit as st

from evdschat import config, evds, evds_mcp, paths
from evdschat.charts import line_chart
from evdschat.indicator_ui import render_indicator_panel
from evdschat.providers import PROVIDERS, active_model, get_provider


st.set_page_config(
    page_title="EVDSChat · Ask about the economy",
    page_icon=":material/query_stats:",
    layout="wide",
    initial_sidebar_state="collapsed",
)
paths.load_env()

# Layout sizing and composer ergonomics; colors, fonts and spacing live in .streamlit/config.toml.
st.html("""
<style>
    .stMainBlockContainer { max-width: 1020px; }
    .st-key-hero { padding: clamp(2.25rem, 8vh, 5.5rem) 0 1.25rem; gap: 0.35rem; }
    .st-key-hero h1 { font-size: clamp(2.75rem, 7vw, 4.4rem); letter-spacing: -0.045em; line-height: 1.08; }
    .st-key-hero p { font-size: 1.05rem; letter-spacing: -0.01em; }
    .st-key-hero_compact { padding: 0 0 0.5rem; }
    .st-key-hero_compact h1 { font-size: 1.85rem; letter-spacing: -0.04em; }
    .st-key-search_controls { width: 100%; margin: 0 auto 1.25rem; gap: 0.75rem; }
    /* Composer: the card is the input; the text area inside is borderless and grows with the text. */
    .st-key-composer { border-radius: 1.25rem; padding: 0.6rem 0.85rem 0.65rem 0.85rem;
        box-shadow: 0 1px 2px rgba(15, 23, 25, 0.04), 0 6px 20px rgba(15, 23, 25, 0.06);
        transition: box-shadow 140ms ease, border-color 140ms ease; }
    .st-key-composer:focus-within { border-color: #14B8A6;
        box-shadow: 0 0 0 3px rgba(20, 184, 166, 0.16), 0 8px 24px rgba(15, 23, 25, 0.08); }
    .st-key-indicator_request [data-baseweb="textarea"],
    .st-key-indicator_request [data-baseweb="base-input"] { border: none; background: transparent; box-shadow: none; }
    .st-key-indicator_request textarea { font-size: 1.08rem; line-height: 1.55; min-height: 4.25rem;
        max-height: 40vh; padding: 0.3rem 0.25rem; background: transparent; }
    .st-key-composer button[kind="primaryFormSubmit"] { border-radius: 999px; padding: 0.35rem 1.15rem; }
    .st-key-followup { border-radius: 1rem; }
    .st-key-footer { padding-top: 2.5rem; }
    @media (max-width: 640px) { .st-key-hero { padding-top: 2rem; } }
</style>
""")


def _is_local_request() -> bool:
    host_header = (st.context.headers.get("Host") or "").strip()
    if host_header:
        hostname = (urlparse(f"http://{host_header}").hostname or "").lower()
        return hostname in {"127.0.0.1", "localhost", "::1"}
    address = (st.get_option("server.address") or "127.0.0.1").strip("[]").lower()
    return address in {"127.0.0.1", "localhost", "::1"}


@st.dialog("Welcome to EVDSChat · Setup", icon=":material/tune:", width="medium")
def _setup_dialog() -> None:
    current = config.status()
    provider_options = list(PROVIDERS)
    default_provider = current.ai_provider if current.ai_provider in PROVIDERS else "openai"
    active_spec = get_provider(default_provider)

    st.caption(
        f"Keys stay only on this computer in `{paths.env_file()}` (owner-only permissions). "
        "Observations and calculations never leave your machine."
    )
    with st.container(horizontal=True, gap="small"):
        for ok, label in (
            (current.evds_key, "EVDS key"),
            (bool(current.ai_key), f"{active_spec.label} key"),
            (current.tcmb_connected, "TCMB catalog"),
        ):
            st.badge(label, icon=":material/check:" if ok else ":material/pending:", color="green" if ok else "orange")

    if not _is_local_request():
        st.warning(
            "Browser-based key editing is disabled because the app is not accessed via `127.0.0.1` / `localhost`. "
            "Run `evdschat setup` locally instead.",
            icon=":material/lock:",
        )
        return

    st.markdown("**1 · Choose your AI assistant**")
    provider_id = st.selectbox(
        "AI provider",
        provider_options,
        index=provider_options.index(default_provider),
        format_func=lambda pid: PROVIDERS[pid].label,
        key="setup_provider",
    )
    spec = get_provider(provider_id)
    current_model = active_model(spec.id)
    model_choices = list(spec.suggested_models)
    if current_model not in model_choices:
        model_choices.insert(0, current_model)
    model_choices.append("Custom model…")
    selected_choice = st.selectbox(
        f"{spec.label} model",
        model_choices,
        index=model_choices.index(current_model),
        key=f"setup_model_{spec.id}",
    )
    chosen_model = selected_choice
    if selected_choice == "Custom model…":
        chosen_model = st.text_input(
            "Custom model ID",
            value=current_model,
            key=f"setup_custom_model_{spec.id}",
            placeholder=spec.default_model,
        ).strip() or spec.default_model

    st.caption(f"{spec.key_hint} [Get a {spec.label} API key]({spec.key_url})")
    ai_key_input = st.text_input(
        f"{spec.label} API key",
        type="password",
        value="",
        key=f"setup_ai_key_{spec.id}",
        placeholder="Configured (leave blank to keep)" if current.has_provider_key(spec.id) else f"Paste your {spec.api_key_env}",
    )

    st.markdown("**2 · CBRT EVDS data key**")
    st.caption("Required to download observations locally. [Get a free EVDS3 key](https://evds3.tcmb.gov.tr/login)")
    evds_key_input = st.text_input(
        "EVDS API key",
        type="password",
        value="",
        key="setup_evds_key",
        placeholder="Configured (leave blank to keep)" if current.evds_key else "Paste your EVDS_API_KEY",
    )

    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        save_clicked = st.button("Save keys & model", type="primary", icon=":material/save:", key="setup-save")
        if current.ready and st.button("Done", type="tertiary", key="setup-done"):
            st.rerun()

    if save_clicked:
        try:
            config.save_settings(
                evds_api_key=evds_key_input or None,
                ai_provider=spec.id,
                ai_keys={spec.id: ai_key_input} if ai_key_input.strip() else None,
                ai_models={spec.id: chosen_model},
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            refreshed = config.status()
            if refreshed.ready:
                st.success("Setup complete. You can start asking questions now.", icon=":material/check_circle:")
                st.rerun()
            else:
                st.success("Saved locally to `.env`.", icon=":material/check_circle:")
                if not refreshed.tcmb_connected:
                    st.caption("Next: connect the TCMB series catalog in Step 3 below.")

    st.markdown("**3 · TCMB series catalog (one-time sign-in)**")
    st.caption(
        "Opens the official TCMB OAuth page in your browser so the assistant can browse public series metadata."
    )
    tcmb_label = "Reconnect TCMB catalog" if current.tcmb_connected else "Connect TCMB catalog"
    if st.button(tcmb_label, icon=":material/link:", key="setup-connect-tcmb", width="stretch"):
        try:
            with st.spinner("Waiting for TCMB sign-in in your browser (up to 3 minutes)…"):
                evds_mcp.connect()
        except (evds_mcp.MCPError, OSError) as exc:
            st.error(f"TCMB sign-in failed: {exc}")
            st.caption("If no browser tab opened on this machine, run `evdschat login` in a terminal.")
        else:
            st.success("TCMB connected.", icon=":material/check_circle:")
            if config.status().ready:
                st.rerun()


if st.session_state.get("has_searched"):
    with st.container(key="hero_compact", horizontal_alignment="center"):
        st.title("EVDS:primary[Chat]", anchor=False, text_alignment="center")
else:
    with st.container(key="hero", horizontal_alignment="center"):
        st.title("EVDS:primary[Chat]", anchor=False, text_alignment="center")
        st.markdown(":gray[Ask about the economy. Get the number, the chart and the sources.]", text_alignment="center")

setup = config.status()
_dialog_opened = False


def open_setup_dialog() -> None:
    global _dialog_opened
    if not _dialog_opened:
        _dialog_opened = True
        _setup_dialog()


if not setup.ready:
    if not st.session_state.get("onboarding_seen"):
        st.session_state["onboarding_seen"] = True
        open_setup_dialog()

    provider_label = PROVIDERS[setup.ai_provider].label if setup.ai_provider in PROVIDERS else setup.ai_provider
    missing = [
        label for ok, label in (
            (setup.evds_key, "EVDS API key"),
            (bool(setup.ai_key), f"{provider_label} API key"),
            (setup.tcmb_connected, "TCMB catalog sign-in"),
        ) if not ok
    ]
    with st.container(border=True, key="setup_banner"):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.markdown(f":material/key: **Finish setup** — missing: {', '.join(missing)}.")
            st.space("stretch")
            if st.button("Finish setup", type="primary", icon=":material/tune:", key="open-setup-banner"):
                open_setup_dialog()
        if setup.evds_key:
            st.caption("Your EVDS key is set: the Core FX dashboard and manual formula editor below already work.")
        else:
            st.caption("Enter your keys in Setup (or run `evdschat setup` in a terminal). Keys stay in your local `.env`.")


def refresh_snapshot() -> None:
    """Runs before the script so the search results above use the new data on this run."""
    start, end = st.session_state["start_date"], st.session_state["end_date"]
    messages = st.session_state["evds_refresh_messages"] = []
    if start > end:
        messages.append(("error", "Start date must not be after end date."))
        return
    try:
        raw = evds.fetch_series(start, end)
        data = evds.normalize_series(raw)
        summary = evds.summarize_series(data)
    except (ValueError, RuntimeError, OSError) as exc:
        messages.append(("error", f"Refresh failed: {exc}"))
        if "evds_snapshot" in st.session_state:
            messages.append(("warning", "Showing the previous successful snapshot; it has not been updated."))
        return
    st.session_state["evds_snapshot"] = {
        "raw": raw, "data": data, "summary": summary, "start": start, "end": end,
        "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }


snapshot = st.session_state.get("evds_snapshot")
start, end = render_indicator_panel(
    snapshot["data"] if snapshot else None,
    setup=setup,
    open_setup=open_setup_dialog,
)

st.space("medium")
with st.expander("Core FX position dashboard · six EVDS series", icon=":material/monitoring:"):
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(
            f":material/schedule: Loaded {snapshot['start']} → {snapshot['end']} · Updated {snapshot['retrieved_at']}"
            if snapshot else
            "Firms' foreign-exchange assets, liabilities and net position, straight from EVDS."
        )
        st.button(
            "Refresh from EVDS", type="primary" if snapshot is None else "secondary",
            icon=":material/refresh:", on_click=refresh_snapshot,
            help=f"Uses the search date range: {start:%d %b %Y} – {end:%d %b %Y}",
        )
    for kind, message in st.session_state.pop("evds_refresh_messages", []):
        getattr(st, kind)(message)
    if snapshot is None:
        st.dataframe(
            pd.DataFrame(evds.SERIES.items(), columns=["EVDS code", "Indicator"]),
            hide_index=True, width="stretch", alt="The six core EVDS series this dashboard tracks",
        )
    else:
        raw, data, summary = snapshot["raw"], snapshot["data"], snapshot["summary"]
        with st.grid(3, gap="small"):
            for row in summary.itertuples():
                delta = f"{row.absolute_change:+,.2f}" if pd.notna(row.absolute_change) else None
                st.metric(
                    label=row.description, value=f"{row.latest_value:,.2f}",
                    delta=delta, delta_color="off",
                    delta_description=f"vs {row.previous_period:%Y-%m}" if pd.notna(row.previous_period) else None,
                    border=True, height="stretch",
                    help=(
                        f"{row.series} · {row.latest_period:%Y-%m}"
                        + (f" vs {row.previous_period:%Y-%m}" if pd.notna(row.previous_period) else "")
                        + ". Native EVDS levels, original units."
                    ),
                )

        history_tab, table_tab = st.tabs(["Trends", "Data & downloads"])
        with history_tab:
            selected = st.multiselect(
                "Indicators to chart", options=list(evds.SERIES), default=list(evds.SERIES),
                format_func=lambda code: evds.SERIES[code],
            )
            if not selected:
                st.caption("Select at least one indicator to display a chart.")
            else:
                with st.grid(2, gap="small"):
                    for code in selected:
                        with st.container(border=True, height="stretch"):
                            st.markdown(f"**{evds.SERIES[code]}**  \n:gray[`{code}`]")
                            line_chart(
                                data[["period", code]], {code: "EVDS source units"}, height=230,
                                alt=f"History of {evds.SERIES[code]} over the loaded range",
                            )
        with table_tab:
            st.dataframe(
                summary, hide_index=True, width="stretch",
                column_config={
                    "series": st.column_config.TextColumn("Code", width="small"),
                    "description": st.column_config.TextColumn("Indicator"),
                    "observations": st.column_config.NumberColumn("Obs.", format="%d", width="small"),
                    "latest_period": st.column_config.DateColumn("Latest period", format="YYYY-MM"),
                    "latest_value": st.column_config.NumberColumn("Latest value", format="localized"),
                    "previous_period": st.column_config.DateColumn("Previous period", format="YYYY-MM"),
                    "previous_value": st.column_config.NumberColumn("Previous value", format="localized"),
                    "absolute_change": st.column_config.NumberColumn("Change", format="localized"),
                },
                alt="Latest value and change for each core series",
            )
            st.dataframe(
                raw, hide_index=True, width="stretch", alt="Raw EVDS observations for the loaded range",
            )
            with st.container(horizontal=True):
                st.download_button(
                    "Observations CSV", data=raw.to_csv(index=False).encode("utf-8-sig"),
                    file_name="evds_data.csv", mime="text/csv", icon=":material/download:",
                )
                st.download_button(
                    "Summary CSV",
                    data=summary.to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8-sig"),
                    file_name="evds_summary.csv", mime="text/csv", icon=":material/download:",
                )

provider_label = PROVIDERS[setup.ai_provider].label if setup.ai_provider in PROVIDERS else setup.ai_provider
with st.container(key="footer", horizontal=True, horizontal_alignment="center", vertical_alignment="center", gap="small"):
    st.caption("Data: CBRT EVDS · Discovery: TCMB MCP · Calculations run locally", width="content")
    with st.popover(
        "About & connections",
        icon=":material/verified_user:" if setup.ready else ":material/info:",
        type="tertiary",
    ):
        st.markdown(
            f"**How it works.** Your question and public series metadata go to **{provider_label}** to choose "
            "series and a formula. Observations are downloaded from EVDS and every calculation "
            "runs locally. Keys stay in your local `.env`."
        )
        with st.container(horizontal=True, gap="small"):
            for ok, label in (
                (setup.evds_key, "EVDS key"),
                (bool(setup.ai_key), f"{provider_label} key"),
                (setup.tcmb_connected, "TCMB"),
                (setup.seasonal is None, "Seasonal adjustment"),
            ):
                st.badge(
                    label, icon=":material/check:" if ok else ":material/close:", color="green" if ok else "red",
                )
        st.caption(f"AI: `{provider_label}` (`{setup.ai_model}`) · Settings folder: `{setup.home}`")
        if st.button("AI & API key settings", icon=":material/tune:", key="open-setup-footer", width="stretch"):
            open_setup_dialog()
        st.caption(
            "TCMB discovery signs in once and then renews itself. Reconnect only if search reports "
            "that sign-in expired; a TCMB page opens in your browser."
        )
        if st.button("Reconnect TCMB", icon=":material/link:", key="footer-reconnect-tcmb", width="stretch"):
            try:
                with st.spinner("Waiting for TCMB sign-in in your browser (up to 3 minutes)…"):
                    evds_mcp.connect()
            except (evds_mcp.MCPError, OSError) as exc:
                st.error(f"TCMB sign-in failed: {exc}")
            else:
                st.success("TCMB connected.", icon=":material/check_circle:")
        st.caption("Or run `evdschat login` in a terminal.")
