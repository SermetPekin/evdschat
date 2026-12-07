import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx2
from mcp.shared.auth import OAuthToken

from evdschat.evds_mcp import (
    EXPIRY_MARGIN_SECONDS,
    FileTokenStorage,
    MCPError,
    OAuthCallback,
    PersistentOAuthClientProvider,
)
from mcp.shared.auth import OAuthClientMetadata


def provider(storage: FileTokenStorage) -> PersistentOAuthClientProvider:
    return PersistentOAuthClientProvider(
        server_url="https://mcp.tcmb.gov.tr/tcmb-mcp/evds/mcp",
        client_metadata=OAuthClientMetadata.model_validate(
            {"redirect_uris": ["http://127.0.0.1:3039/callback"]}
        ),
        storage=storage,
    )


class MCPStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_oauth_tokens_are_private_and_survive_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials"
            storage = FileTokenStorage(path)
            self.assertIsNone(await storage.get_tokens())
            token = OAuthToken(access_token="test-token", token_type="Bearer", refresh_token="test-refresh")
            await storage.set_tokens(token)
            self.assertEqual(await FileTokenStorage(path).get_tokens(), token)
            if os.name == "posix":
                self.assertEqual((path / "tokens.json").stat().st_mode & 0o777, 0o600)
                (path / "tokens.json").chmod(0o644)
                with self.assertRaisesRegex(MCPError, "owner-only"):
                    await storage.get_tokens()

    async def test_expired_token_is_refreshed_after_restart_instead_of_reauthorized(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials"
            await FileTokenStorage(path).set_tokens(OAuthToken(
                access_token="old", token_type="Bearer", expires_in=3600, refresh_token="refresh",
            ))
            data = json.loads((path / "tokens.json").read_text())
            self.assertAlmostEqual(data["expires_at"], time.time() + 3600, delta=5)
            data["expires_at"] = time.time() - 1
            (path / "tokens.json").write_text(json.dumps(data))
            (path / "tokens.json").chmod(0o600)
            restarted = provider(FileTokenStorage(path))
            await restarted._initialize()
            self.assertEqual(restarted.context.current_tokens.access_token, "old")
            self.assertFalse(restarted.context.is_token_valid())

    async def test_legacy_token_file_uses_modification_time_for_expiry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials"
            path.mkdir(mode=0o700)
            tokens = path / "tokens.json"
            tokens.write_text(json.dumps({
                "access_token": "old", "token_type": "Bearer", "expires_in": 3600, "refresh_token": "refresh",
            }))
            tokens.chmod(0o600)
            issued = time.time() - 4000
            os.utime(tokens, (issued, issued))
            restarted = provider(FileTokenStorage(path))
            await restarted._initialize()
            self.assertAlmostEqual(
                restarted.context.token_expiry_time, issued + 3600 - EXPIRY_MARGIN_SECONDS, delta=1,
            )
            self.assertFalse(restarted.context.is_token_valid())


class MCPCallbackTests(unittest.TestCase):
    def test_callback_requires_matching_state_and_does_not_accept_wrong_path(self):
        callback = OAuthCallback(port=0)
        callback.expected_state = "expected-state"
        try:
            for path, status in (
                ("/callback?state=wrong&code=test-code", 400),
                ("/wrong?state=expected-state&code=test-code", 400),
                ("/callback?state=expected-state&code=test-code", 200),
            ):
                thread = threading.Thread(target=callback.server.handle_request)
                thread.start()
                result = httpx2.get(f"http://127.0.0.1:{callback.server.server_port}{path}", timeout=3)
                thread.join(timeout=3)
                self.assertEqual(result.status_code, status)
                if status != 200:
                    self.assertIsNone(callback.result)
            self.assertEqual(callback.result.code, "test-code")
        finally:
            callback.close()

    def test_callback_close_unblocks_receive_promptly(self):
        import asyncio
        from evdschat.evds_mcp import MCPAuthRequired

        callback = OAuthCallback(port=0)
        try:
            started = time.monotonic()
            timer = threading.Timer(0.1, callback.close)
            timer.start()
            try:
                with self.assertRaisesRegex(MCPAuthRequired, "cancelled"):
                    asyncio.run(callback.receive())
            finally:
                timer.cancel()
            self.assertLess(time.monotonic() - started, 3.0)
        finally:
            callback.close()

    def test_translate_exception_group_converts_unexpected_stream_errors_to_mcp_error(self):
        from exceptiongroup import ExceptionGroup
        from evdschat.evds_mcp import MCPAuthRequired, _translate_exception_group

        stream_group = ExceptionGroup("task group", [ValueError("html 502"), RuntimeError("broken stream")])
        translated = _translate_exception_group(stream_group)
        self.assertIsInstance(translated, MCPError)
        self.assertIn("Formula playground", str(translated))

        auth_group = ExceptionGroup("task group", [MCPAuthRequired("expired")])
        self.assertIsInstance(_translate_exception_group(auth_group), MCPAuthRequired)

    def test_connect_fails_fast_when_tcmb_server_is_unreachable(self):
        from unittest.mock import AsyncMock, patch
        from evdschat import evds_mcp

        with patch.object(
            evds_mcp, "_check_server_reachable", new=AsyncMock(side_effect=MCPError("Cannot reach the TCMB MCP server"))
        ), patch.object(evds_mcp, "OAuthCallback") as callback_cls:
            with self.assertRaisesRegex(MCPError, "Cannot reach"):
                evds_mcp.connect()
        callback_cls.assert_not_called()
