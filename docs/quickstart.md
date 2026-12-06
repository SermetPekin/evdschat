# Quickstart & Setup

EVDSChat requires **Python 3.11 or newer**. It works both as an interactive local web dashboard (`evdschat app`) and as a Python library (`evdschat.calc`, `evdschat.ask`).

## Installation

::::{tab-set}

:::{tab-item} pipx (Recommended for the App)
```bash
pipx install evdschat
evdschat app
```
`pipx` keeps EVDSChat isolated in its own environment while exposing the `evdschat` command globally.
:::

:::{tab-item} pip (Python Projects & Notebooks)
```bash
python -m pip install evdschat
```
:::

:::{tab-item} From Source (Development)
```bash
git clone https://github.com/SermetPekin/evdschat.git
cd evdschat
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```
:::

::::

## First-Run Configuration

Run the interactive wizard in your browser (`evdschat app`) or in your terminal:

```bash
evdschat setup
```

You will configure up to three items depending on how you use EVDSChat:

| Credential | Required for | Where to get it |
| --- | --- | --- |
| **EVDS API key** (`EVDS_API_KEY`) | Everything (`calc`, CLI `update`, dashboard) | Free registration at [CBRT EVDS](https://evds3.tcmb.gov.tr/login) |
| **AI provider & key** | Natural-language search (`evdschat app`, `evdschat.ask`) | OpenAI, Google Gemini, Anthropic Claude, or Mistral |
| **TCMB catalog sign-in** | Automatic series discovery via TCMB MCP | One-time browser OAuth via `evdschat login` |

:::{tip}
**Using `evdschat.calc(...)` or `evdschat update` only?**
You only need `EVDS_API_KEY`. No AI API key and no TCMB OAuth login are required for deterministic formula evaluation.
:::

### Supported AI Providers

Choose your preferred provider in the **Setup & AI settings** dialog or in `.env`:

| Provider | `AI_PROVIDER` | Key environment variable | Model variable | Default model |
| --- | --- | --- | --- | --- |
| OpenAI | `openai` | `OPENAI_API_KEY` | `OPENAI_MODEL` | `gpt-6-luna` |
| Google Gemini | `gemini` | `GEMINI_API_KEY` | `GEMINI_MODEL` | `gemini-3.8-flash` |
| Anthropic Claude | `anthropic` | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` | `claude-sonnet-4-6` |
| Mistral | `mistral` | `MISTRAL_API_KEY` | `MISTRAL_MODEL` | `mistral-large-latest` |

### Connecting TCMB Series Discovery (EVDS MCP)

```bash
evdschat login
```

This opens TCMB's official OAuth authorization page in your browser using PKCE and a state-checked loopback callback on `127.0.0.1:3039`. Tokens are saved locally under `.evds-mcp/` with owner-only permissions (`0600`) and are refreshed automatically — they are never sent to any AI provider.

## Verifying Your Setup

Run `evdschat status` at any time to see where settings live and whether each component (including Java + `demetrapy` for seasonal adjustment) is ready:

```bash
evdschat status
```

```text
Settings folder : /Users/you/.evdschat
EVDS API key    : ok
AI provider     : OpenAI (gpt-6-luna)
AI API key      : ok
TCMB discovery  : connected
Seasonal adj.   : ready (demetrapy + Java)
```

## Where Settings & Data Live

EVDSChat resolves its settings folder in this order:

1. `EVDSCHAT_HOME` environment variable, if set
2. Current working directory, if it already contains `.env` or `.evds-mcp/` (development checkouts)
3. `~/.evdschat` otherwise

| Path | Contents |
| --- | --- |
| `.env` | Local API keys and selected AI provider/model (`0600` permissions) |
| `.evds-mcp/` | TCMB MCP OAuth client registration and tokens |
| `data/indicators.sqlite3` | Saved indicator definitions, pins, and latest-run index |
| `data/indicator_runs/` | Staged run directories (native CSVs, aligned inputs, indicator values, `definition.json`, `research.json`) |
