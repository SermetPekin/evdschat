"""Local EVDS MCP client; OAuth credentials never enter model inputs."""

import asyncio
import hmac
import json
import os
import tempfile
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx2
from exceptiongroup import BaseExceptionGroup
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp.client.auth.exceptions import OAuthFlowError
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken
from mcp.shared.exceptions import MCPError as SDKMCPError

from evdschat import paths


AUTH_HOST = "mcp.tcmb.gov.tr"
SERVER_URL = f"https://{AUTH_HOST}/tcmb-mcp/evds/mcp"
CALLBACK_PORT = 3039
CREDENTIALS_DIR = paths.credentials_dir()
DISCOVERY_TOOLS = {"list_categories", "list_datagroups", "list_series"}
# Refresh slightly early so a token cannot expire between the check and the request.
EXPIRY_MARGIN_SECONDS = 60


class MCPError(RuntimeError):
    """A user-visible MCP failure."""


class MCPAuthRequired(MCPError):
    """The user must complete local OAuth sign-in."""


class FileTokenStorage:
    def __init__(self, directory: Path = CREDENTIALS_DIR) -> None:
        self.directory = directory

    def _read(self, name: str):
        path = self.directory / name
        if not path.exists():
            return None
        if os.name == "posix" and path.stat().st_mode & 0o077:
            raise MCPError("EVDS OAuth credential files must have owner-only permissions (chmod 600).")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            raise MCPAuthRequired("Stored EVDS OAuth credentials are invalid. Run login again.") from None

    def _write(self, name: str, value: dict) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            self.directory.chmod(0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=self.directory, encoding="utf-8", delete=False
            ) as file:
                temporary = Path(file.name)
                json.dump(value, file)
            if os.name == "posix":
                temporary.chmod(0o600)
            temporary.replace(self.directory / name)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    async def get_tokens(self) -> OAuthToken | None:
        value = self._read("tokens.json")
        if isinstance(value, dict):
            value = {key: item for key, item in value.items() if key != "expires_at"}
        try:
            return OAuthToken.model_validate(value) if value is not None else None
        except ValueError:
            raise MCPAuthRequired("Stored EVDS OAuth tokens are invalid. Run login again.") from None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        value = tokens.model_dump(mode="json")
        if tokens.expires_in is not None:
            value["expires_at"] = time.time() + int(tokens.expires_in)
        self._write("tokens.json", value)

    def token_expiry(self) -> float | None:
        """Absolute access-token expiry, which the SDK does not persist across restarts."""
        value = self._read("tokens.json")
        if not isinstance(value, dict):
            return None
        if isinstance(value.get("expires_at"), (int, float)):
            return float(value["expires_at"])
        if value.get("expires_in") is not None:
            # Tokens saved before expires_at existed: the file was written when they were issued.
            return (self.directory / "tokens.json").stat().st_mtime + int(value["expires_in"])
        return None

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        value = self._read("client.json")
        try:
            return OAuthClientInformationFull.model_validate(value) if value is not None else None
        except ValueError:
            raise MCPAuthRequired("Stored EVDS OAuth client information is invalid. Run login again.") from None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write("client.json", client_info.model_dump(mode="json"))


class PersistentOAuthClientProvider(OAuthClientProvider):
    """Restores the stored token expiry so an expired access token is refreshed, not re-authorized.

    The SDK only knows a token's expiry in the process that received it. After a restart it treats
    the stored token as valid, receives 401, and starts a browser sign-in, which the app cannot do.
    """

    def __init__(self, *args, storage: FileTokenStorage, **kwargs) -> None:
        super().__init__(*args, storage=storage, **kwargs)
        self._file_storage = storage

    async def _initialize(self) -> None:
        await super()._initialize()
        expiry = self._file_storage.token_expiry()
        if self.context.current_tokens is not None and expiry is not None:
            self.context.token_expiry_time = expiry - EXPIRY_MARGIN_SECONDS
        if (
            self.context.oauth_metadata is None
            and not self.context.is_token_valid()
            and self.context.can_refresh_token()
        ):
            # Without metadata the SDK guesses https://host/token, which TCMB does not serve.
            self.context.oauth_metadata = await discover_authorization_metadata()


