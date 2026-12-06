import json
import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx2

from evdschat.discovery import DiscoverySession, _discover_series, run_discovery_session
from evdschat.evds_mcp import MCPError


SCHEMAS = {
    "list_categories": {"type": "object", "properties": {}, "additionalProperties": False},
    "list_datagroups": {
        "type": "object", "properties": {"category_id": {"type": "integer"}},
        "required": ["category_id"], "additionalProperties": False,
    },
    "list_series": {
        "type": "object", "properties": {"datagroup_code": {"type": "string"}},
        "required": ["datagroup_code"], "additionalProperties": False,
    },
}
GROUPS = (
    "| Datagroup Kodu | Veri Grubu Adı | Frekans | Birim |\n"
    "| --- | --- | --- | --- |\n"
    "| bie\\_gdp | Nominal GDP | ÜÇ AYLIK | bin TL |"
)
SERIES = (
    "Frekans: ÜÇ AYLIK\n\n"
    "| Seri Kodu | Seri Adı | Başlangıç | Bitiş |\n"
    "| --- | --- | --- | --- |\n"
    "| TP.GDP.TEST | Nominal GDP | 01-01-2000 | 01-07-2026 |"
)


def tool_call(name, arguments, call_id):
    payload = {
        "type": "function_call", "name": name, "arguments": json.dumps(arguments),
        "call_id": call_id, "id": f"id-{call_id}",
    }
    return SimpleNamespace(**payload, model_dump=lambda **kwargs: payload)


def response(*calls, codes=None):
    return SimpleNamespace(
        status="completed", output=list(calls),
        output_text=json.dumps({"codes": codes or [], "message": "Review GDP currency and stock/flow periods."}),
    )


