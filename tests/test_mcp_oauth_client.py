"""The MCP SDK's own client signs in through wcapi and calls a tool.

This is the flow Claude Code, Codex and other MCP clients run: a 401 from /mcp, discovery of the
authorization server, client registration, PKCE, the browser step, token exchange, then the
request again with the token.
"""

import asyncio
import time
import warnings

import httpx
import pytest
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from pydantic import AnyUrl

from sso_util import ALICE_ID, Live, query

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from mcp.client.streamable_http import streamablehttp_client

REDIRECT = "http://127.0.0.1:3030/callback"


class MemoryStorage:
    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


class ScriptedBrowser:
    """What the user does in the browser, and what the client's local callback receives."""

    def __init__(self, live: Live, eve_code: str = "alice-code") -> None:
        self.live = live
        self.eve_code = eve_code
        self.result: dict[str, str] = {}
        self.opened = 0
        self.refused: str | None = None  # the refusal page, if wcapi showed one

    async def open(self, url: str) -> None:
        self.opened += 1
        async with httpx.AsyncClient() as http:
            to_eve = await http.get(url)
            assert to_eve.status_code == 302, to_eve.text
            state = query(to_eve.headers["location"])["state"]
            back = await http.get(
                f"{self.live.url}/callback", params={"code": self.eve_code, "state": state}
            )
            if back.status_code == 403:
                self.refused = back.text
            assert back.status_code == 302, back.text
            assert back.headers["location"].startswith(REDIRECT)
            self.result = query(back.headers["location"])

    async def callback(self) -> tuple[str, str | None]:
        return self.result["code"], self.result.get("state")


def provider(live: Live, storage: MemoryStorage, browser: ScriptedBrowser, auth_method: str | None):
    metadata = OAuthClientMetadata(
        client_name="pytest MCP client",
        redirect_uris=[AnyUrl(REDIRECT)],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method=auth_method,  # type: ignore[arg-type]
    )
    return OAuthClientProvider(
        server_url=f"{live.url}/mcp",
        client_metadata=metadata,
        storage=storage,
        redirect_handler=browser.open,
        callback_handler=browser.callback,
    )


async def list_tool_names(live: Live, auth: OAuthClientProvider) -> list[str]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        async with streamablehttp_client(f"{live.url}/mcp", auth=auth) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                result = await session.call_tool("get_freshness", {})
                assert not result.isError
                return [tool.name for tool in tools.tools]


# None: the client lets the server choose, and gets a client secret. "none": a public client.
@pytest.mark.parametrize("auth_method", [None, "none", "client_secret_basic"])
async def test_mcp_client_signs_in_and_calls_a_tool(live: Live, auth_method: str | None):
    storage, browser = MemoryStorage(), ScriptedBrowser(live)

    names = await list_tool_names(live, provider(live, storage, browser, auth_method))

    assert "get_freshness" in names and "list_doctrines" in names
    assert browser.opened == 1
    assert storage.tokens is not None and storage.tokens.refresh_token


async def test_mcp_client_reuses_its_stored_sign_in(live: Live):
    storage, browser = MemoryStorage(), ScriptedBrowser(live)
    await list_tool_names(live, provider(live, storage, browser, "none"))

    # A new session with the same storage, as after restarting the client.
    await list_tool_names(live, provider(live, storage, browser, "none"))

    assert browser.opened == 1  # no second trip to the browser
    assert live.fake.affiliation_calls == 1


async def test_mcp_client_refreshes_an_expired_token_without_the_browser(live: Live):
    storage, browser = MemoryStorage(), ScriptedBrowser(live)
    auth = provider(live, storage, browser, "none")
    await list_tool_names(live, auth)
    assert storage.tokens is not None
    old = storage.tokens
    # The client tracks when its token runs out and refreshes before the next request.
    auth.context.token_expiry_time = time.time() - 1
    await asyncio.sleep(1.1)  # tokens carry whole-second times: let the new one differ

    await list_tool_names(live, auth)

    assert browser.opened == 1
    assert live.fake.affiliation_calls == 2  # the refresh asked ESI about the alliance again
    assert storage.tokens.access_token != old.access_token
    assert storage.tokens.refresh_token != old.refresh_token


async def test_mcp_client_of_a_character_who_left_is_sent_back_to_sign_in(live: Live):
    storage, browser = MemoryStorage(), ScriptedBrowser(live)
    auth = provider(live, storage, browser, "none")
    await list_tool_names(live, auth)
    auth.context.token_expiry_time = time.time() - 1
    live.fake.affiliations[ALICE_ID] = 99999999

    # wcapi refuses the refresh, so the client starts sign-in again; the browser step then
    # shows the refusal page instead of returning a code (the scripted browser asserts on it).
    with pytest.raises(BaseException):  # noqa: B017, PT011 - the SDK wraps it in a task group
        await list_tool_names(live, auth)
    assert browser.opened == 2
    assert browser.refused is not None and "No access for this character" in browser.refused
