"""Supported LLM provider definitions for discovery and indicator planning."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    api_key_env: str
    model_env: str
    default_model: str
    suggested_models: tuple[str, ...]
    key_url: str
    key_hint: str


PROVIDERS: dict[str, ProviderSpec] = {
    "openai": ProviderSpec(
        id="openai",
        label="OpenAI",
        api_key_env="OPENAI_API_KEY",
        model_env="OPENAI_MODEL",
        default_model="gpt-6-luna",
        suggested_models=("gpt-6-luna", "gpt-5.4", "gpt-5.4-mini", "gpt-4.1"),
        key_url="https://platform.openai.com/api-keys",
        key_hint="Uses the Responses API with store=false.",
    ),
    "gemini": ProviderSpec(
        id="gemini",
        label="Google Gemini",
        api_key_env="GEMINI_API_KEY",
        model_env="GEMINI_MODEL",
        default_model="gemini-3.8-flash",
        suggested_models=("gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.6-flash", "gemini-2.5-flash"),
        key_url="https://aistudio.google.com/apikey",
        key_hint="Uses the Gemini Interactions API with store=false.",
    ),
    "anthropic": ProviderSpec(
        id="anthropic",
        label="Anthropic Claude",
        api_key_env="ANTHROPIC_API_KEY",
        model_env="ANTHROPIC_MODEL",
        default_model="claude-sonnet-4-6",
        suggested_models=("claude-sonnet-4-6", "claude-opus-4-6", "claude-haiku-4-5"),
        key_url="https://console.anthropic.com/settings/keys",
        key_hint="Uses the Anthropic Messages API with tool-enforced schemas.",
    ),
    "mistral": ProviderSpec(
        id="mistral",
        label="Mistral",
        api_key_env="MISTRAL_API_KEY",
        model_env="MISTRAL_MODEL",
        default_model="mistral-large-latest",
        suggested_models=("mistral-large-latest", "mistral-medium-latest", "mistral-small-latest"),
        key_url="https://console.mistral.ai/api-keys",
        key_hint="Uses the Mistral Chat Completions API.",
    ),
}

PROVIDER_ALIASES = {
    "claude": "anthropic",
    "google": "gemini",
}


def normalize_provider_id(value: str | None) -> str:
    raw = (value or "openai").strip().lower() or "openai"
    return PROVIDER_ALIASES.get(raw, raw)


def active_provider_id() -> str:
    return normalize_provider_id(os.environ.get("AI_PROVIDER", "openai"))


def get_provider(provider_id: str | None = None) -> ProviderSpec:
    resolved = active_provider_id() if provider_id is None else normalize_provider_id(provider_id)
    if resolved not in PROVIDERS:
        supported = ", ".join(PROVIDERS)
        raise ValueError(f"Unsupported AI provider: {resolved}. Choose one of: {supported}.")
    return PROVIDERS[resolved]


def active_model(provider_id: str | None = None) -> str:
    spec = get_provider(provider_id)
    value = os.environ.get(spec.model_env, "").strip()
    return value or spec.default_model
