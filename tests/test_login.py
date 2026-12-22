"""`wcapi-login` against a live local server, with a scripted browser and a fake EVE."""

import ast
import json
import shlex
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from sso_util import ALICE_ID, Live, bearer, query
from wcapi import login as wcapi_login

FRESHNESS = "/api/freshness"


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that forgets to pass a scripted browser must fail, not open the developer's."""

    def refuse(url: str) -> None:
        raise AssertionError(f"test tried to open a real browser at {url}")

    monkeypatch.setattr(wcapi_login.webbrowser, "open", refuse)
    # `uv run pytest` sets this; hints then start with "uv run". Tests choose it themselves.
    monkeypatch.delenv("UV_RUN_RECURSION_DEPTH", raising=False)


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
    assert "Signed in as Alice Aura." in out

    # The suggested command has to work when pasted: same API, same saved sign-in.
    suggested = shlex.split(out.split("$(")[1].split(")")[0])
    assert suggested[0] == "wcapi-login"
    assert wcapi_login.main(suggested[1:]) == 0
    token = capsys.readouterr().out.strip()
    assert httpx.get(f"{live.url}/api/freshness", headers=bearer(token)).status_code == 200


def test_hints_leave_out_options_that_are_the_defaults(
    live: Live, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(wcapi_login.webbrowser, "open", browser(live))
    monkeypatch.setenv("WCAPI_URL", live.url)
    monkeypatch.setenv("WCAPI_TOKEN_FILE", str(tmp_path / "token.json"))
    assert wcapi_login.main([]) == 0
    assert "$(wcapi-login token)" in capsys.readouterr().out


def test_hints_say_uv_run_when_that_is_how_the_command_was_started(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    """`uv run wcapi-login` works in a checkout where plain `wcapi-login` is not on PATH."""
    monkeypatch.setenv("UV_RUN_RECURSION_DEPTH", "1")
    path = tmp_path / "token.json"
    assert (
        wcapi_login.main(
            ["--api-url", "http://localhost:8000", "--token-file", str(path)] + ["token"]
        )
        == 1
    )
    err = capsys.readouterr().err
    assert f"Run: uv run wcapi-login --api-url http://localhost:8000 --token-file {path}" in err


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


def test_idle_connection_does_not_hold_login_past_its_timeout(live: Live, tmp_path: Path):
    """Browsers open spare connections that never send a request."""
    idle: list[socket.socket] = []

    def open_idle_connection(url: str) -> None:
        port = int(query(url)["redirect_uri"].rsplit(":", 1)[1].split("/")[0])
        idle.append(socket.create_connection(("127.0.0.1", port)))

    started = time.monotonic()
    try:
        with pytest.raises(wcapi_login.LoginError, match="Timed out"):
            wcapi_login.login(
                live.url,
                tmp_path / "token.json",
                open_browser=open_idle_connection,
                say=quiet,
                timeout=1.5,
            )
    finally:
        for connection in idle:
            connection.close()
    assert time.monotonic() - started < 8


def test_callback_with_a_non_ascii_state_is_turned_away(live: Live, tmp_path: Path):
    answers: list[int] = []

    def probe(url: str) -> None:
        redirect = query(url)["redirect_uri"]

        def run() -> None:
            answers.append(httpx.get(redirect, params={"state": "\u00e9", "code": "x"}).status_code)

        threading.Thread(target=run, daemon=True).start()

    with pytest.raises(wcapi_login.LoginError, match="Timed out"):
        wcapi_login.login(
            live.url, tmp_path / "token.json", open_browser=probe, say=quiet, timeout=1.5
        )
    assert answers == [400]


def test_script_run_as_a_file_names_itself_in_hints(tmp_path: Path):
    """Someone who downloaded login.py has no `wcapi-login` command to run."""
    script = tmp_path / "wcapi_login.py"
    script.write_text(Path(wcapi_login.__file__).read_text())
    done = subprocess.run(
        [sys.executable, "-I", str(script), "--token-file", str(tmp_path / "none.json"), "token"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 1
    assert f"Run: python3 {script} --token-file {tmp_path / 'none.json'}" in done.stderr