def tool_result(text, *, is_error=False):
    return SimpleNamespace(model_dump=lambda **kwargs: {
        "isError": is_error, "structuredContent": {"result": text},
    })


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=[
                SimpleNamespace(
                    name=name, description=f"Public {name} metadata",
                    model_dump=lambda schema=schema, **kwargs: {"inputSchema": schema},
                ) for name, schema in SCHEMAS.items()
            ])),
            call_tool=AsyncMock(side_effect=[
                tool_result("15: GDP\n25: Exchange rates"),
                tool_result(GROUPS), tool_result(SERIES),
            ]),
        )

        @asynccontextmanager
        async def session_context():
            yield self.session

        session_patcher = patch("evdschat.discovery.open_session", session_context)
        session_patcher.start()
        self.addCleanup(session_patcher.stop)
        client_patcher = patch("evdschat.discovery.AsyncOpenAI")
        self.client_class = client_patcher.start()
        self.addCleanup(client_patcher.stop)
        self.client = self.client_class.return_value.__aenter__.return_value
        env_patcher = patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-openai-key",
            "EVDS_MCP_MAX_TOOL_CALLS": "16", "EVDS_MCP_MAX_MODEL_TURNS": "10",
        })
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

    async def test_real_tool_order_and_source_verified_codes_units_and_frequency(self):
        self.client.responses.create.side_effect = [
            response(tool_call("list_categories", {}, "1")),
            response(tool_call("list_datagroups", {"category_id": 15}, "2")),
            response(tool_call("list_series", {"datagroup_code": "bie_gdp"}, "3")),
            response(codes=["TP.GDP.TEST"]),
        ]
        result = await _discover_series("Find nominal GDP", "test-model")
        self.assertEqual(len(result.series), 1)
        candidate = result.series[0]
        self.assertEqual((candidate.code, candidate.frequency, candidate.unit), ("TP.GDP.TEST", "ÜÇ AYLIK", "bin TL"))
        self.assertEqual(candidate.datagroup, "bie_gdp")
        self.assertEqual(candidate.frequency_origin, "series_response")
        self.assertEqual(candidate.unit_origin, "datagroup")
        self.assertEqual(candidate.group_row["Birim"], "bin TL")
        self.assertEqual(result.evidence[-1].text, SERIES)
        self.assertEqual(result.evidence[-2].text, GROUPS)
        self.assertEqual([call.args[0] for call in self.session.call_tool.call_args_list],
                         ["list_categories", "list_datagroups", "list_series"])
        for call in self.client.responses.create.call_args_list:
            request = call.kwargs
            self.assertFalse(request["store"])
            self.assertEqual({tool["name"] for tool in request["tools"]}, set(SCHEMAS))
            self.assertNotIn("test-openai-key", json.dumps(request, ensure_ascii=False))
            self.assertNotIn("authorization", json.dumps(request, ensure_ascii=False).lower())

    async def test_series_metadata_overrides_response_and_datagroup_defaults(self):
        text = (
            "Frekans: GÜNLÜK\nBirim: bin TL\n"
            "| Seri Kodu | Seri Adı | Frekans | Birim |\n"
            "| --- | --- | --- | --- |\n"
            "| TP.GDP.TEST | Source variant | AYLIK | milyon ABD doları |"
        )
        self.session.call_tool.side_effect = [
            tool_result("15: GDP"), tool_result(GROUPS), tool_result(text),
        ]
        self.client.responses.create.side_effect = [
            response(tool_call("list_categories", {}, "1")),
            response(tool_call("list_datagroups", {"category_id": 15}, "2")),
            response(tool_call("list_series", {"datagroup_code": "bie_gdp"}, "3")),
            response(codes=["TP.GDP.TEST"]),
        ]
        source = (await _discover_series("Find a currency variant", "test-model")).series[0]
        self.assertEqual((source.frequency, source.unit), ("AYLIK", "milyon ABD doları"))
        self.assertEqual((source.frequency_origin, source.unit_origin), ("series_row", "series_row"))
        self.assertEqual(source.group_row["Frekans"], "ÜÇ AYLIK")
        self.assertEqual(source.source_row["Birim"], "milyon ABD doları")

    async def test_compound_metadata_header_is_parsed_without_losing_the_original_evidence(self):
        header = "Frekans: AYLIK | Toplulaştırma: BİTİŞ | Filtre: 3/46 seri eşleşti | Anahtar kelimeler: varlık"
        text = (
            f"{header}\nBirim: milyon ABD doları | Kaynak: TCMB\n"
            "| Seri Kodu | Seri Adı | Başlangıç | Bitiş |\n"
            "| --- | --- | --- | --- |\n"
            "| TP.GDP.TEST | Source assets | 01-01-2000 | 01-12-2025 |"
        )
        self.session.call_tool.side_effect = [
            tool_result("15: GDP"), tool_result(GROUPS), tool_result(text),
        ]
        self.client.responses.create.side_effect = [
            response(tool_call("list_categories", {}, "1")),
            response(tool_call("list_datagroups", {"category_id": 15}, "2")),
            response(tool_call("list_series", {"datagroup_code": "bie_gdp"}, "3")),
            response(codes=["TP.GDP.TEST"]),
        ]
        result = await _discover_series("Find asset metadata", "test-model")
        self.assertEqual(result.series[0].frequency, "AYLIK")
        self.assertEqual(result.series[0].unit, "milyon ABD doları")
        self.assertEqual(result.series[0].frequency_origin, "series_response")
        self.assertEqual(result.evidence[-1].text, text)

    async def test_hallucinated_series_code_is_not_accepted(self):
        self.client.responses.create.return_value = response(codes=["TP.INVENTED"])
        with self.assertRaisesRegex(MCPError, "unverified"):
            await _discover_series("Find GDP", "test-model")
        self.session.call_tool.assert_not_called()

    async def test_observation_and_unlisted_tools_are_never_executed(self):
        self.client.responses.create.return_value = response(
            tool_call("get_series_data", {"series_code": "TP.GDP"}, "1")
        )
        with self.assertRaisesRegex(MCPError, "allowlist"):
            await _discover_series("Find GDP", "test-model")
        self.session.call_tool.assert_not_called()

    async def test_unverified_category_cannot_be_sent_to_mcp(self):
        self.client.responses.create.side_effect = [
            response(tool_call("list_datagroups", {"category_id": 999}, "1")),
            response(codes=[]),
        ]
        result = await _discover_series("Find GDP", "test-model")
        self.assertFalse(result.series)
        self.session.call_tool.assert_not_called()
        sent = self.client.responses.create.call_args_list[1].kwargs["input"]
        self.assertIn("Invalid arguments", sent[-1]["output"])

    async def test_tool_error_body_is_not_forwarded_to_model(self):
        self.client.responses.create.return_value = response(tool_call("list_categories", {}, "1"))
        self.session.call_tool.side_effect = None
        self.session.call_tool.return_value = tool_result("private-error-body", is_error=True)
        with self.assertRaisesRegex(MCPError, "rejected"):
            await _discover_series("Find GDP", "test-model")
        self.assertEqual(self.client.responses.create.call_count, 1)

    async def test_tool_call_budget_is_enforced(self):
        self.client.responses.create.return_value = response(
            tool_call("list_categories", {}, "1"), tool_call("list_categories", {}, "2")
        )
        self.session.call_tool.side_effect = None
        self.session.call_tool.return_value = tool_result("15: GDP")
        with self.assertRaisesRegex(MCPError, "tool-call limit"):
            await _discover_series("Find GDP", "test-model")
        self.assertEqual(self.session.call_tool.call_count, 1)

    async def test_budget_finalization_returns_explicitly_limited_verified_candidates(self):
        self.client.responses.create.side_effect = [
            response(tool_call("list_categories", {}, "1")),
            response(tool_call("list_datagroups", {"category_id": 15}, "2")),
            response(tool_call("list_series", {"datagroup_code": "bie_gdp"}, "3")),
            *[response(tool_call("list_categories", {}, str(index))) for index in range(4, 10)],
            response(codes=["TP.GDP.TEST"]),
        ]
        self.session.call_tool.side_effect = [
            tool_result("15: GDP"), tool_result(GROUPS), tool_result(SERIES),
            *[tool_result("15: GDP") for _ in range(6)],
        ]
        result = await _discover_series("Find GDP and FX variants", "test-model")
        self.assertTrue(result.limited)
        self.assertEqual(result.series[0].code, "TP.GDP.TEST")
        self.assertEqual(self.client.responses.create.call_args.kwargs["tool_choice"], "none")
        self.assertEqual(self.session.call_tool.call_count, 3)

    async def test_invalid_search_budget_is_rejected_before_model_requests(self):
        for setting in ("zero", "1", "999"):
            with self.subTest(setting=setting):
                with patch.dict(os.environ, {"EVDS_MCP_MAX_TOOL_CALLS": setting}):
                    with self.assertRaisesRegex(MCPError, "EVDS_MCP_MAX_TOOL_CALLS"):
                        await _discover_series("Find GDP", "test-model")
        self.client.responses.create.assert_not_called()

    async def test_provider_neutral_discovery_driver_enforces_mcp_provenance_without_openai(self):
        class CustomDriver:
            async def run(self, prompt: str, session: DiscoverySession):
                self.tool_names = [tool.name for tool in session.tools]
                await session.call_tool("list_categories", {})
                await session.call_tool("list_datagroups", {"category_id": 15})
                await session.call_tool("list_series", {"datagroup_code": "bie_gdp"})
                return session.finalize({"codes": ["TP.GDP.TEST"], "message": f"Verified for: {prompt}"}, limited=False)

        driver = CustomDriver()
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            result = await run_discovery_session("Nominal GDP", driver)
        self.assertEqual(set(driver.tool_names), set(SCHEMAS))
        self.assertEqual([item.code for item in result.series], ["TP.GDP.TEST"])
        self.assertEqual(result.message, "Verified for: Nominal GDP")
        self.client.responses.create.assert_not_called()

    async def test_gemini_claude_and_mistral_discovery_drivers_enforce_mcp_provenance(self):
        cases = (
            (
                "gemini", "GEMINI_API_KEY", "g-secret",
                [
                    {"status": "completed", "steps": [{"type": "function_call", "id": "1", "name": "list_categories", "arguments": {}}]},
                    {"status": "completed", "steps": [{"type": "function_call", "id": "2", "name": "list_datagroups", "arguments": {"category_id": 15}}]},
                    {"status": "completed", "steps": [{"type": "function_call", "id": "3", "name": "list_series", "arguments": {"datagroup_code": "bie_gdp"}}]},
                    {"status": "completed", "steps": [], "output_text": json.dumps({"codes": ["TP.GDP.TEST"], "message": "Verified GDP."})},
                ],
            ),
            (
                "anthropic", "ANTHROPIC_API_KEY", "a-secret",
                [
                    {"content": [{"type": "tool_use", "id": "1", "name": "list_categories", "input": {}}]},
                    {"content": [{"type": "tool_use", "id": "2", "name": "list_datagroups", "input": {"category_id": 15}}]},
                    {"content": [{"type": "tool_use", "id": "3", "name": "list_series", "input": {"datagroup_code": "bie_gdp"}}]},
                    {"content": [{"type": "tool_use", "id": "4", "name": "submit_structured_response", "input": {"codes": ["TP.GDP.TEST"], "message": "Verified GDP."}}]},
                ],
            ),
            (
                "mistral", "MISTRAL_API_KEY", "m-secret",
                [
                    {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "list_categories", "arguments": "{}"}}]}}]},
                    {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [{"id": "2", "type": "function", "function": {"name": "list_datagroups", "arguments": "{\"category_id\": 15}"}}]}}]},
                    {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [{"id": "3", "type": "function", "function": {"name": "list_series", "arguments": "{\"datagroup_code\": \"bie_gdp\"}"}}]}}]},
                    {"choices": [{"message": {"role": "assistant", "content": json.dumps({"codes": ["TP.GDP.TEST"], "message": "Verified GDP."})}}]},
                ],
            ),
        )
        for provider_id, env_name, secret, payloads in cases:
            self.session.call_tool.side_effect = [
                tool_result("15: GDP\n25: Exchange rates"), tool_result(GROUPS), tool_result(SERIES),
            ]
            with self.subTest(provider=provider_id), patch.dict(os.environ, {env_name: secret}):
                with patch("evdschat.providers_http.httpx2.AsyncClient") as client_cls:
                    client = client_cls.return_value.__aenter__.return_value
                    client.post = AsyncMock(side_effect=[
                        httpx2.Response(200, json=body, request=httpx2.Request("POST", "https://example.com"))
                        for body in payloads
                    ])
                    result = await _discover_series("Find nominal GDP", "test-model", provider=provider_id)
                self.assertEqual([item.code for item in result.series], ["TP.GDP.TEST"])
                for call in client.post.call_args_list:
                    self.assertNotIn(secret, json.dumps(call.kwargs["json"]))
