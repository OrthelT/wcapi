import httpx
import pytest
import respx

from wcapi.config import Settings
from wcapi.worker.esi import CircuitBreaker, CircuitOpenError, EsiClient

BASE = "https://esi.evetech.net"


def make_client(max_errors: int = 5) -> EsiClient:
    settings = Settings(esi_base_url=BASE)
    return EsiClient(settings, CircuitBreaker(max_errors, 60, 300))


@respx.mock
async def test_sends_pinned_headers_and_conditional_headers():
    route = respx.get(f"{BASE}/universe/regions").respond(
        200, json=[1], headers={"ETag": 'W/"a"', "Expires": "Wed, 30 Sep 2026 11:05:00 GMT"}
    )
    esi = make_client()
    resp = await esi.get(
        "/universe/regions", etag='W/"old"', last_modified="Tue, 01 Sep 2026 00:00:00 GMT"
    )
    sent = route.calls.last.request.headers
    assert sent["X-Compatibility-Date"] == "2026-08-18"
    assert "wcapi" in sent["User-Agent"]
    assert sent["If-None-Match"] == 'W/"old"'
    assert sent["If-Modified-Since"] == "Tue, 01 Sep 2026 00:00:00 GMT"
    assert resp.data == [1] and resp.etag == 'W/"a"'
    assert resp.expires is not None and resp.expires.year == 2026
    await esi.aclose()


@respx.mock
async def test_304_has_no_data():
    respx.get(f"{BASE}/universe/regions").respond(304)
    esi = make_client()
    resp = await esi.get("/universe/regions", etag='W/"a"')
    assert resp.status == 304 and resp.data is None
    await esi.aclose()


@respx.mock
async def test_429_honours_retry_after_then_retries(monkeypatch: pytest.MonkeyPatch):
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    monkeypatch.setattr("wcapi.worker.esi.asyncio.sleep", fake_sleep)
    respx.get(f"{BASE}/x").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(200, json={}),
        ]
    )
    esi = make_client()
    assert (await esi.get("/x")).status == 200
    assert slept == [7.0]
    await esi.aclose()


@respx.mock
async def test_circuit_breaker_trips_on_repeated_4xx():
    respx.get(f"{BASE}/bad").respond(404)
    esi = make_client(max_errors=3)
    for _ in range(3):
        with pytest.raises(httpx.HTTPStatusError):
            await esi.get("/bad")
    with pytest.raises(CircuitOpenError):
        await esi.get("/bad")
    await esi.aclose()


def test_user_agent_includes_contact_when_set():
    assert "ops@example.com" in Settings(esi_contact="ops@example.com").esi_user_agent
    assert Settings(esi_contact=None).esi_user_agent.startswith("wcapi/")
