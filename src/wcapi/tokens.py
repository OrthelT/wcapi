"""Token admin entry point: `wcapi-token add|revoke|list|set-features|replace`.
See docs/deployment.md "API tokens".

Edits the `WCAPI_API_TOKENS=` line of a settings file (default `/etc/wcapi/esi-api.env`, the
production file) and leaves every other line as it was. Only the SHA-256 digest is written;
`add` prints the token once and it can't be recovered afterwards.
"""

import argparse
import json
import re
import secrets
import sys
from pathlib import Path

from pydantic import ValidationError

from wcapi import envfile
from wcapi.api.auth import hash_token
from wcapi.config import SHA256_HEX, ApiUser

DEFAULT_ENV_FILE = Path("/etc/wcapi/esi-api.env")
KEY = "WCAPI_API_TOKENS"
# Feature names the routers check with `require_feature`.
FEATURES = ("MARKETS", "DOCTRINES")
FEATURE_HELP: dict[str, str] = {
    "MARKETS": "/api/market/* and the MCP market tools",
    "DOCTRINES": "/api/doctrines, /api/fits and the MCP doctrine tools",
}
USERNAME = re.compile(r"[A-Za-z0-9._-]{1,64}")


class TokenError(Exception):
    """A problem to report to the operator in one line, with exit status 1."""


def load(path: Path) -> tuple[list[str], dict[str, ApiUser]]:
    """Return the file's lines and its parsed tokens."""
    try:
        lines = envfile.read_lines(path)
    except FileNotFoundError:
        hint = (
            " Run this on the API server, or pass --env-file .env on your workstation."
            if path == DEFAULT_ENV_FILE
            else ""
        )
        raise TokenError(f"{path} does not exist.{hint}") from None
    except PermissionError:
        raise TokenError(f"Can't read {path}. Your account needs the wcapi-admin group.") from None

    raw = envfile.get_value(lines, KEY) or ""  # python-dotenv allows quoting in a local .env
    if not raw:
        return lines, {}
    try:
        entries = json.loads(raw)
        tokens = {key: ApiUser.model_validate(value) for key, value in entries.items()}
    except (json.JSONDecodeError, AttributeError, ValidationError) as exc:
        raise TokenError(f"{KEY} in {path} is not valid: {exc}") from None
    for key, user in tokens.items():
        if not SHA256_HEX.fullmatch(key):
            raise TokenError(
                f"The key for {user.username!r} in {path} is not a SHA-256 digest "
                f"({key!r}). Delete that entry by hand, then run this again."
            )
    return lines, tokens


