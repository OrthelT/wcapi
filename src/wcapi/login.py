#!/usr/bin/env python3
"""Sign in to wcapi with EVE from a terminal: `wcapi-login`. See README.md "Sign in with EVE".

    wcapi-login           open the browser, sign in with EVE, save the token
    wcapi-login token     print a valid access token, refreshing it when needed
    wcapi-login status    show who is signed in
    wcapi-login logout    delete the saved token

    curl -H "Authorization: Bearer $(wcapi-login token)" https://api.wintercomarkets.space/api/freshness

Python scripts can call `access_token()` instead.

This file uses only the standard library and imports nothing from wcapi, so it also runs on
its own: `python3 login.py`. The API serves a copy at `/login.py`.
"""

import argparse
import base64
import hashlib
import html
import json
import os
import secrets
import shlex
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, cast

DEFAULT_API_URL = "https://api.wintercomarkets.space"
# Time to pick a character and approve in the browser.
LOGIN_TIMEOUT_SECONDS = 300
# Refresh this long before the access token expires, so a request sent now does not arrive late.
EXPIRY_MARGIN_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 20
# How the user starts this program, for hints. `python3 login.py` changes it below.
_program = "wcapi-login"


class LoginError(Exception):
    """A problem to report in one line, with exit status 1."""


class LoginRequired(LoginError):
    """There is no usable saved sign-in. Running `wcapi-login` fixes it."""


class _Refused(LoginError):
    """The server answered with an error status."""

    status = 0


def _command(api_url: str, token_path: Path, word: str = "") -> str:
    """The command line that runs this program against the same API and saved sign-in.
    Hints print it, so it has to work when pasted."""
    parts = [_program]
    # `uv run` sets this variable. The command it started is in the project's environment and
    # usually not on PATH, so plain `wcapi-login` would not be found.
    if _program == "wcapi-login" and "UV_RUN_RECURSION_DEPTH" in os.environ:
        parts.insert(0, "uv run")
    if api_url != default_api_url():
        parts += ["--api-url", shlex.quote(api_url)]
    if token_path != default_token_path():
        parts += ["--token-file", shlex.quote(str(token_path))]
    if word:
        parts.append(word)
    return " ".join(parts)


def default_api_url() -> str:
    return os.environ.get("WCAPI_URL", DEFAULT_API_URL).rstrip("/")


def default_token_path() -> Path:
    override = os.environ.get("WCAPI_TOKEN_FILE")
    if override:
        return Path(override)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "wcapi" / "token.json"


# --- HTTP ----------------------------------------------------------------------------------


def _request(url: str, *, form: dict[str, str] | None = None, body: Any = None) -> dict[str, Any]:
    """GET `url`, or POST a form or a JSON body. Returns the JSON answer.

    Raises LoginError with the server's own explanation when it gives one."""
    data, headers = None, {"Accept": "application/json", "User-Agent": "wcapi-login"}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            answer = json.loads(exc.read())
        except ValueError:
            answer = {}
        error = _Refused(
            str(answer.get("error_description") or answer.get("error") or f"HTTP {exc.code}")
        )
        error.status = exc.code
        raise error from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise LoginError(f"Could not reach {url}: {reason}") from None


# --- the saved sign-in ----------------------------------------------------------------------


def _load(path: Path, api_url: str) -> dict[str, Any] | None:
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    # A file saved for another server is no sign-in for this one.
    if not isinstance(saved, dict) or saved.get("api_url") != api_url:
        return None
    return saved


def _save(path: Path, saved: dict[str, Any]) -> None:
    """Write the file so only this user can read it, replacing it in one step."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".token-")
    try:
        with os.fdopen(fd, "w") as handle:  # mkstemp creates the file with mode 600
            json.dump(saved, handle, indent=2)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _character(access_token: str) -> str | None:
    """The character name inside an access token, for display only. The token's format belongs
    to the server, so this returns None instead of failing when it can't be read."""
    try:
        payload = access_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        name = claims.get("name")
        return name if isinstance(name, str) else None
    except (IndexError, ValueError, AttributeError):
        return None


