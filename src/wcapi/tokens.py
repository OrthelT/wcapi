"""Token admin entry point: `wcapi-token add|revoke|list`. See README.md "API tokens".

Edits the `WCAPI_API_TOKENS=` line of a settings file (default `/etc/esi-api.env`, the
production file) and leaves every other line as it was. Only the SHA-256 digest is written;
`add` prints the token once and it can't be recovered afterwards.
"""

import argparse
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

from pydantic import ValidationError

from wcapi.api.auth import hash_token
from wcapi.config import SHA256_HEX, ApiUser

DEFAULT_ENV_FILE = Path("/etc/esi-api.env")
PREFIX = "WCAPI_API_TOKENS="
# Feature names the routers check with `require_feature`.
FEATURES = ("MARKETS", "DOCTRINES")


class TokenError(Exception):
    """A problem to report to the operator in one line, with exit status 1."""


def load(path: Path) -> tuple[list[str], dict[str, ApiUser]]:
    """Return the file's lines and its parsed tokens."""
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        hint = (
            " Run this on the API server, or pass --env-file .env on your workstation."
            if path == DEFAULT_ENV_FILE
            else ""
        )
        raise TokenError(f"{path} does not exist.{hint}") from None
    except PermissionError:
        raise TokenError(f"Can't read {path}. Run with sudo.") from None

    raw = next((line.removeprefix(PREFIX) for line in lines if line.startswith(PREFIX)), "")
    raw = raw.strip().strip("'")  # python-dotenv allows quoting in a local .env
    if not raw:
        return lines, {}
    try:
        entries = json.loads(raw)
        tokens = {key: ApiUser.model_validate(value) for key, value in entries.items()}
    except (json.JSONDecodeError, AttributeError, ValidationError) as exc:
        raise TokenError(f"{PREFIX.rstrip('=')} in {path} is not valid: {exc}") from None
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
    new_line = PREFIX + value
    if any(line.startswith(PREFIX) for line in lines):
        lines = [new_line if line.startswith(PREFIX) else line for line in lines]
    else:
        lines = [*lines, new_line]

    # Write a temporary file beside the original and rename it over, so a crash never leaves
    # a half-written settings file.
    st = path.stat()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(tmp, st.st_mode & 0o777)
        if (os.getuid(), os.getgid()) != (st.st_uid, st.st_gid):
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def add(path: Path, username: str, features: list[str]) -> str:
    unknown = sorted(set(features) - set(FEATURES))
    if unknown:
        raise TokenError(f"Unknown feature {', '.join(unknown)}. Use: {', '.join(FEATURES)}.")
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="wcapi-token",
        description="Issue, revoke and list API bearer tokens. Restart the API afterwards.",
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
        elif args.command == "revoke":
            revoke(path, args.username)
            print(f"Revoked the token for {args.username!r}.")
        else:
            _, tokens = load(path)
            if not tokens:
                print("No tokens.")
            for user in sorted(tokens.values(), key=lambda u: u.username):
                print(f"{user.username}\t{' '.join(sorted(user.features)) or '-'}")
            return 0
    except TokenError as exc:
        print(f"wcapi-token: {exc}", file=sys.stderr)
        return 1
    except PermissionError:
        print(f"wcapi-token: Can't write {path}. Run with sudo.", file=sys.stderr)
        return 1

    if path == DEFAULT_ENV_FILE:
        print("Now restart the API: sudo systemctl restart esi-api")
    else:
        print("Now restart the API so it reloads the tokens.")
    return 0


def run() -> None:
    sys.exit(main())
