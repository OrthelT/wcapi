"""The admin tool's health check requests stay out of the uvicorn access log; others do not."""

import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

from wcapi.admin.real import RealServer
from wcapi.api.access_log import HEALTH_CHECK_USER_AGENT
from wcapi.api.main import create_app
from wcapi.config import Settings


class Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture
def served(replica_url: str) -> Iterator[tuple[str, Lines]]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = create_app(Settings(database_url=replica_url))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline and thread.is_alive(), "server did not start"
        time.sleep(0.01)
    # uvicorn replaces the access logger's handlers when it starts, so add this one after.
    lines = Lines()
    access = logging.getLogger("uvicorn.access")
    access.addHandler(lines)
    try:
        yield f"http://127.0.0.1:{port}/api/freshness", lines
    finally:
        access.removeHandler(lines)
        server.should_exit = True
        thread.join(timeout=10)


def get(url: str, headers: dict[str, str]) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


async def test_health_check_is_not_logged(served: tuple[str, Lines], tmp_path: Path):
    url, lines = served
    server = RealServer(app_dir=tmp_path, env_dir=tmp_path, api_url=url)
    assert await server.api_status() == 401
    assert get(url, {}) == 401
    assert len(lines.lines) == 1
    assert "/api/freshness" in lines.lines[0]


def test_forwarded_request_with_the_user_agent_is_logged(served: tuple[str, Lines]):
    """Caddy forwards outside requests from loopback with X-Forwarded-For set."""
    url, lines = served
    headers = {"User-Agent": HEALTH_CHECK_USER_AGENT, "X-Forwarded-For": "203.0.113.7"}
    assert get(url, headers) == 401
    assert len(lines.lines) == 1
    assert lines.lines[0].startswith("203.0.113.7")