def _store(
    path: Path, api_url: str, client_id: str, token_endpoint: str, tokens: dict[str, Any]
) -> dict[str, Any]:
    try:
        access, refresh = tokens["access_token"], tokens["refresh_token"]
        expires_at = time.time() + float(tokens["expires_in"])
    except (KeyError, TypeError, ValueError):
        raise LoginError("The server's answer did not contain a token.") from None
    saved = {
        "api_url": api_url,
        "client_id": client_id,
        "token_endpoint": token_endpoint,
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": expires_at,
        "character": _character(access),
    }
    _save(path, saved)
    return saved


# --- signing in -----------------------------------------------------------------------------

_DONE_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>wcapi</title><style>body{{font:16px/1.5 system-ui,sans-serif;background:#10141a;
color:#dfe6ee;display:grid;place-items:center;min-height:100vh;margin:0}}</style></head>
<body><main><h1>{title}</h1><p>{text}</p></main></body></html>"""


class _CallbackServer(HTTPServer):
    """Waits on 127.0.0.1 for the browser to come back from sign-in."""

    expected_state = ""
    result: dict[str, str] | None = None


class _CallbackHandler(BaseHTTPRequestHandler):
    # Browsers open spare connections that never send a request. Without a limit, one of
    # them would hold this single-threaded server past the sign-in timeout.
    timeout = 2

    def do_GET(self) -> None:
        server = cast(_CallbackServer, self.server)
        url = urllib.parse.urlsplit(self.path)
        params = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        # Only the request that carries our state is the answer; anything else on this port
        # (a favicon request, another program probing) is turned away and the wait continues.
        if url.path != "/callback" or not secrets.compare_digest(
            params.get("state", "").encode(), server.expected_state.encode()
        ):
            self._page(400, "Not the sign-in wcapi-login is waiting for", "")
            return
        server.result = params
        if "code" in params:
            self._page(200, "Signed in", "You can close this tab and go back to your terminal.")
        else:
            reason = params.get("error_description") or params.get("error") or "no reason given"
            self._page(400, "Sign-in did not work", reason)

    def _page(self, status: int, title: str, text: str) -> None:
        body = _DONE_PAGE.format(title=html.escape(title), text=html.escape(text)).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: the default prints every request, with the code, to the terminal."""


def login(
    api_url: str | None = None,
    token_path: Path | None = None,
    *,
    open_browser: Callable[[str], Any] | None = None,
    timeout: float = LOGIN_TIMEOUT_SECONDS,
    say: Callable[[str], Any] = lambda text: print(text, file=sys.stderr),
) -> dict[str, Any]:
    """Sign in with EVE in the browser and save the token. Returns what was saved."""
    api_url = (api_url or default_api_url()).rstrip("/")
    token_path = token_path or default_token_path()
    metadata = _request(f"{api_url}/.well-known/oauth-authorization-server")
    try:
        authorize_endpoint = metadata["authorization_endpoint"]
        token_endpoint = metadata["token_endpoint"]
        registration_endpoint = metadata["registration_endpoint"]
    except KeyError:
        raise LoginError(f"{api_url} does not offer EVE sign-in.") from None

    server = _CallbackServer(("127.0.0.1", 0), _CallbackHandler)
    try:
        redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
        client = _request(
            registration_endpoint,
            body={
                "client_name": "wcapi-login",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                # A program on the user's machine can't keep a secret; PKCE protects the code.
                "token_endpoint_auth_method": "none",
            },
        )
        client_id = client["client_id"]
        verifier = secrets.token_urlsafe(64)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        server.expected_state = secrets.token_urlsafe(24)
        url = f"{authorize_endpoint}?" + urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": server.expected_state,
            }
        )
        say("Opening your browser to sign in with EVE. If it does not open, go to:")
        say(url)
        (open_browser or webbrowser.open)(url)

        deadline = time.monotonic() + timeout
        server.timeout = 0.5
        while server.result is None:
            if time.monotonic() >= deadline:
                raise LoginError(
                    "Timed out waiting for the sign-in to finish in the browser. "
                    f"Run again: {_command(api_url, token_path)}"
                )
            server.handle_request()
        result = server.result
    finally:
        server.server_close()

    if "code" not in result:
        reason = result.get("error_description") or result.get("error") or "no reason given"
        raise LoginError(f"Sign-in did not work: {reason}")
    tokens = _request(
        token_endpoint,
        form={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": result["code"],
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        },
    )
    return _store(token_path, api_url, client_id, token_endpoint, tokens)