async def discover_authorization_metadata() -> OAuthMetadata | None:
    """Public TCMB OAuth metadata, so token refresh uses the advertised endpoint."""
    try:
        async with httpx2.AsyncClient(timeout=15) as client:
            resource = await client.get(f"https://{AUTH_HOST}/.well-known/oauth-protected-resource{urlparse(SERVER_URL).path}")
            resource.raise_for_status()
            issuer = urlparse(str(resource.json()["authorization_servers"][0]))
            if issuer.scheme != "https" or issuer.netloc != AUTH_HOST:
                return None
            response = await client.get(f"https://{AUTH_HOST}/.well-known/oauth-authorization-server{issuer.path}")
            response.raise_for_status()
            metadata = OAuthMetadata.model_validate_json(response.content)
    except (httpx2.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return None
    if urlparse(str(metadata.token_endpoint)).netloc != AUTH_HOST:
        return None
    return metadata


class _ReusableHTTPServer(HTTPServer):
    allow_reuse_address = True


class OAuthCallback:
    """A bounded loopback callback with state verification and no URL logging."""

    def __init__(self, port: int = CALLBACK_PORT) -> None:
        self.expected_state = ""
        self.result: AuthorizationCodeResult | None = None
        self.failed = False
        self._stop = threading.Event()
        callback = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                state = query.get("state", [""])[0]
                valid = (
                    parsed.path == "/callback"
                    and bool(callback.expected_state)
                    and hmac.compare_digest(state.encode("utf-8"), callback.expected_state.encode("utf-8"))
                )
                if not valid:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Invalid OAuth callback.")
                    return
                if "error" in query:
                    callback.failed = True
                elif query.get("code"):
                    callback.result = AuthorizationCodeResult(
                        code=query["code"][0], state=state, iss=query.get("iss", [None])[0]
                    )
                else:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Missing authorization code.")
                    return
                self.send_response(200 if callback.result is not None else 400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(b"Return to EVDSChat. The app will verify this authorization.")

            def log_message(self, format, *args):
                # Callback URLs contain authorization codes; never log them.
                return

        try:
            self.server = _ReusableHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            raise MCPError(
                f"Cannot start the local TCMB sign-in callback on port {port} (port may already be in use). "
                "Wait a moment and retry, or use Formula playground directly with your EVDS API key."
            ) from None
        self.server.timeout = 0.5

    async def redirect(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "mcp.tcmb.gov.tr":
            raise MCPError("Refusing an OAuth redirect outside the official TCMB server.")
        self.expected_state = parse_qs(parsed.query).get("state", [""])[0]
        if not self.expected_state:
            raise MCPError("TCMB authorization URL is missing OAuth state.")
        print("Complete sign-in on the official TCMB page. Enter your EVDS API key there only.")
        if not webbrowser.open(url):
            print(f"Open this TCMB authorization URL in your local browser: {url}")

    async def receive(self) -> AuthorizationCodeResult:
        def wait():
            deadline = time.monotonic() + 180
            while not self._stop.is_set() and self.result is None and not self.failed and time.monotonic() < deadline:
                try:
                    self.server.handle_request()
                except OSError:
                    if self._stop.is_set():
                        break
                    raise
            if self._stop.is_set():
                raise MCPAuthRequired("TCMB sign-in was cancelled.")
            if self.failed:
                raise MCPAuthRequired("TCMB authorization was declined. Run login again when ready.")
            if self.result is None:
                raise MCPAuthRequired("TCMB login timed out. Use Reconnect TCMB under About & connections to try again.")
            return self.result

        try:
            return await asyncio.to_thread(wait)
        except asyncio.CancelledError:
            self._stop.set()
            raise

    def close(self) -> None:
        self._stop.set()
        self.server.server_close()


async def _check_server_reachable(timeout: float = 8.0) -> None:
    """Fail fast when mcp.tcmb.gov.tr is down instead of hanging the browser OAuth flow."""
    probe_url = f"https://{AUTH_HOST}/.well-known/oauth-protected-resource{urlparse(SERVER_URL).path}"
    try:
        async with httpx2.AsyncClient(timeout=httpx2.Timeout(timeout)) as client:
            response = await client.get(probe_url)
    except (httpx2.HTTPError, OSError):
        raise MCPError(
            "Cannot reach the TCMB MCP server right now. "
            "Formula playground, Write your own formula, and Saved indicators still work directly with your EVDS API key."
        ) from None
    if response.status_code >= 500:
        raise MCPError(
            f"TCMB MCP server returned HTTP {response.status_code}. "
            "Formula playground, Write your own formula, and Saved indicators still work directly with your EVDS API key."
        )


def _translate_exception_group(group: BaseExceptionGroup) -> MCPError:
    """Convert any Exception leaves from anyio/MCP task groups into a clean MCPError."""
    known, unexpected = group.split(Exception)
    if unexpected is not None:
        raise group
    if known is not None and known.subgroup((MCPAuthRequired, OAuthFlowError)) is not None:
        return MCPAuthRequired(
            "TCMB sign-in has expired. Use Reconnect TCMB under About & connections (or run evdschat login)."
        )

    def first_application_error(error):
        if isinstance(error, MCPError):
            return error
        if isinstance(error, BaseExceptionGroup):
            for child in error.exceptions:
                found = first_application_error(child)
                if found is not None:
                    return found
        return None

    application_error = first_application_error(known)
    if application_error is not None:
        return application_error
    return MCPError(
        "TCMB MCP connection or tool request failed. Check connectivity and retry "
        "(Formula playground and Saved indicators still work directly with your EVDS API key)."
    )


@asynccontextmanager
async def open_session(*, callback: OAuthCallback | None = None):
    storage = FileTokenStorage()
    if callback is None and await storage.get_tokens() is None:
        raise MCPAuthRequired("Connect TCMB first: use Reconnect TCMB under About & connections (or run evdschat login).")
    auth = PersistentOAuthClientProvider(
        server_url=SERVER_URL,
        client_metadata=OAuthClientMetadata.model_validate(
            {
                "client_name": "EVDSChat",
                "redirect_uris": [f"http://127.0.0.1:{CALLBACK_PORT}/callback"],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
                "scope": "evds",
            }
        ),
        storage=storage,
        redirect_handler=callback.redirect if callback else None,
        callback_handler=callback.receive if callback else None,
    )
    try:
        async with httpx2.AsyncClient(auth=auth, timeout=httpx2.Timeout(10, read=60)) as client:
            async with streamable_http_client(SERVER_URL, http_client=client) as streams:
                async with ClientSession(
                    streams[0], streams[1], read_timeout_seconds=240 if callback else 60
                ) as session:
                    await session.initialize()
                    yield session
    except BaseExceptionGroup as group:
        raise _translate_exception_group(group) from None
    except OAuthFlowError:
        raise MCPAuthRequired("TCMB sign-in has expired. Use Reconnect TCMB under About & connections (or run evdschat login).") from None
    except MCPError:
        raise
    except (httpx2.HTTPError, SDKMCPError, OSError, ValueError):
        raise MCPError(
            "TCMB MCP connection or tool request failed. Check connectivity and retry "
            "(Formula playground and Saved indicators still work directly with your EVDS API key)."
        ) from None


def connect() -> None:
    """Run the browser OAuth sign-in and confirm the discovery tools; raises MCPError on failure."""
    async def authorize():
        await _check_server_reachable()
        callback = OAuthCallback()
        try:
            async with open_session(callback=callback) as session:
                tools = await session.list_tools()
                available = {tool.name for tool in tools.tools}
                if not DISCOVERY_TOOLS.issubset(available):
                    raise MCPError("TCMB did not expose all expected EVDS discovery tools.")
        finally:
            callback.close()

    asyncio.run(authorize())


def login() -> int:
    try:
        connect()
    except (MCPError, OSError) as exc:
        print(f"EVDS MCP login failed: {exc}")
        return 1
    print("EVDS MCP connected. Discovery tools:", ", ".join(sorted(DISCOVERY_TOOLS)))
    return 0
