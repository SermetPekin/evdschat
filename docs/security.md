# Security, Privacy & Guarantees

EVDSChat is designed as a **local-first** analytics workbench: you bring your own API keys, and your economic observations never leave your computer.

## Privacy Boundary

| Data | Stays Local | Sent to AI Provider |
| --- | :---: | :---: |
| EVDS observations & calculated numbers | **Yes** | Never |
| `EVDS_API_KEY`, `.env`, `.evds-mcp/` OAuth tokens | **Yes** | Never |
| Local files, SQLite database, shell, environment | **Yes** | Never |
| Your economic question + allowlisted public EVDS metadata | Yes | Only when you run Search / `ask()` |

- **Zero-AI mode**: `evdschat.calc(...)`, `evdschat update`, `evdschat refresh-saved`, and the dashboard's saved-indicator recalculations make **zero** AI provider requests.
- **No automatic retries**: Provider/network errors are never retried automatically (preventing unexpected charges) and are surfaced without raw API error bodies or credentials.
- **Stateless requests**: OpenAI requests set `store=False`.

## Restricted AST Formula Sandbox (Never `eval`)

Both AI-planned formulas and user-written formulas in `evdschat.calc(...)` are validated and executed through a strict Python `ast` walker (`indicators.py`) — Python `eval` / `exec` is **never** called.

- Only numbers, parentheses, `+ - * /`, unary `+/-`, `series("CODE")`, and the allowlisted calendar/seasonal functions (`lag`, `pct_change`, `rolling_mean`, `rolling_sum`, `rebase`, `real`, `sa`, `trend`) are accepted.
- Imports, attribute access, indexing, comprehensions, powers (`**`), arbitrary function calls, and overly complex expressions (`> 150` AST nodes) are rejected before execution.
- Division by zero and numeric overflow produce `NaN` with explicit warnings rather than crashing or silently substituting values.

## Credential & Network Hygiene

- **Owner-only permissions**: `.env` and `.evds-mcp/` OAuth token files are written with `0600` permissions on POSIX systems and excluded via `.gitignore`.
- **Loopback-only by default**: `evdschat app` binds to `127.0.0.1`. Browser-based editing of `.env` in the Setup dialog is enforced to work only on `127.0.0.1` / `localhost` / `::1`, and stored keys are never echoed back into the UI.
- **TCMB OAuth PKCE**: `evdschat login` uses PKCE with a state-checked loopback callback on `127.0.0.1:3039` and a 3-minute timeout.
