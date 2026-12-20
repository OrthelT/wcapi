"""Bearer-token auth. A token is either issued by the operator (`Settings.api_tokens`, keyed
by SHA-256 digest) or an access token from EVE SSO sign-in (`wcapi.sso`).

Auth lives in dependencies (not middleware) so it can be scoped per router and shows up in the
OpenAPI spec as a security scheme.
"""

import hashlib
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from wcapi.config import ApiUser

bearer_scheme = HTTPBearer(
    description="Access token from EVE SSO sign-in, or an API token issued by the wcapi operator"
)


def hash_token(token: str) -> str:
    """Digest used as the `Settings.api_tokens` key. Plain SHA-256 is enough because tokens
    are long random strings, not passwords."""
    return hashlib.sha256(token.encode()).hexdigest()


def resolve_user(app: FastAPI, token: str) -> ApiUser | None:
    """Who `token` belongs to, or None. Shared by the REST routes and the MCP endpoint."""
    user = app.state.api_tokens.get(hash_token(token))
    if user is None and app.state.sso is not None:
        user = app.state.sso.provider.user_for_token(token)
    return user


async def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
) -> ApiUser:
    user = resolve_user(request.app, credentials.credentials)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[ApiUser, Depends(authenticate)]


def require_feature(feature: str) -> Callable[..., Coroutine[Any, Any, ApiUser]]:
    """Dependency factory: 403 unless the authenticated user has `feature`."""

    async def checker(user: CurrentUser) -> ApiUser:
        if feature not in user.features:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Feature {feature} required")
        return user

    return checker
