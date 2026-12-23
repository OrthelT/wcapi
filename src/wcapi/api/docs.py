"""The interactive docs page (`/docs`) when EVE sign-in is on. With it off, FastAPI's own page
is served, where the user pastes an API token.

Swagger UI runs the sign-in itself, as an OAuth client of wcapi (`DOCS_CLIENT_ID`). It learns
how from the security scheme in the OpenAPI spec. `docs.html` replaces its sign-in dialog.
"""

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_oauth2_redirect_html
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse
from starlette.routing import Route

from wcapi.api.auth import bearer_scheme
from wcapi.sso.routes import DOCS_REDIRECT_PATH

DOCS_PATH = "/docs"
PAGE = Path(__file__).with_name("docs.html")
# The login button EVE provides for sites that use its sign-in.
EVE_LOGIN_BUTTON = Path(__file__).with_name("eve-sso-login-black-small.png")
SCHEME = "EveSignIn"


async def _docs(request: Request) -> HTMLResponse:
    return HTMLResponse(PAGE.read_text())


async def _oauth2_redirect(request: Request) -> HTMLResponse:
    return get_swagger_ui_oauth2_redirect_html()


async def _eve_login_button(request: Request) -> FileResponse:
    return FileResponse(EVE_LOGIN_BUTTON, headers={"Cache-Control": "public, max-age=86400"})


def add_eve_sign_in_docs(app: FastAPI, public_url: str) -> None:
    """Serve the docs page with EVE sign-in and declare EVE sign-in in `app`'s spec, in place
    of the pasted bearer token. API tokens still work on every route; the page does not offer
    them. It is not a FastAPI dependency because it depends on the settings: the addresses are
    the server's own, and with sign-in off they do not exist."""
    app.router.routes.extend(
        [
            Route(DOCS_PATH, endpoint=_docs),
            Route(DOCS_REDIRECT_PATH, endpoint=_oauth2_redirect),
            Route("/docs/eve-login.png", endpoint=_eve_login_button),
        ]
    )
    generate = app.openapi

    def openapi() -> dict[str, Any]:
        spec = generate()
        schemes = spec["components"]["securitySchemes"]
        if SCHEME in schemes:  # `generate` returns the same dict every time
            return spec
        del schemes[bearer_scheme.scheme_name]
        schemes[SCHEME] = {
            "type": "oauth2",
            "description": "Authorize with your Eve Account",
            "flows": {
                "authorizationCode": {
                    "authorizationUrl": f"{public_url}/authorize",
                    "tokenUrl": f"{public_url}/token",
                    "scopes": {},
                }
            },
        }
        bearer = [{bearer_scheme.scheme_name: []}]
        for path in spec["paths"].values():
            for operation in path.values():
                if operation.get("security") == bearer:
                    operation["security"] = [{SCHEME: []}]
        return spec

    app.openapi = openapi  # type: ignore[method-assign]
