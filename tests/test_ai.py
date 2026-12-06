import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
from openai import APIError, AuthenticationError, RateLimitError

from evdschat.ai import (
    AIError,
    AnthropicIndicatorAssistant,
    GeminiIndicatorAssistant,
    IndicatorNeedsData,
    MistralIndicatorAssistant,
    OpenAIIndicatorAssistant,
    get_assistant,
    suggest_indicator,
)
from evdschat.discovery import DiscoveredSeries, DiscoveryResult, MetadataEvidence
from evdschat.engine_tools import EngineTools
from datetime import date


SERIES = {
    "TP.FDVY01": "A.Varlıklar-Düzey",
    "TP.FDVY12": "B.Yükümlülükler-Düzey",
    "TP.FDVY37": "C.Net Döviz Pozisyonu-Düzey",
    "TP.FDVY38": "D.Kısa Vadeli Varlıklar-Düzey",
    "TP.FDVY39": "E.Kısa Vadeli Yükümlülükler-Düzey",
    "TP.FDVY40": "F.Kısa Vadeli Net Döviz Pozisyonu-Düzey",
}


PROPOSAL = {
    "status": "proposal",
    "message": "",
    "name": "Coverage",
    "formula": '100 * series("TP.FDVY38") / series("TP.FDVY39")',
    "unit": "%",
    "description": "Verify that inputs use matching currency, scale and frequency.",
}

PLAN = {
    "status": "proposal", "message": "", "name": "Assets", "formula": 'series("TP.FDVY01")',
    "unit": "USD", "description": "Canonical dollars.", "target_frequency": "native",
    "inputs": [{"code": "TP.FDVY01", "aggregation": "none"}],
    "assumptions": ["Use verified asset levels.", "Normalize million USD to USD.", "Retain monthly stock periods."],
    "analysis_range": None, "needs_data_reason": None,
}


def plan_response(payload, calls=()):
    return SimpleNamespace(status="completed", output=list(calls), output_text=json.dumps(payload))


def engine_call(name, arguments, call_id):
    payload = {
        "type": "function_call", "name": name, "arguments": json.dumps(arguments),
        "call_id": call_id, "id": f"id-{call_id}",
    }
    return SimpleNamespace(**payload, model_dump=lambda **kwargs: payload)


