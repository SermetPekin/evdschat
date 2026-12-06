# CLAUDE.md

Guidance for Claude Code when working in this repository. `README.md` is the detailed,
user-facing spec (behavioural guarantees, limits, data rules). Keep it in sync when behaviour changes.

## What this is

EVDSChat: a Streamlit dashboard + CLI for Turkish macro data from the CBRT **EVDS** service.
- Observations are fetched via `evdspy` (needs `EVDS_API_KEY`).
- Series *discovery* goes through TCMB's official **EVDS MCP server** (OAuth, tokens in `.evds-mcp/`).
- **AI planner** (OpenAI, Google Gemini, Anthropic Claude, or Mistral) plans derived indicators from a
  natural-language query; all calculations happen locally. Keep provider-specific code inside
  `providers.py` / `providers_http.py` and the `IndicatorAssistant` / `DiscoveryDriver` protocols rather than
  bypassing them.
- Distributed as a pip/pipx package (`evdschat app`); users bring their own keys.

## Commands

```bash
source .venv/bin/activate
python -m pip install -e .                       # install (Python >= 3.11)
evdschat app                                # dashboard (127.0.0.1 only; --port/--host)
evdschat setup | login | status             # keys -> .env (0600), TCMB OAuth, config check
evdschat update --series CODE --start 2020-01-01  # export specified EVDS series -> CSVs (bare `--start` still works)
evdschat refresh-saved --start 2015-01-01   # recalculate all saved plans (cron)
evdschat prune-runs --keep 3 [--dry-run]    # prune older cached runs under data/indicator_runs/
python -m unittest discover -s tests -v          # full test suite (~107 tests, ~5s)
python -m unittest tests.test_calculation -v     # single module
python -m unittest tests.test_calculation.SomeTestCase.test_name
```

Tests use `unittest` (not pytest style), mock all network/API calls, and need no keys. Dashboard tests use
`streamlit.testing.v1.AppTest` against `src/evdschat/app/dashboard.py`.
For live checks run the app headless with `--server.enableAgentApi=true` on a spare port; the first page load
makes no AI/EVDS calls, but Search/Refine/Recalculate buttons do (paid API / network) — ask before triggering them.

## Layout and data flow

`src/evdschat/app/dashboard.py` (Streamlit entry point, launched by `cli._app`) renders the search-first
home page via `indicator_ui.render_indicator_panel`. Its theme is script-level config in `app/.streamlit/config.toml` (shipped as package data).

Package `src/evdschat/`:
- `evds.py` — evdspy wrapper: `fetch_series` (delegating pagination, period-start date normalization,
  and optional server-side aggregation with `align_start_date=True` to `evdspy>=2.4.1`, while translating
  `EvdsError` subclasses to sanitized `ValueError`/`RuntimeError`), `fetch_series_metadata` (`evdspy.get_metadata`
  with no observation download), `normalize_series`, `summarize_series`, `update` (CLI export).
- `cli.py` / `__main__.py` — `evdschat` subcommands. `paths.py` resolves the settings folder
  (`EVDSCHAT_HOME` → cwd with `.env`/`.evds-mcp` → `~/.evdschat`) for `.env`, tokens and `data/`;
  never hardcode `Path("data")` or cwd-relative paths. `config.py` — `setup` wizard and presence-only `status()`.
- `evds_mcp.py` — MCP client, OAuth (PKCE, file token storage with owner-only perms), `open_session`, `login`.
  Only `list_categories` / `list_datagroups` / `list_series` are allowed (`DISCOVERY_TOOLS`).
- `providers.py` / `providers_http.py` — supported LLM provider specs (`openai`, `gemini`, `anthropic`, `mistral`)
  and zero-extra-dependency `httpx2` REST adapters.
- `discovery.py` — provider-neutral `DiscoverySession` / `DiscoveryDriver` / `run_discovery_session`
  (allowlist, budgets, caching, metadata parsing, provenance) + OpenAI, Gemini, Claude, and Mistral drivers → `DiscoveryResult`
  of `DiscoveredSeries` (with unit/frequency *origin* tracking; `enrich_series_metadata` falls back to evdspy metadata).
- `engine_tools.py` — read-only planner tools (`inspect_sources`, `describe_alignment`, `validate_plan`,
  `get_series_metadata`), `PLAN_SCHEMA`, and targeted GDP-basis validation.
- `ai.py` — `IndicatorAssistant` protocol + OpenAI, Gemini, Anthropic Claude, and Mistral assistants;
  `discover_series`, `plan_indicator`, `suggest_indicator`; returns `Indicator` or `IndicatorNeedsData`.
- `workflow.py` — `run_indicator_request`: up to 3 discovery→plan passes, then `calculate_indicator`.
  `run_followup` revises a result (`Conversation`): re-plans with its verified sources plus a `revision`
  context first, and only searches (seeded with existing sources) if the planner reports `missing_sources`.
