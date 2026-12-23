"""The sign-in endpoints: the MCP SDK's OAuth routes plus `/callback`, where EVE sends the
browser back. None of them appear in openapi.json; like `/mcp` they are plain Starlette routes.
"""

import html
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from mcp.server.auth.routes import (
    build_resource_metadata_url,
    create_auth_routes,
    create_protected_resource_routes,
)
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import BaseRoute, Route

from wcapi.config import Settings
from wcapi.sso.alliances import load_alliances
from wcapi.sso.eve import EveClient
from wcapi.sso.provider import SignInFailed, SignInRefused, SsoProvider
from wcapi.sso.signing import Signer

CALLBACK_PATH = "/callback"
CONSENT_PATH = "/consent"
# Long enough to sign in at EVE and, if the first character is refused, to try another.
APPROVAL_COOKIE_SECONDS = 30 * 60
MCP_PATH = "/mcp"
# Where Swagger UI receives the sign-in started on /docs (`api/docs.py`).
DOCS_REDIRECT_PATH = "/docs/oauth2-redirect"
# The sign-in command for REST users, served so they can run it without installing wcapi.
LOGIN_SCRIPT = Path(__file__).parents[1] / "login.py"

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - wcapi</title>
<style>
  body {{ font: 16px/1.5 system-ui, sans-serif; background: #10141a; color: #dfe6ee;
         display: grid; place-items: center; min-height: 100vh; margin: 0; }}
  main {{ max-width: 34rem; padding: 2rem; }}
  h1 {{ font-size: 1.4rem; }}
  a {{ color: #7cc4ff; }}
  button {{ font: inherit; padding: .6rem 1.2rem; border: 0; border-radius: .3rem;
            background: #7cc4ff; color: #10141a; cursor: pointer; }}
</style>
</head>
<body><main><h1>{title}</h1>{body}</main></body>
</html>
"""


def _page(
    status: int,
    title: str,
    *paragraphs: str,
    link: tuple[str, str] | None = None,
    approve: str | None = None,
) -> Response:
    """An HTML page for the person at the browser. Every value is escaped: character names and
    error text come from outside. `approve` adds the button that approves that consent request."""
    body = "".join(f"<p>{html.escape(text)}</p>" for text in paragraphs)
    if link is not None:
        url, label = link
        body += f'<p><a href="{html.escape(url, quote=True)}">{html.escape(label)}</a></p>'
    if approve is not None:
        body += (
            f'<form method="post" action="{CONSENT_PATH}">'
            f'<input type="hidden" name="request" value="{html.escape(approve, quote=True)}">'
            "<button>Continue to EVE sign-in</button></form>"
        )
    return HTMLResponse(
        _PAGE.format(title=html.escape(title), body=body),
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            # Not no-referrer: browsers then send "Origin: null" with the consent form, and
            # `approve` refuses it. same-origin still tells other sites nothing.
            "Referrer-Policy": "same-origin",
            # frame-ancestors: the consent page must not be shown inside another site's frame,
            # where a click could be steered.
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
            ),
        },
    )


@dataclass
class Sso:
    provider: SsoProvider
    eve: EveClient
    routes: list[BaseRoute]
    alliances: dict[int, str]
    # Sent on a 401 from /mcp so MCP clients can find the authorization server.
    resource_metadata_url: str


def build_sso(
    settings: Settings,
    *,
    features: frozenset[str],
    user_agent: str,
    eve_transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.time,
) -> Sso:
    """Build the sign-in provider and its routes from settings where `sso_enabled` is true."""
    assert settings.eve_client_id and settings.eve_client_secret
    assert settings.public_url and settings.sso_signing_key
    public_url = settings.public_url
    alliances = load_alliances(Path(settings.authorized_alliances_file))
    eve = EveClient(
        client_id=settings.eve_client_id,
        client_secret=settings.eve_client_secret.get_secret_value(),
        callback_url=public_url + CALLBACK_PATH,
        user_agent=user_agent,
        transport=eve_transport,
    )
    provider = SsoProvider(
        signer=Signer(settings.sso_signing_key.get_secret_value()),
        eve=eve,
        alliances=alliances,
        redirect_allowlist=settings.sso_redirect_allowlist,
        features=features,
        consent_url=public_url + CONSENT_PATH,
        docs_redirect_url=public_url + DOCS_REDIRECT_PATH,
        esi_grace=settings.esi_grace_hours * 60 * 60,
        clock=clock,
    )

    expired = (
        400,
        "Sign-in link expired",
        "Go back to the application you were connecting and start signing in again.",
    )

    async def consent(request: Request) -> Response:
        """Show which site a hosted sign-in is for. Approving is a POST from this page."""
        consent_request = request.query_params.get("request", "")
        found = provider.consent(consent_request)
        if found is None:
            return _page(*expired)
        site, client_name = found
        named = f' (it calls itself "{client_name}")' if client_name else ""
        return _page(
            200,
            f"Connect {site} to wcapi?",
            f"An application at {site}{named} is asking to use wcapi as your EVE character.",
            f"Continue only if you started this yourself, in your own account at {site}. "
            "If someone sent you this link, close this page.",
            approve=consent_request,
        )

    async def approve(request: Request) -> Response:
        # Browsers put the page's origin on every POST. Another site can make a browser send
        # this request, but not with wcapi's origin, so it can't approve on the user's behalf.
        if request.headers.get("origin") != public_url:
            return _page(403, "Sign-in did not work", "Approve the sign-in on wcapi's own page.")
        form = await request.form()
        consent_request = form.get("request")
        approved = provider.approve(consent_request) if isinstance(consent_request, str) else None
        if approved is None:
            return _page(*expired)
        eve_url, approval = approved
        response = RedirectResponse(eve_url, status_code=303, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            approval_cookie,
            approval,
            max_age=APPROVAL_COOKIE_SECONDS,
            path="/",
            secure=secure,
            httponly=True,
            # Lax: sent when EVE redirects the browser back to /callback, not on requests
            # other sites make in the background.
            samesite="lax",
        )
        return response

    async def callback(request: Request) -> Response:
        code = request.query_params.get("code")
        if not code:
            # EVE sends no code when the user cancels on its page.
            return _page(
                400,
                "Sign-in was not completed",
                "EVE did not confirm the sign-in. Go back to your application and start again.",
            )
        try:
            url = await provider.complete_sign_in(
                code, request.query_params.get("state", ""), request.cookies.get(approval_cookie)
            )
        except SignInRefused as refused:
            return _page(
                403,
                "No access for this character",
                f"{refused.character.name} is not in an alliance that has access to wcapi.",
                "If you have a character in an alliance that does, sign in with that one.",
                link=(refused.retry_url, "Sign in with a different character"),
            )
        except SignInFailed as failed:
            return _page(failed.status, "Sign-in did not work", failed.message)
        return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})

    # The __Host- prefix makes browsers accept the cookie only from this exact host over
    # https, so a sibling subdomain can't plant one. Plain http (local development) can't use it.
    secure = public_url.startswith("https://")
    approval_cookie = "__Host-wcapi-consent" if secure else "wcapi-consent"

    async def login_script(request: Request) -> Response:
        return PlainTextResponse(LOGIN_SCRIPT.read_text(), media_type="text/x-python")

    issuer = AnyHttpUrl(public_url)
    resource = AnyHttpUrl(public_url + MCP_PATH)
    routes: list[BaseRoute] = [
        *create_auth_routes(
            provider,
            issuer,
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=False),
        ),
        *create_protected_resource_routes(
            resource_url=resource, authorization_servers=[issuer], resource_name="wcapi"
        ),
        Route(CONSENT_PATH, endpoint=consent, methods=["GET"]),
        Route(CONSENT_PATH, endpoint=approve, methods=["POST"]),
        Route(CALLBACK_PATH, endpoint=callback, methods=["GET"]),
        Route("/login.py", endpoint=login_script, methods=["GET"]),
    ]
    return Sso(
        provider=provider,
        eve=eve,
        routes=routes,
        alliances=alliances,
        resource_metadata_url=str(build_resource_metadata_url(resource)),
    )
