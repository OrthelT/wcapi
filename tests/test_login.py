"""`wcapi-login` against a live local server, with a scripted browser and a fake EVE."""

import ast
import json
import socket
import stat
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import uvicorn

from sso_util import ALICE_ID, FakeEve, bearer, query, sso_settings
from wcapi import login as wcapi_login
from wcapi.api.main import create_app

FRESHNESS = "/api/freshness"


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that forgets to pass a scripted browser must fail, not open the developer's."""

    def refuse(url: str) -> None:
        raise AssertionError(f"test tried to open a real browser at {url}")

    monkeypatch.setattr(wcapi_login.webbrowser, "open", refuse)


@dataclass
class Live:
    url: str
    fake: FakeEve


@pytest.fixture
def live(replica_url: str) -> Iterator[Live]:
    """The API with sign-in on, listening on a free local port."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    fake = FakeEve()
    app = create_app(sso_settings(replica_url, public_url=url), eve_transport=fake.transport)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline and thread.is_alive(), "server did not start"
        time.sleep(0.01)
    yield Live(url, fake)
    server.should_exit = True
    thread.join(timeout=10)


class Browser:
    """Stands in for the user's browser: follows wcapi to EVE, comes back with `eve_code`, and
    follows the final redirect to wcapi-login's local address. `state` replaces the state in
    that last request."""

    def __init__(self, live: Live, eve_code: str = "alice-code", *, state: str | None = None):
        self.live = live
        self.eve_code = eve_code
        self.state = state
        self.seen: list[httpx.Response] = []

    def _run(self, url: str) -> None:
        with httpx.Client() as http:
            to_eve = http.get(url)
            assert to_eve.status_code == 302, to_eve.text
            back = http.get(
                f"{self.live.url}/callback",
                params={
                    "code": self.eve_code,
                    "state": query(to_eve.headers["location"])["state"],
                },
            )
            self.seen.append(back)
            if back.status_code == 302:
                target = back.headers["location"]
                if self.state is not None:
                    target = target.replace(
                        f"state={query(target)['state']}", f"state={self.state}"
                    )
                self.seen.append(http.get(target))

    def __call__(self, url: str) -> None:
        # webbrowser.open returns at once; the sign-in happens while wcapi-login waits.
        threading.Thread(target=self._run, args=(url,), daemon=True).start()


def browser(live: Live, eve_code: str = "alice-code", *, state: str | None = None) -> Browser:
    return Browser(live, eve_code, state=state)


def quiet(_text: str) -> None:
    pass


def test_login_saves_a_token_that_works(live: Live, tmp_path: Path):
    path = tmp_path / "cfg" / "token.json"
    opened = browser(live)
    saved = wcapi_login.login(live.url, path, open_browser=opened, say=quiet)

    assert saved["character"] == "Alice Aura"
    assert json.loads(path.read_text())["access_token"] == saved["access_token"]
    assert httpx.get(live.url + FRESHNESS, headers=bearer(saved["access_token"])).status_code == 200
    # The browser's last stop is wcapi-login's own page.
    assert opened.seen[-1].status_code == 200 and "Signed in" in opened.seen[-1].text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_token_file_is_private_to_the_user(live: Live, tmp_path: Path):
    path = tmp_path / "cfg" / "token.json"
    wcapi_login.login(live.url, path, open_browser=browser(live), say=quiet)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_login_prints_the_address_in_case_the_browser_does_not_open(live: Live, tmp_path: Path):
    said: list[str] = []
    wcapi_login.login(
        live.url, tmp_path / "token.json", open_browser=browser(live), say=said.append
    )
    assert any(line.startswith(f"{live.url}/authorize?") for line in said)


def test_access_token_reuses_a_fresh_token_without_calling_the_server(live: Live, tmp_path: Path):
    path = tmp_path / "token.json"
    saved = wcapi_login.login(live.url, path, open_browser=browser(live), say=quiet)
    calls = live.fake.affiliation_calls
    assert wcapi_login.access_token(live.url, path) == saved["access_token"]
    assert live.fake.affiliation_calls == calls


def expire(path: Path) -> dict:
    saved = json.loads(path.read_text())
    saved["expires_at"] = time.time() - 1
    path.write_text(json.dumps(saved))
    return saved


def test_access_token_refreshes_an_expired_token_and_saves_the_new_one(live: Live, tmp_path: Path):
    path = tmp_path / "token.json"
    wcapi_login.login(live.url, path, open_browser=browser(live), say=quiet)
    old = expire(path)
    time.sleep(1.1)  # tokens carry whole-second times: let the new one differ

    token = wcapi_login.access_token(live.url, path)

    assert token != old["access_token"]
    assert httpx.get(live.url + FRESHNESS, headers=bearer(token)).status_code == 200
    after = json.loads(path.read_text())
    assert after["access_token"] == token and after["refresh_token"] != old["refresh_token"]
    assert after["expires_at"] > time.time() + 3000


def test_ended_sign_in_asks_the_user_to_sign_in_again(live: Live, tmp_path: Path):
    path = tmp_path / "token.json"
    wcapi_login.login(live.url, path, open_browser=browser(live), say=quiet)
    expire(path)
    live.fake.affiliations[ALICE_ID] = 99999999  # the character left the alliance

    with pytest.raises(wcapi_login.LoginRequired, match="Run: wcapi-login"):
        wcapi_login.access_token(live.url, path)


def test_refused_character_leaves_login_waiting_until_it_times_out(live: Live, tmp_path: Path):
    """wcapi shows the refusal in the browser, where the user can pick another character."""
    path = tmp_path / "token.json"
    opened = browser(live, "mallory-code")
    with pytest.raises(wcapi_login.LoginError, match="Timed out"):
        wcapi_login.login(live.url, path, open_browser=opened, say=quiet, timeout=1.5)
    assert opened.seen[-1].status_code == 403
    assert not path.exists()


def test_callback_with_the_wrong_state_is_not_accepted(live: Live, tmp_path: Path):
    path = tmp_path / "token.json"
    opened = browser(live, state="someone-elses-state")
    with pytest.raises(wcapi_login.LoginError, match="Timed out"):
        wcapi_login.login(live.url, path, open_browser=opened, say=quiet, timeout=1.5)
    assert opened.seen[-1].status_code == 400
    assert not path.exists()


def test_not_signed_in(tmp_path: Path):
    with pytest.raises(wcapi_login.LoginRequired, match="Not signed in"):
        wcapi_login.access_token("http://127.0.0.1:9", tmp_path / "missing.json")


def test_sign_in_saved_for_another_server_is_not_used(live: Live, tmp_path: Path):
    path = tmp_path / "token.json"
    wcapi_login.login(live.url, path, open_browser=browser(live), say=quiet)
    with pytest.raises(wcapi_login.LoginRequired):
        wcapi_login.access_token("https://other.example", path)


def test_server_without_sign_in_is_reported(tmp_path: Path):
    with pytest.raises(wcapi_login.LoginError, match="Could not reach"):
        wcapi_login.login("http://127.0.0.1:9", tmp_path / "token.json", say=quiet)


def test_command_line(live: Live, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / "token.json"
    base = ["--api-url", live.url, "--token-file", str(path)]

    assert wcapi_login.main([*base, "token"]) == 1
    assert "Run: wcapi-login" in capsys.readouterr().err
    assert wcapi_login.main([*base, "status"]) == 1
    capsys.readouterr()

    saved = wcapi_login.login(live.url, path, open_browser=browser(live), say=quiet)
    assert wcapi_login.main([*base, "token"]) == 0
    assert capsys.readouterr().out == saved["access_token"] + "\n"  # nothing else on stdout
    assert wcapi_login.main([*base, "status"]) == 0
    assert "Alice Aura" in capsys.readouterr().out

    assert wcapi_login.main([*base, "logout"]) == 0
    assert not path.exists()
    assert wcapi_login.main([*base, "logout"]) == 0
    assert "Not signed in" in capsys.readouterr().out


def test_login_command_tells_the_user_what_to_do_next(
    live: Live, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(wcapi_login.webbrowser, "open", browser(live))
    path = tmp_path / "token.json"
    assert wcapi_login.main(["--api-url", live.url, "--token-file", str(path)]) == 0
    out = capsys.readouterr().out
    assert "Signed in as Alice Aura." in out and "wcapi-login token" in out


def test_environment_sets_the_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("WCAPI_URL", "https://api.example.org/")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("WCAPI_TOKEN_FILE", raising=False)
    assert wcapi_login.default_api_url() == "https://api.example.org"
    if sys.platform != "win32":
        assert wcapi_login.default_token_path() == tmp_path / "wcapi" / "token.json"
    monkeypatch.setenv("WCAPI_TOKEN_FILE", str(tmp_path / "elsewhere.json"))
    assert wcapi_login.default_token_path() == tmp_path / "elsewhere.json"


def test_login_script_needs_only_the_standard_library():
    """REST users run this one file without installing wcapi."""
    tree = ast.parse(Path(wcapi_login.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import"
            imported.add((node.module or "").split(".")[0])
    assert imported <= sys.stdlib_module_names, imported - sys.stdlib_module_names


def test_api_serves_the_login_script(live: Live):
    r = httpx.get(f"{live.url}/login.py")
    assert r.status_code == 200
    assert r.text == Path(wcapi_login.__file__).read_text()
