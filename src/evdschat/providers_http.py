"""Zero-extra-dependency httpx2 REST adapters for Gemini, Anthropic Claude, and Mistral."""

import json
import os
from dataclasses import dataclass
from typing import Any

import httpx2


REQUEST_TIMEOUT = 45.0


class ProviderRequestError(RuntimeError):
    """Sanitized HTTP/protocol failure from an LLM provider (no keys or raw error bodies)."""


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    arguments: str | dict[str, Any]


def extract_json_object(raw: dict[str, Any] | str) -> dict[str, Any]:
    """Parse a JSON object directly or from a fenced ```json block."""
    if isinstance(raw, dict):
        return raw
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object.")
    return parsed


def _http_error(provider_label: str, status_code: int) -> ProviderRequestError:
    if status_code in (401, 403):
        return ProviderRequestError(f"{provider_label} authentication failed. Check your local API key.")
    if status_code == 429:
        return ProviderRequestError(f"{provider_label} rate limit or quota reached. Check your account and try later.")
    return ProviderRequestError(f"{provider_label} request failed (HTTP {status_code}). Check model access and connectivity.")


def post_json_sync(url: str, headers: dict[str, str], payload: dict[str, Any], *, provider_label: str) -> dict[str, Any]:
    try:
        with httpx2.Client(timeout=REQUEST_TIMEOUT) as client:
            response = client.post(url, headers=headers, json=payload)
    except httpx2.HTTPError:
        raise ProviderRequestError(f"{provider_label} request failed. Check connectivity and try again.") from None
    if response.status_code >= 400:
        raise _http_error(provider_label, response.status_code)
    try:
        data = response.json()
    except ValueError:
        raise ProviderRequestError(f"{provider_label} returned an invalid JSON response.") from None
    if not isinstance(data, dict):
        raise ProviderRequestError(f"{provider_label} returned an unexpected response shape.")
    return data


async def post_json_async(url: str, headers: dict[str, str], payload: dict[str, Any], *, provider_label: str) -> dict[str, Any]:
    try:
        async with httpx2.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            response = await client.post(url, headers=headers, json=payload)
    except httpx2.HTTPError:
        raise ProviderRequestError(f"{provider_label} request failed. Check connectivity and try again.") from None
    if response.status_code >= 400:
        raise _http_error(provider_label, response.status_code)
    try:
        data = response.json()
    except ValueError:
        raise ProviderRequestError(f"{provider_label} returned an invalid JSON response.") from None
    if not isinstance(data, dict):
        raise ProviderRequestError(f"{provider_label} returned an unexpected response shape.")
    return data


def _require_key(env_name: str, provider_label: str) -> str:
    key = os.environ.get(env_name, "").strip()
    if not key:
        raise ProviderRequestError(f"Set {env_name} in your environment or local .env file before using {provider_label}.")
    return key


# ---------------------------------------------------------------------------
# Gemini Interactions API (v1beta, stateless store=false)
# ---------------------------------------------------------------------------

GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"


def gemini_headers() -> dict[str, str]:
    key = _require_key("GEMINI_API_KEY", "Google Gemini")
    return {"x-goog-api-key": key, "Content-Type": "application/json"}


def gemini_user_step(text: str) -> dict[str, Any]:
    return {"type": "user_input", "content": [{"type": "text", "text": text}]}


def gemini_tool_result_step(name: str, call_id: str, output_text: str) -> dict[str, Any]:
    return {
        "type": "function_result",
        "name": name,
        "call_id": call_id,
        "result": [{"type": "text", "text": output_text}],
    }


def gemini_payload(
    *, model: str, instructions: str, history: list[dict[str, Any]],
    schema: dict[str, Any], tools: list[dict[str, Any]] | None = None,
    limited: bool = False, max_output_tokens: int = 4000,
) -> dict[str, Any]:
    generation_config: dict[str, Any] = {"max_output_tokens": max_output_tokens}
    payload: dict[str, Any] = {
        "model": model,
        "store": False,
        "system_instruction": instructions,
        "input": list(history),
        "generation_config": generation_config,
        "response_format": {
            "type": "text",
            "mime_type": "application/json",
            "schema": schema,
        },
    }
    if tools and not limited:
        payload["tools"] = [
            {
                "type": "function",
                "name": tool["name"],
                "description": tool.get("description", ""),
                "parameters": tool["parameters"],
            }
            for tool in tools
        ]
        generation_config["tool_choice"] = "auto"
    return payload


