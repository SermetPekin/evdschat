"""Streamlit entry point. Run with: evdschat app (or evdschat notebook)."""

import os
from urllib.parse import urlparse

import streamlit as st

from evdschat import config, evds_mcp, paths
from evdschat.indicator_ui import render_indicator_panel
from evdschat.notebook_ui import render_notebook_panel
from evdschat.providers import PROVIDERS, active_model, get_provider


st.set_page_config(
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
    .st-key-playground_code textarea { font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 0.9rem; line-height: 1.55; }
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
        elif current.evds_key and st.button(
            "Use Formula playground",
            type="secondary",
            icon=":material/code:",
            key="setup-use-playground",
            help="Skip TCMB MCP / AI for now and run EVDS ticker formulas directly.",
        ):
            st.session_state["playground_open"] = True
            st.session_state.pop("playground-expander", None)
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
                    st.caption(
                        "Next: connect the TCMB series catalog in Step 3 for AI search — "
                        "or close this dialog to use Formula playground and Saved indicators right now."
                    )

    st.markdown("**3 · TCMB series catalog (one-time sign-in, AI search only)**")
    st.caption(
        "Opens the official TCMB OAuth page in your browser so the AI assistant can browse public series metadata. "
        "Formula playground, Write your own formula, and Saved indicators do not need this step."
    )
    tcmb_label = "Reconnect TCMB catalog" if current.tcmb_connected else "Connect TCMB catalog"
    if st.button(tcmb_label, icon=":material/link:", key="setup-connect-tcmb", width="stretch"):
        try:
            with st.spinner("Connecting to TCMB (browser sign-in opens if reachable)…"):
                evds_mcp.connect()
        except (evds_mcp.MCPError, ValueError, RuntimeError, OSError) as exc:
            st.error(f"TCMB sign-in failed: {exc}")
            st.caption("If no browser tab opened on this machine, run `evdschat login` in a terminal.")
        else:
            st.success("TCMB connected.", icon=":material/check_circle:")
            if config.status().ready:
                st.rerun()


setup = config.status()
_dialog_opened = False


def open_setup_dialog() -> None:
    global _dialog_opened
    if not _dialog_opened:
        _dialog_opened = True
        _setup_dialog()


def _render_setup_banner(*, auto_open_dialog: bool) -> None:
    if setup.ready:
        return
    if auto_open_dialog and not st.session_state.get("onboarding_seen"):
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
            if setup.evds_key and auto_open_dialog and st.button(
                "Formula playground",
                icon=":material/code:",
                type="secondary",
                key="banner-open-playground",
                help="Run EVDS ticker formulas directly without TCMB MCP or AI.",
            ):
                st.session_state["playground_open"] = True
                st.session_state.pop("playground-expander", None)
                st.rerun()
            if st.button("Finish setup", type="primary", icon=":material/tune:", key="open-setup-banner"):
                open_setup_dialog()
        if setup.evds_key:
            st.caption(
                "Your EVDS key is set — Formula playground, Notebook Formula cells, and Saved indicators already work "
                "without TCMB MCP or AI. Finish connecting to enable AI search."
            )
        else:
            st.caption("Enter your keys in Setup (or run `evdschat setup` in a terminal). Keys stay in your local `.env`.")


def _render_footer() -> None:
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
                    with st.spinner("Connecting to TCMB (browser sign-in opens if reachable)…"):
                        evds_mcp.connect()
                except (evds_mcp.MCPError, ValueError, RuntimeError, OSError) as exc:
                    st.error(f"TCMB sign-in failed: {exc}")
                else:
                    st.success("TCMB connected.", icon=":material/check_circle:")
            st.caption("Or run `evdschat login` in a terminal.")


def _search_page() -> None:
    if st.session_state.get("has_searched"):
        with st.container(key="hero_compact", horizontal_alignment="center"):
            st.title("EVDS:primary[Chat]", anchor=False, text_alignment="center")
    else:
        with st.container(key="hero", horizontal_alignment="center"):
            st.title("EVDS:primary[Chat]", anchor=False, text_alignment="center")
            st.markdown(":gray[Ask about the economy. Get the number, the chart and the sources.]", text_alignment="center")

    _render_setup_banner(auto_open_dialog=True)
    render_indicator_panel(
        None,
        setup=setup,
        open_setup=open_setup_dialog,
    )
    _render_footer()


def _notebook_page() -> None:
    with st.container(key="hero_compact", horizontal_alignment="center"):
        st.title("EVDS:primary[Notebook]", anchor=False, text_alignment="center")
    _render_setup_banner(auto_open_dialog=False)
    render_notebook_panel(
        setup=setup,
        open_setup=open_setup_dialog,
    )
    _render_footer()


_start_in_notebook = os.environ.get("EVDSCHAT_START_PAGE", "").strip().lower() == "notebook"
_current_page = st.navigation(
    [
        st.Page(
            _search_page,
            title="Search",
            icon=":material/search:",
            url_path="search",
            default=not _start_in_notebook,
            help=(
                "Ask a question about the Turkish economy, run quick EVDS formulas in Formula playground, "
                "and monitor saved indicators."
            ),
        ),
        st.Page(
            _notebook_page,
            title="Notebook",
            icon=":material/menu_book:",
            url_path="notebook",
            default=_start_in_notebook,
            help=(
                "Jupyter-style sequential research workspace: combine AI Question, Formula, Note, and "
                "Saved indicator cells with cell chaining and .ipynb / Markdown export."
            ),
        ),
    ],
    position="top",
)
_current_page.run()