class AITests(unittest.TestCase):
    def test_wrong_gdp_time_basis_returns_feedback_instead_of_accepting_a_unit_valid_plan(self):
        assets = DiscoveredSeries("TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "Türk lirası", {})
        gdp = DiscoveredSeries("TP.GDP", "Nominal GDP", "bie_gdp", "ÜÇ AYLIK", "bin TL", {})
        draft = {
            **PLAN, "name": "Assets / GDP", "formula": 'series("TP.FDVY01")/series("TP.GDP")',
            "unit": "ratio", "target_frequency": "quarterly",
            "inputs": [{"code": assets.code, "aggregation": "last"}, {"code": gdp.code, "aggregation": "none"}],
        }
        corrected = {
            **draft, "target_frequency": "annual",
            "inputs": [{"code": assets.code, "aggregation": "last"}, {"code": gdp.code, "aggregation": "sum"}],
        }
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("evdschat.ai.OpenAI") as factory:
            client = factory.return_value.__enter__.return_value
            client.responses.create.side_effect = [plan_response(draft), plan_response(corrected)]
            result = OpenAIIndicatorAssistant("test-model").plan_indicator(
                "Assets / yearly GDP", {assets.code: assets, gdp.code: gdp},
            )
        self.assertEqual(result.plan.frequency, "annual")
        feedback = json.loads(client.responses.create.call_args_list[1].kwargs["input"][-1]["content"])
        self.assertIn("yearly GDP", feedback["local_plan_validation_errors"][0])

    def test_calculation_plan_uses_verified_metadata_and_rejects_invented_sources(self):
        source = DiscoveredSeries("TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "milyon ABD doları", {})
        payload = PLAN
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("evdschat.ai.OpenAI") as factory:
            client = factory.return_value.__enter__.return_value
            client.responses.create.return_value = plan_response(payload)
            result = OpenAIIndicatorAssistant("test-model").plan_indicator("Assets", {source.code: source})
            self.assertEqual(result.plan.inputs[0].unit, source.unit)
            sent = client.responses.create.call_args.kwargs
            self.assertEqual(json.loads(sent["input"][0]["content"])["verified_sources"][source.code]["canonical_unit"], "USD")
            self.assertNotIn("test-key", json.dumps(sent))
            self.assertFalse(sent["store"])
            for changes in (
                {"inputs": [{"code": "INVENTED", "aggregation": "none"}]},
                {"unit": "TRY"}, {"inputs": [{"code": source.code, "aggregation": "last"}]},
            ):
                client.responses.create.return_value = plan_response({**payload, **changes})
                with self.subTest(changes=changes), self.assertRaises(AIError):
                    OpenAIIndicatorAssistant("test-model").plan_indicator("Assets", {source.code: source})

    def test_engine_tool_results_and_final_validation_feedback_are_sent_back_for_revision(self):
        source = DiscoveredSeries(
            "TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "milyon ABD doları",
            {"Başlangıç": "01-01-2000", "Bitiş": "01-12-2025", "Notes": "Stock at month end."},
        )
        discovery = DiscoveryResult((source,), "Selected a stock, not a GDP flow.", evidence=(
            MetadataEvidence("list_series", {"datagroup_code": "bie_fdvy"}, "Original MCP explanation and units."),
        ))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("evdschat.ai.OpenAI") as factory:
            client = factory.return_value.__enter__.return_value
            client.responses.create.side_effect = [
                plan_response(None, (engine_call("inspect_sources", {"codes": [source.code]}, "1"),)),
                plan_response({**PLAN, "unit": "TRY"}),
                plan_response(None, (engine_call("validate_plan", PLAN, "2"),)),
                plan_response(PLAN),
            ]
            result = OpenAIIndicatorAssistant("test-model").plan_indicator(
                "Assets", {source.code: source}, start=date(2024, 1, 1), end=date(2025, 12, 31), discovery=discovery,
            )
        self.assertEqual(result.unit, "USD")
        self.assertEqual(result.plan.assumptions, tuple(PLAN["assumptions"]))
        self.assertTrue(any("rejected" in item for item in result.plan.checks))
        self.assertTrue(any("inspect_sources" in item for item in result.plan.checks))
        self.assertIn("economic interpretation remains user-reviewed", result.plan.checks[-1])
        requests = [call.kwargs for call in client.responses.create.call_args_list]
        context = json.loads(requests[0]["input"][0]["content"])
        self.assertEqual(context["requested_range"]["start"], "2024-01-01")
        self.assertEqual(context["discovery"]["message"], discovery.message)
        self.assertEqual(context["discovery"]["evidence"][0]["text"], discovery.evidence[0].text)
        self.assertEqual(context["verified_sources"][source.code]["source_row"], source.source_row)
        inspected = json.loads(requests[1]["input"][-1]["output"])
        self.assertEqual(inspected[source.code]["normalization_factor"], 1_000_000)
        feedback = json.loads(requests[2]["input"][-1]["content"])
        self.assertIn("dimensions", feedback["local_plan_validation_errors"][0])
        self.assertTrue(json.loads(requests[3]["input"][-1]["output"])["valid"])
        self.assertNotIn("test-key", json.dumps(requests, ensure_ascii=False))
        self.assertEqual({tool["name"] for tool in requests[0]["tools"]},
                         {"inspect_sources", "describe_alignment", "validate_plan", "get_series_metadata"})

    def test_planning_budget_is_bounded_and_unknown_engine_tools_are_rejected(self):
        source = DiscoveredSeries("TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "milyon ABD doları", {})
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("evdschat.ai.OpenAI") as factory:
            client = factory.return_value.__enter__.return_value
            client.responses.create.return_value = plan_response({**PLAN, "unit": "TRY"})
            with self.assertRaisesRegex(AIError, "revision budget"):
                OpenAIIndicatorAssistant("test-model").plan_indicator("Assets", {source.code: source})
            self.assertEqual(client.responses.create.call_count, 8)
            self.assertEqual(client.responses.create.call_args.kwargs["tool_choice"], "none")
            client.responses.create.reset_mock()
            client.responses.create.return_value = plan_response(
                None, (engine_call("read_file", {"path": ".env"}, "1"),),
            )
            with self.assertRaisesRegex(AIError, "allowlist"):
                OpenAIIndicatorAssistant("test-model").plan_indicator("Assets", {source.code: source})
            client.responses.create.assert_called_once()

    def test_engine_call_budget_and_evidence_size_are_enforced_without_truncation(self):
        source = DiscoveredSeries("TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "milyon ABD doları", {})
        executed = []
        original = EngineTools.call
        def counted(engine, name, arguments):
            executed.append(name)
            return original(engine, name, arguments)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("evdschat.ai.OpenAI") as factory:
            client = factory.return_value.__enter__.return_value
            client.responses.create.return_value = plan_response(None, (
                engine_call("describe_alignment", {"frequency": "annual"}, "1"),
                engine_call("describe_alignment", {"frequency": "monthly"}, "2"),
            ))
            with patch("evdschat.engine_tools.EngineTools.call", counted):
                with self.assertRaisesRegex(AIError, "budget exhausted"):
                    OpenAIIndicatorAssistant("test-model").plan_indicator("Assets", {source.code: source})
            self.assertEqual(len(executed), 12)
            self.assertEqual(client.responses.create.call_count, 7)
            self.assertEqual(client.responses.create.call_args.kwargs["tool_choice"], "none")
            factory.reset_mock()
            discovery = DiscoveryResult((source,), "Large original evidence.", evidence=(
                MetadataEvidence("list_series", {"datagroup_code": "bie_fdvy"}, "a" * 60_000),
                MetadataEvidence("list_datagroups", {"category_id": 1}, "b" * 60_000),
            ))
            with self.assertRaisesRegex(AIError, "not silently truncated"):
                OpenAIIndicatorAssistant("test-model").plan_indicator("Assets", {source.code: source}, discovery=discovery)
            factory.assert_not_called()

    def test_consent_and_prompt_checks_prevent_requests(self):
        with patch("evdschat.ai.get_assistant") as factory:
            for prompt, consent in (("coverage", False), ("", True), ("x" * 2001, True)):
                with self.subTest(prompt=prompt[:20]), self.assertRaises(AIError):
                    suggest_indicator(prompt, consent=consent)
            factory.assert_not_called()

    def test_missing_key_and_provider_dispatch_are_explicit(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            with self.assertRaisesRegex(AIError, "OPENAI_API_KEY"):
                OpenAIIndicatorAssistant("test-model").suggest_indicator("coverage", SERIES)
        with patch.dict(os.environ, {"AI_PROVIDER": "unknown-provider"}):
            with self.assertRaisesRegex(AIError, "Unsupported AI provider"):
                get_assistant()
        for provider_id, cls in (
            ("openai", OpenAIIndicatorAssistant),
            ("gemini", GeminiIndicatorAssistant),
            ("anthropic", AnthropicIndicatorAssistant),
            ("claude", AnthropicIndicatorAssistant),
            ("mistral", MistralIndicatorAssistant),
        ):
            with patch.dict(os.environ, {"AI_PROVIDER": provider_id}):
                self.assertIsInstance(get_assistant(), cls)

    def test_payload_contains_only_prompt_and_public_catalog_and_validates_proposal(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            with patch("evdschat.ai.OpenAI") as client_class:
                client = client_class.return_value.__enter__.return_value
                client.responses.create.return_value = SimpleNamespace(
                    status="completed", output_text=json.dumps(PROPOSAL)
                )
                result = OpenAIIndicatorAssistant("configured-model").suggest_indicator("coverage", SERIES)
        self.assertEqual(result.formula, PROPOSAL["formula"])
        request = client.responses.create.call_args.kwargs
        self.assertEqual(json.loads(request["input"]), {"request": "coverage", "public_series_catalog": SERIES})
        self.assertNotIn("test-key", json.dumps(request))
        self.assertEqual(request["model"], "configured-model")
        self.assertFalse(request["store"])
        self.assertNotIn("tools", request)
        self.assertEqual(client_class.call_args.kwargs["max_retries"], 0)

    def test_refusal_incomplete_and_invalid_outputs_do_not_create_indicators(self):
        invalid_formula = {**PROPOSAL, "formula": '__import__("os")'}
        cases = (
            ("incomplete", json.dumps(PROPOSAL)), ("completed", ""),
            ("completed", "not-json"), ("completed", "[]"),
            ("completed", json.dumps(invalid_formula)),
            ("completed", json.dumps({**PROPOSAL, "unexpected": "field"})),
            ("completed", json.dumps({**PROPOSAL, "name": ""})),
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            with patch("evdschat.ai.OpenAI") as client_class:
                client = client_class.return_value.__enter__.return_value
                for status, text in cases:
                    client.responses.create.return_value = SimpleNamespace(status=status, output_text=text)
                    with self.subTest(status=status, text=text), self.assertRaises(AIError):
                        OpenAIIndicatorAssistant("test-model").suggest_indicator("coverage", SERIES)

    def test_gdp_and_currency_request_returns_actionable_missing_data_guidance(self):
        message = (
            "Add a verified GDP series and confirm the currency, scaling and GDP period. "
            "If currencies differ, add an exchange-rate series and specify conversion methodology."
        )
        payload = {
            "status": "needs_data", "message": message,
            "name": None, "formula": None, "unit": None, "description": None,
        }
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            with patch("evdschat.ai.OpenAI") as client_class:
                client = client_class.return_value.__enter__.return_value
                client.responses.create.return_value = SimpleNamespace(
                    status="completed", output_text=json.dumps(payload)
                )
                result = OpenAIIndicatorAssistant("test-model").suggest_indicator(
                    "Varlıklar / GSYIH with currency conversion", SERIES
                )
        self.assertEqual(result, IndicatorNeedsData(message))

    def test_invalid_proposals_include_specific_local_validation_reason(self):
        for fields, reason in (
            ({"formula": "", "unit": ""}, "Indicator formula must contain"),
            ({"formula": 'series("GDP")'}, "Unknown source series: GDP"),
            ({"formula": 'series("TP.FDVY01").sum()'}, "Use only"),
        ):
            with self.subTest(fields=fields):
                with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
                    with patch("evdschat.ai.OpenAI") as client_class:
                        client = client_class.return_value.__enter__.return_value
                        client.responses.create.return_value = SimpleNamespace(
                            status="completed", output_text=json.dumps({**PROPOSAL, **fields})
                        )
                        with self.assertRaisesRegex(AIError, reason):
                            OpenAIIndicatorAssistant("test-model").suggest_indicator("ratio", SERIES)

    def test_inconsistent_or_empty_missing_data_guidance_is_rejected(self):
        payload = {
            "status": "needs_data", "message": "Need GDP.",
            "name": None, "formula": None, "unit": None, "description": None,
        }
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            with patch("evdschat.ai.OpenAI") as client_class:
                client = client_class.return_value.__enter__.return_value
                for changes in ({"formula": ""}, {"message": ""}, {"status": "unknown"}):
                    client.responses.create.return_value = SimpleNamespace(
                        status="completed", output_text=json.dumps({**payload, **changes})
                    )
                    with self.subTest(changes=changes), self.assertRaises(AIError):
                        OpenAIIndicatorAssistant("test-model").suggest_indicator("ratio", SERIES)

    def test_provider_errors_do_not_expose_raw_messages_or_credentials(self):
        request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
        cases = (
            AuthenticationError(
                "sensitive-provider-body",
                response=httpx2.Response(401, request=request),
                body=None,
            ),
            RateLimitError(
                "sensitive-provider-body",
                response=httpx2.Response(429, request=request),
                body=None,
            ),
            APIError("sensitive-provider-body", request=request, body=None),
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            with patch("evdschat.ai.OpenAI") as client_class:
                client = client_class.return_value.__enter__.return_value
                for error in cases:
                    client.responses.create.side_effect = error
                    with self.subTest(error=type(error).__name__), self.assertRaises(AIError) as caught:
                        OpenAIIndicatorAssistant("test-model").suggest_indicator("coverage", SERIES)
                    self.assertNotIn("sensitive-provider-body", str(caught.exception))
                    self.assertNotIn("test-key", str(caught.exception))

    def test_gemini_claude_and_mistral_plan_with_tools_and_sanitize_errors(self):
        source = DiscoveredSeries("TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "milyon ABD doları", {})
        cases = (
            (
                "gemini", GeminiIndicatorAssistant("gemini-3.8-flash"), "GEMINI_API_KEY", "gemini-secret",
                [
                    {"status": "completed", "steps": [{"type": "function_call", "id": "c1", "name": "inspect_sources", "arguments": {"codes": [source.code]}}]},
                    {"status": "completed", "steps": [], "output_text": json.dumps(PLAN)},
                ],
            ),
            (
                "anthropic", AnthropicIndicatorAssistant("claude-sonnet-4-6"), "ANTHROPIC_API_KEY", "claude-secret",
                [
                    {"content": [{"type": "tool_use", "id": "c1", "name": "inspect_sources", "input": {"codes": [source.code]}}]},
                    {"content": [{"type": "tool_use", "id": "c2", "name": "submit_structured_response", "input": PLAN}]},
                ],
            ),
            (
                "mistral", MistralIndicatorAssistant("mistral-large-latest"), "MISTRAL_API_KEY", "mistral-secret",
                [
                    {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "inspect_sources", "arguments": json.dumps({"codes": [source.code]})}}]}}]},
                    {"choices": [{"message": {"role": "assistant", "content": json.dumps(PLAN)}}]},
                ],
            ),
        )
        for provider_id, assistant, env_name, secret, responses in cases:
            with self.subTest(provider=provider_id), patch.dict(os.environ, {env_name: secret}):
                with patch("evdschat.providers_http.httpx2.Client") as client_cls:
                    client = client_cls.return_value.__enter__.return_value
                    client.post.side_effect = [
                        httpx2.Response(200, json=body, request=httpx2.Request("POST", "https://example.com"))
                        for body in responses
                    ]
                    result = assistant.plan_indicator("Assets", {source.code: source})
                self.assertEqual(result.unit, "USD")
                self.assertTrue(any("inspect_sources" in check for check in result.plan.checks))
                for call in client.post.call_args_list:
                    self.assertNotIn(secret, json.dumps(call.kwargs["json"]))
                with patch("evdschat.providers_http.httpx2.Client") as client_cls:
                    client = client_cls.return_value.__enter__.return_value
                    client.post.return_value = httpx2.Response(
                        401, text="secret-upstream-body", request=httpx2.Request("POST", "https://example.com")
                    )
                    with self.assertRaises(AIError) as caught:
                        assistant.suggest_indicator("coverage", SERIES)
                    self.assertIn("authentication failed", str(caught.exception))
                    self.assertNotIn("secret-upstream-body", str(caught.exception))
                    self.assertNotIn(secret, str(caught.exception))

    def test_http_assistants_suggest_indicator_validates_proposals_and_missing_keys(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "", "MISTRAL_API_KEY": ""}):
            for assistant, env_name in (
                (GeminiIndicatorAssistant("gemini-3.8-flash"), "GEMINI_API_KEY"),
                (AnthropicIndicatorAssistant("claude-sonnet-4-6"), "ANTHROPIC_API_KEY"),
                (MistralIndicatorAssistant("mistral-large-latest"), "MISTRAL_API_KEY"),
            ):
                with self.assertRaisesRegex(AIError, env_name):
                    assistant.suggest_indicator("coverage", SERIES)
        with patch.dict(os.environ, {"MISTRAL_API_KEY": "m-key"}):
            with patch("evdschat.providers_http.httpx2.Client") as client_cls:
                client = client_cls.return_value.__enter__.return_value
                client.post.return_value = httpx2.Response(
                    200,
                    json={"choices": [{"message": {"role": "assistant", "content": f"```json\n{json.dumps(PROPOSAL)}\n```"}}]},
                    request=httpx2.Request("POST", "https://api.mistral.ai/v1/chat/completions"),
                )
                result = MistralIndicatorAssistant("mistral-large-latest").suggest_indicator("coverage", SERIES)
            self.assertEqual(result.formula, PROPOSAL["formula"])


if __name__ == "__main__":
    unittest.main()