- `indicators.py` — `SeriesInput`, `OutputSeries`, `CalculationPlan` (single or multi-series 2–6 lines),
  `Indicator`; restricted AST formula language (`series("CODE")`, numbers, `+ - * /`, calendar `TIME_FUNCTIONS`:
  `lag`, `pct_change`, `rolling_mean`, `rolling_sum`, `rebase`, `real`, and `sa`/`trend`); lookback/base-date
  helpers; SQLite save/update/delete/pin/latest-run-index/import/export.
  Adding a function means updating: `TIME_FUNCTIONS`, `evaluate_formula`, `formula_lookback`,
  `calculation.validate_calculation` (unit dimensions), the planner prompts in `ai.py`/`discovery.py`,
  `engine_tools.describe_alignment` rules, the editor caption in `indicator_ui.py`, and README.
- `calculation.py` — unit normalization/currency/count/physical dimensions, frequency alignment, `calculate_indicator`;
  writes staged run dirs under `data/indicator_runs/<uuid>/`.
- `dsl.py` (re-exported in `__init__.py`) — public Python API: lazy `Expr` builders (`series` with optional
  `agg="last"|"mean"|"sum"|"none"`, `lag`, `pct_change`, `rolling_mean`, `rolling_sum`, `rebase`, `real`,
  `sa`, `trend`), AST multi-line block parser (`parse_dsl`/`parse_formulas`), zero-AI local `calc(...)`
  (explicit aggregation required on downsampling, never silent `"last"`), and AI-assisted `ask(...)`.
- `turkish_calendar.py` / `seasonal.py` — Turkish working-day, national-holiday, and Ramazan/Kurban Bayramı
  moving-holiday regressors passed to JDemetra+ (`demetrapy`) TRAMO/SEATS & X13, with automatic JDK detection.
- `stats.py` — deterministic, gap-aware macro momentum, YoY, SAAR, acceleration and historical rank stats.
- `saved.py` — reload the latest matching run from disk (`latest_run` via O(1) SQLite `latest_run` index
  with directory-scan fallback; `load_run`), `prune_runs`, and `refresh_all` for the CLI.
- `compare.py` — join indicators on period (no filling), optional indexing to 100.
- `report.py` — methodology report (HTML/Markdown), Excel workbook, standalone deterministic Python script (`.py`),
  and Jupyter notebook (`.ipynb`) for a `CalculationResult`.
- `charts.py` — the single ECharts line-chart helper used everywhere (keep one chart engine per page).
- `indicator_ui.py` — Streamlit UI: search composer, single & multi-series result cards (with Stats tab,
  raw-vs-adjusted toggle, Seasonality Bayram calendar toggle), follow-ups, downloads (lazy callables),
  pinned Macro Monitor board, saved library (lazy expanders, ⋮ menu, edit/delete dialogs, import/export),
  compare, formula editor.

Local state (gitignored): `.env`, `.evds-mcp/` (OAuth tokens), `data/` (`indicators.sqlite3`, run outputs, CSVs).
Theme lives in `app/.streamlit/config.toml`; the CSS in `dashboard.py` is layout/composer styling only and targets
`.st-key-<key>` classes.

## Invariants — do not break

- **Never use Python `eval`** for formulas; extend the AST validator/evaluator in `indicators.py`.
- **No fabricated data**: no interpolation, forward-fill or upsampling; only complete calendar target
  periods are calculated; missing data fails or is shown as unavailable with explicit warnings.
- **Never guess units**: unknown units stop calculation. Monetary scaling (million USD → USD, thousand TL → TRY)
  is done locally; formulas must not repeat it.
- **AI never sees observations, credentials, files or shell**. Only allowlisted public metadata goes to OpenAI;
  `store=False`; no automatic retries; consent is required (`ai._validate_request`).
- Series codes used in plans must come from preceding MCP discovery results (provenance checks).
- `evdspy>=2.4.1` resolves `EVDS_API_KEY` lazily per request from `os.environ`; never pass the key to evdspy explicitly.
- Exports are validated before replacing existing files; run directories are staged then published.
- Secrets: never read/print/commit `.env` or `.evds-mcp/*`. The app binds to 127.0.0.1 by default because it
  spends the user's API keys; don't change that default.

## Conventions

- Frozen dataclasses with `__post_init__` validation; user-visible errors are `ValueError`/`RuntimeError`
  subclasses (`AIError`, `MCPError`) without raw API bodies.
- EVDS frequency names are Turkish (`AYLIK`, `ÜÇ AYLIK`, ...) mapped in `calculation.FREQUENCIES`.
- Search budgets are env-configurable: `EVDS_MCP_MAX_MODEL_TURNS` (2–128, default 32),
  `EVDS_MCP_MAX_TOOL_CALLS` (2–256, default 64); model via `OPENAI_MODEL` (see `.env.example`).
- Add/adjust tests in `tests/test_<module>.py` alongside changes; mock OpenAI, MCP and evdspy.
