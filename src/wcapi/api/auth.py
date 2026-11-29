"""Bearer-token auth. Tokens come from `Settings.api_tokens`, keyed by SHA-256 digest.

Auth lives in dependencies (not middleware) so it can be scoped per router and shows up in the
OpenAPI spec as a security scheme. To move to EVE SSO, replace the body of `authenticate`.
"""

import hashlib
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from wcapi.config import ApiUser

bearer_scheme = HTTPBearer(description="API token issued by the wcapi operator")


def hash_token(token: str) -> str:
    """Digest used as the `Settings.api_tokens` key. Plain SHA-256 is enough because tokens
    are long random strings, not passwords."""
    return hashlib.sha256(token.encode()).hexdigest()


async def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
) -> ApiUser:
    user = request.app.state.api_tokens.get(hash_token(credentials.credentials))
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
