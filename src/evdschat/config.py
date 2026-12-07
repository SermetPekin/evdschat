"""First-run setup and connection status, shared by the CLI and the dashboard."""

import getpass
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import set_key

from evdschat import paths
from evdschat.providers import PROVIDERS, active_model, active_provider_id, get_provider


@dataclass(frozen=True)
class Status:
    home: str
    evds_key: bool
    openai_key: bool
    tcmb_connected: bool
    seasonal: str | None = None  # None = seasonal adjustment ready; otherwise why not (optional feature)
    ai_provider: str = "openai"
    ai_key: bool | None = None
    ai_model: str = "gpt-6-luna"
    provider_keys: tuple[tuple[str, bool], ...] = ()

    def __post_init__(self) -> None:
        if self.ai_key is None:
            object.__setattr__(self, "ai_key", self.openai_key if self.ai_provider == "openai" else False)

    @property
    def evds_ready(self) -> bool:
        """Enough to run Formula playground, manual formulas, and saved indicators without AI or TCMB MCP."""
        return bool(self.evds_key)

    @property
    def ready(self) -> bool:
        return bool(self.evds_key and self.ai_key and self.tcmb_connected)

    def has_provider_key(self, provider_id: str) -> bool:
        for name, configured in self.provider_keys:
            if name == provider_id:
                return configured
        if provider_id == "openai":
            return self.openai_key
        if provider_id == self.ai_provider:
            return bool(self.ai_key)
        return False


def status() -> Status:
    """Presence checks only; never returns or prints secret values."""
    provider_id = active_provider_id()
    provider_keys = tuple(
        (pid, bool(os.environ.get(spec.api_key_env, "").strip()))
        for pid, spec in PROVIDERS.items()
    )
    key_map = dict(provider_keys)
    try:
        model = active_model(provider_id)
    except ValueError:
        model = os.environ.get("OPENAI_MODEL", "").strip() or "gpt-6-luna"
    return Status(
        home=str(paths.home()),
        evds_key=bool(os.environ.get("EVDS_API_KEY", "").strip()),
        openai_key=key_map.get("openai", False),
        tcmb_connected=(paths.credentials_dir() / "tokens.json").is_file(),
        seasonal=_seasonal_reason(),
        ai_provider=provider_id,
        ai_key=key_map.get(provider_id, False),
        ai_model=model,
        provider_keys=provider_keys,
    )


def _seasonal_reason() -> str | None:
    from evdschat.seasonal import unavailable_reason

    return unavailable_reason()


def _clean_env_value(value: str, label: str) -> str:
    cleaned = value.strip()
    if any(char in cleaned for char in ("\n", "\r", "\x00")):
        raise ValueError(f"{label} must not contain newline or control characters.")
    return cleaned


def save_settings(
    *,
    evds_api_key: str | None = None,
    ai_provider: str | None = None,
    ai_keys: Mapping[str, str] | None = None,
    ai_models: Mapping[str, str] | None = None,
    env_path: Path | None = None,
) -> Path:
    """Persist local keys and provider preferences to `.env` (0600) and update `os.environ`."""
    env = env_path or paths.env_file()
    env.parent.mkdir(parents=True, exist_ok=True)
    if not env.exists():
        env.touch(mode=0o600)
    if os.name == "posix":
        env.chmod(0o600)

    if ai_provider is not None:
        spec = get_provider(ai_provider)
        set_key(env, "AI_PROVIDER", spec.id, quote_mode="never")
        os.environ["AI_PROVIDER"] = spec.id
        if not os.environ.get(spec.model_env, "").strip():
            set_key(env, spec.model_env, spec.default_model, quote_mode="never")
            os.environ[spec.model_env] = spec.default_model

    if evds_api_key is not None:
        cleaned = _clean_env_value(evds_api_key, "EVDS API key")
        if cleaned:
            set_key(env, "EVDS_API_KEY", cleaned, quote_mode="never")
            os.environ["EVDS_API_KEY"] = cleaned

    if ai_keys:
        for provider_id, raw_key in ai_keys.items():
            spec = get_provider(provider_id)
            cleaned = _clean_env_value(raw_key, f"{spec.label} API key")
            if cleaned:
                set_key(env, spec.api_key_env, cleaned, quote_mode="never")
                os.environ[spec.api_key_env] = cleaned

    if ai_models:
        for provider_id, raw_model in ai_models.items():
            spec = get_provider(provider_id)
            cleaned = _clean_env_value(raw_model, f"{spec.label} model")
            if cleaned:
                set_key(env, spec.model_env, cleaned, quote_mode="never")
                os.environ[spec.model_env] = cleaned

    if os.name == "posix":
        env.chmod(0o600)
    return env


def run_setup(*, prompt=getpass.getpass, ask=input) -> int:
    """Interactively store keys in the local `.env` (owner-only), then offer the TCMB login."""
    env = paths.env_file()
    provider_id = active_provider_id()
    spec = get_provider(provider_id) if provider_id in PROVIDERS else get_provider("openai")
    print(f"EVDSChat settings: {env}")
    print("Keys are stored only in this file. Leave a field empty to keep the current value.\n")

    evds_current = "set" if os.environ.get("EVDS_API_KEY", "").strip() else "not set"
    evds_value = prompt(
        f"EVDS API key ({evds_current}; get one at https://evds3.tcmb.gov.tr/login): "
    ).strip()

    ai_current = "set" if os.environ.get(spec.api_key_env, "").strip() else "not set"
    ai_value = prompt(
        f"{spec.label} API key ({ai_current}; get one at {spec.key_url}): "
    ).strip()

    save_settings(
        evds_api_key=evds_value or None,
        ai_provider=spec.id,
        ai_keys={spec.id: ai_value} if ai_value else None,
        env_path=env,
    )
    if ask("\nConnect TCMB series discovery now? A TCMB page opens in your browser. [Y/n] ").strip().lower() in {"", "y", "yes"}:
        from evdschat.evds_mcp import login
        if login() != 0:
            return 1
    print("\nSetup complete. Start the app with: evdschat app")
    return 0