def parse_gemini_response(data: dict[str, Any]) -> tuple[list[ToolCallRequest], list[dict[str, Any]], str]:
    status = data.get("status")
    if status and status != "completed":
        raise ProviderRequestError("Google Gemini returned an incomplete response.")
    steps = [step for step in (data.get("steps") or []) if isinstance(step, dict)]
    calls = [
        ToolCallRequest(
            id=str(step.get("id") or f"call-{index}"),
            name=str(step.get("name", "")),
            arguments=step.get("arguments", {}),
        )
        for index, step in enumerate(steps)
        if step.get("type") == "function_call"
    ]
    text = data.get("output_text") or ""
    if not text:
        for step in reversed(steps):
            if step.get("type") == "text" and isinstance(step.get("text"), str) and step["text"].strip():
                text = step["text"]
                break
    if not text:
        for output in reversed(data.get("outputs") or []):
            if isinstance(output, dict) and isinstance(output.get("text"), str) and output["text"].strip():
                text = output["text"]
                break
    return calls, steps, text


# ---------------------------------------------------------------------------
# Anthropic Claude Messages API
# ---------------------------------------------------------------------------

ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_SUBMIT_TOOL = "submit_structured_response"


def anthropic_headers() -> dict[str, str]:
    key = _require_key("ANTHROPIC_API_KEY", "Anthropic Claude")
    return {
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }


def anthropic_payload(
    *, model: str, instructions: str, messages: list[dict[str, Any]],
    schema: dict[str, Any], tools: list[dict[str, Any]] | None = None,
    limited: bool = False, max_tokens: int = 4096,
) -> dict[str, Any]:
    submit_tool = {
        "name": ANTHROPIC_SUBMIT_TOOL,
        "description": "Return the final structured JSON result matching the required schema.",
        "input_schema": schema,
    }
    if not tools or limited:
        all_tools = [submit_tool]
        tool_choice: dict[str, Any] = {"type": "tool", "name": ANTHROPIC_SUBMIT_TOOL}
    else:
        all_tools = [
            {
                "name": tool["name"],
                "description": tool.get("description", ""),
                "input_schema": tool["parameters"],
            }
            for tool in tools
        ] + [submit_tool]
        tool_choice = {"type": "auto"}
    return {
        "model": model,
        "max_tokens": max_tokens,
        "system": instructions,
        "messages": list(messages),
        "tools": all_tools,
        "tool_choice": tool_choice,
    }


def parse_anthropic_response(data: dict[str, Any]) -> tuple[list[ToolCallRequest], list[dict[str, Any]], dict[str, Any] | str | None]:
    content = [block for block in (data.get("content") or []) if isinstance(block, dict)]
    tool_uses = [block for block in content if block.get("type") == "tool_use"]
    final_payload: dict[str, Any] | str | None = None
    calls: list[ToolCallRequest] = []
    for index, block in enumerate(tool_uses):
        name = str(block.get("name", ""))
        if name == ANTHROPIC_SUBMIT_TOOL:
            raw_input = block.get("input")
            if isinstance(raw_input, dict):
                final_payload = raw_input
        else:
            calls.append(ToolCallRequest(
                id=str(block.get("id") or f"call-{index}"),
                name=name,
                arguments=block.get("input", {}),
            ))
    if calls:
        return calls, content, None
    if final_payload is not None:
        return [], content, final_payload
    texts = [str(block.get("text", "")) for block in content if block.get("type") == "text"]
    joined = "\n".join(item for item in texts if item.strip()).strip()
    return [], content, joined or None


def anthropic_tool_results_message(results: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": output}
            for call_id, output in results
        ],
    }


# ---------------------------------------------------------------------------
# Mistral Chat Completions API
# ---------------------------------------------------------------------------

MISTRAL_CHAT_URL = "https://api.mistral.ai/v1/chat/completions"


def mistral_headers() -> dict[str, str]:
    key = _require_key("MISTRAL_API_KEY", "Mistral")
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def mistral_payload(
    *, model: str, instructions: str, messages: list[dict[str, Any]],
    schema: dict[str, Any], schema_name: str, tools: list[dict[str, Any]] | None = None,
    limited: bool = False, max_tokens: int = 4096,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": instructions}, *messages],
    }
    if tools and not limited:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool["parameters"],
                },
            }
            for tool in tools
        ]
        payload["tool_choice"] = "auto"
    else:
        if tools and limited:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool.get("description", ""),
                        "parameters": tool["parameters"],
                    },
                }
                for tool in tools
            ]
            payload["tool_choice"] = "none"
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "schema": schema,
                "strict": True,
            },
        }
    return payload


def parse_mistral_response(data: dict[str, Any]) -> tuple[list[ToolCallRequest], dict[str, Any], str]:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise ProviderRequestError("Mistral returned no response choices.")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ProviderRequestError("Mistral returned an invalid message format.")
    raw_calls = message.get("tool_calls") or []
    calls: list[ToolCallRequest] = []
    for index, call in enumerate(raw_calls):
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        calls.append(ToolCallRequest(
            id=str(call.get("id") or f"call-{index}"),
            name=str(function.get("name", "")),
            arguments=function.get("arguments", "{}"),
        ))
    content = message.get("content")
    text = content if isinstance(content, str) else ""
    assistant_message: dict[str, Any] = {"role": "assistant", "content": text}
    if raw_calls:
        assistant_message["tool_calls"] = raw_calls
    return calls, assistant_message, text