def save(path: Path, lines: list[str], tokens: dict[str, ApiUser]) -> None:
    """Rewrite the token line in place, keeping the file's owner and mode."""
    value = json.dumps(
        {
            key: {"username": user.username, "features": sorted(user.features)}
            for key, user in tokens.items()
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    envfile.write_lines(path, envfile.set_value(lines, KEY, value))


def validate_username(username: str) -> None:
    if not USERNAME.fullmatch(username):
        raise TokenError("Use 1 to 64 letters, digits, dots, underscores or hyphens for the name.")


def _check_features(features: list[str]) -> None:
    unknown = sorted(set(features) - set(FEATURES))
    if unknown:
        raise TokenError(f"Unknown feature {', '.join(unknown)}. Use: {', '.join(FEATURES)}.")


def users(path: Path) -> list[ApiUser]:
    """Everyone with a token, sorted by username."""
    _, tokens = load(path)
    return sorted(tokens.values(), key=lambda user: user.username)


def add(path: Path, username: str, features: list[str]) -> str:
    validate_username(username)
    _check_features(features)
    lines, tokens = load(path)
    if any(user.username == username for user in tokens.values()):
        raise TokenError(f"{username!r} already has a token. Revoke it first to issue a new one.")
    token = secrets.token_urlsafe(32)
    tokens[hash_token(token)] = ApiUser(username=username, features=frozenset(features))
    save(path, lines, tokens)
    return token


def revoke(path: Path, username: str) -> None:
    lines, tokens = load(path)
    kept = {key: user for key, user in tokens.items() if user.username != username}
    if len(kept) == len(tokens):
        raise TokenError(f"No token for {username!r}.")
    save(path, lines, kept)


def _find(tokens: dict[str, ApiUser], username: str) -> str:
    for key, user in tokens.items():
        if user.username == username:
            return key
    raise TokenError(f"No token for {username!r}.")


def set_features(path: Path, username: str, features: list[str]) -> None:
    """Change what a user's token may reach; the token itself stays the same."""
    lines, tokens = load(path)
    key = _find(tokens, username)
    _check_features(features)
    tokens[key] = ApiUser(username=username, features=frozenset(features))
    save(path, lines, tokens)


def replace(path: Path, username: str) -> str:
    """Issue a new token with the user's current features; the old one stops working."""
    lines, tokens = load(path)
    user = tokens.pop(_find(tokens, username))
    token = secrets.token_urlsafe(32)
    tokens[hash_token(token)] = user
    save(path, lines, tokens)
    return token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="wcapi-token",
        description="Issue, revoke, change and list API bearer tokens. Restart the API afterwards.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help=f"settings file to edit (default: {DEFAULT_ENV_FILE}; use .env locally)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    add_cmd = commands.add_parser("add", help="issue a token and print it once")
    add_cmd.add_argument("username", help="who the token is for, e.g. alice-frontend")
    add_cmd.add_argument(
        "features", nargs="*", metavar="FEATURE", help=f"any of: {' '.join(FEATURES)}"
    )
    revoke_cmd = commands.add_parser("revoke", help="delete a user's token")
    revoke_cmd.add_argument("username")
    set_cmd = commands.add_parser(
        "set-features", help="change a user's features, keeping the token"
    )
    set_cmd.add_argument("username")
    set_cmd.add_argument(
        "features", nargs="*", metavar="FEATURE", help=f"any of: {' '.join(FEATURES)}"
    )
    replace_cmd = commands.add_parser(
        "replace", help="issue a new token with the same features and print it once"
    )
    replace_cmd.add_argument("username")
    commands.add_parser("list", help="show who has a token and their features")
    args = parser.parse_args(argv)

    path: Path = args.env_file
    try:
        if args.command == "add":
            token = add(path, args.username, args.features)
            features = " ".join(sorted(args.features)) or "none (/api/freshness only)"
            print(f"Added {args.username!r} with features: {features}")
            print(f"Token: {token}")
            print("Send the token to the user now. It is not stored and can't be shown again.")
        elif args.command == "set-features":
            set_features(path, args.username, args.features)
            features = " ".join(sorted(args.features)) or "none (/api/freshness only)"
            print(f"{args.username!r} now has features: {features}")
        elif args.command == "replace":
            token = replace(path, args.username)
            print(f"Replaced the token for {args.username!r}. The old one no longer works.")
            print(f"Token: {token}")
            print("Send the token to the user now. It is not stored and can't be shown again.")
        elif args.command == "revoke":
            revoke(path, args.username)
            print(f"Revoked the token for {args.username!r}.")
        else:
            listed = users(path)
            if not listed:
                print("No tokens.")
            for user in listed:
                print(f"{user.username}\t{' '.join(sorted(user.features)) or '-'}")
            return 0
    except TokenError as exc:
        print(f"wcapi-token: {exc}", file=sys.stderr)
        return 1
    except PermissionError:
        print(
            f"wcapi-token: Can't write {path}. Your account needs the wcapi-admin group.",
            file=sys.stderr,
        )
        return 1

    if path == DEFAULT_ENV_FILE:
        print(
            "Now restart the API: open wcapi-admin and choose Restart, "
            "or run: systemctl restart esi-api"
        )
    else:
        print("Now restart the API so it reloads the tokens.")
    return 0


def run() -> None:
    sys.exit(main())
