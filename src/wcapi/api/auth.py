"""Stub auth. Fake users/tokens; swap `authenticate_jwt` internals for real JWT validation later.

Auth lives in dependencies (not middleware) so it can be scoped per router and shows up in the
OpenAPI spec as a security scheme.
"""

from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel


class User(BaseModel):
    username: str
    features: frozenset[str] = frozenset()


# token -> user. Toy data only.
FAKE_USERS: dict[str, User] = {
    "token-alice": User(username="alice", features=frozenset({"MARKETS", "DOCTRINES"})),
    "token-bob": User(username="bob"),
}

bearer_scheme = HTTPBearer(
    description="Toy tokens: `token-alice` (MARKETS, DOCTRINES), `token-bob` (none)"
)


async def authenticate_jwt(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
) -> User:
    user = FAKE_USERS.get(credentials.credentials)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[User, Depends(authenticate_jwt)]


def require_feature(feature: str) -> Callable[..., Coroutine[Any, Any, User]]:
    """Dependency factory: 403 unless the authenticated user has `feature`."""

    async def checker(user: CurrentUser) -> User:
        if feature not in user.features:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Feature {feature} required")
        return user

    return checker