def access_token(api_url: str | None = None, token_path: Path | None = None) -> str:
    """A valid access token from the saved sign-in, refreshed first when it is about to expire.

    Raises LoginRequired when `wcapi-login` has to be run (again)."""
    api_url = (api_url or default_api_url()).rstrip("/")
    token_path = token_path or default_token_path()
    saved = _load(token_path, api_url)
    if saved is None:
        raise LoginRequired(f"Not signed in to {api_url}. Run: {_command(api_url, token_path)}")
    try:
        if float(saved["expires_at"]) - EXPIRY_MARGIN_SECONDS > time.time():
            return str(saved["access_token"])
        client_id, token_endpoint = saved["client_id"], saved["token_endpoint"]
        form = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": saved["refresh_token"],
        }
    except (KeyError, TypeError, ValueError):
        raise LoginRequired(
            f"{token_path} is not readable. Run: {_command(api_url, token_path)}"
        ) from None
    try:
        tokens = _request(token_endpoint, form=form)
    except _Refused as exc:
        # 400 and 401 mean the server will not renew this sign-in; anything else may pass.
        if exc.status in (400, 401):
            raise LoginRequired(
                f"Your sign-in has ended ({exc}). Run: {_command(api_url, token_path)}"
            ) from None
        raise
    return str(_store(token_path, api_url, client_id, token_endpoint, tokens)["access_token"])


def logout(token_path: Path | None = None) -> bool:
    """Delete the saved sign-in. Returns False when there was none."""
    try:
        (token_path or default_token_path()).unlink()
    except FileNotFoundError:
        return False
    return True


# --- command line ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="wcapi-login",
        description="Sign in to wcapi with EVE. With no command, opens the browser to sign in.",
    )
    parser.add_argument(
        "--api-url",
        default=default_api_url(),
        help="API address (default: $WCAPI_URL or %(default)s)",
    )
    parser.add_argument(
        "--token-file",
        type=Path,
        default=default_token_path(),
        help="where the sign-in is saved (default: $WCAPI_TOKEN_FILE or %(default)s)",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="login",
        choices=("login", "token", "status", "logout"),
        help="login (default), token: print an access token, status, logout",
    )
    args = parser.parse_args(argv)
    api_url, path = args.api_url.rstrip("/"), args.token_file
    try:
        if args.command == "login":
            saved = login(api_url, path)
            print(f"Signed in as {saved['character']}." if saved["character"] else "Signed in.")
            print(f"Saved to {path}. Use it with:")
            token_command = _command(api_url, path, "token")
            print(f'  curl -H "Authorization: Bearer $({token_command})" {api_url}/api/freshness')
        elif args.command == "token":
            print(access_token(api_url, path))
        elif args.command == "status":
            saved = _load(path, api_url)
            if saved is None:
                raise LoginRequired(f"Not signed in to {api_url}. Run: {_command(api_url, path)}")
            print(f"Signed in to {api_url} as {saved.get('character') or 'an EVE character'}.")
            print(f"Saved in {path}.")
        elif logout(path):
            print(f"Signed out: deleted {path}.")
        else:
            print("Not signed in.")
    except LoginError as exc:
        print(f"wcapi-login: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nwcapi-login: cancelled.", file=sys.stderr)
        return 130
    return 0


def run() -> None:
    sys.exit(main())


if __name__ == "__main__":
    _program = f"python3 {shlex.quote(sys.argv[0])}"
    run()
