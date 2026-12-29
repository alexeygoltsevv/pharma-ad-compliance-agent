"""Authentication (Argon2id + HS256 JWT) and RBAC authorization primitives."""
from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from pydantic import BaseModel, ConfigDict, ValidationError

Role = Literal["author", "reviewer", "admin"]

ROLE_LEVEL: dict[Role, int] = {
    "author": 1,
    "reviewer": 2,
    "admin": 3,
}

_JWT_ALGORITHM = "HS256"
_DEFAULT_EXPIRE_MINUTES = 60
_MIN_SECRET_BYTES = 32
_PASSWORD_HASHER = PasswordHasher()


class AuthConfigError(RuntimeError):
    """Raised when JWT authentication configuration is missing or invalid."""


class TokenPayload(BaseModel):
    """Validated claims carried by an access JWT."""

    model_config = ConfigDict(frozen=True)

    sub: UUID
    org_id: UUID
    role: Role
    exp: int


class TenantScope(BaseModel):
    """Resolved tenant and brand access boundary required by every repository query.

    `allowed_brand_ids=None` grants org-wide brand access (for `admin` or an
    org-level `reviewer` membership with `brand_id=NULL`). An empty `frozenset()`
    denies access to all brands.
    """

    model_config = ConfigDict(frozen=True)

    org_id: UUID
    user_id: UUID
    role: Role
    allowed_brand_ids: frozenset[UUID] | None


def hash_password(plain: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _PASSWORD_HASHER.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _PASSWORD_HASHER.verify(hashed, plain)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _resolve_secret(secret: str | None = None) -> str:
    key = os.environ.get("PHARMA_AD_JWT_SECRET", "") if secret is None else secret
    if not key or len(key.encode("utf-8")) < _MIN_SECRET_BYTES:
        raise AuthConfigError(
            "PHARMA_AD_JWT_SECRET must be set to a secret of at least 32 UTF-8 bytes"
        )
    return key


def _resolve_expire_minutes(expires_minutes: int | None) -> int:
    if expires_minutes is not None:
        return expires_minutes
    raw = os.environ.get("PHARMA_AD_JWT_EXPIRE_MINUTES", str(_DEFAULT_EXPIRE_MINUTES))
    try:
        minutes = int(raw)
    except ValueError as exc:
        raise AuthConfigError("PHARMA_AD_JWT_EXPIRE_MINUTES must be an integer") from exc
    if minutes <= 0:
        raise AuthConfigError("PHARMA_AD_JWT_EXPIRE_MINUTES must be positive")
    return minutes


def create_access_token(
    user_id: UUID,
    org_id: UUID,
    role: Role,
    *,
    expires_minutes: int | None = None,
    secret: str | None = None,
) -> str:
    """Create a signed HS256 JWT access token."""
    key = _resolve_secret(secret)
    ttl = _resolve_expire_minutes(expires_minutes)
    exp = datetime.now(UTC) + timedelta(minutes=ttl)
    claims = {
        "sub": str(user_id),
        "org_id": str(org_id),
        "role": role,
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(claims, key, algorithm=_JWT_ALGORITHM)


def decode_access_token(token: str, *, secret: str | None = None) -> TokenPayload:
    """Verify signature/expiration and parse a JWT into `TokenPayload`."""
    key = _resolve_secret(secret)
    decoded = jwt.decode(
        token,
        key,
        algorithms=[_JWT_ALGORITHM],
        options={"require": ["sub", "org_id", "role", "exp"]},
    )
    try:
        return TokenPayload.model_validate(decoded)
    except ValidationError as exc:
        raise jwt.InvalidTokenError(f"Invalid access token claims: {exc}") from exc


def has_min_role(role: Role, required: Role) -> bool:
    """Return True when `role` meets or exceeds `required` in the RBAC hierarchy."""
    return ROLE_LEVEL[role] >= ROLE_LEVEL[required]


def require_min_role(role: Role, required: Role, *, action: str = "perform this action") -> None:
    """Raise `PermissionError` if `role` is below `required`."""
    if not has_min_role(role, required):
        raise PermissionError(f"Role '{role}' cannot {action}; requires '{required}' or higher")


def check_brand_access(scope: TenantScope, brand_id: UUID | None) -> bool:
    """Return True when `scope` is permitted to access `brand_id`."""
    if scope.allowed_brand_ids is None:
        return True
    if brand_id is None:
        return False
    return brand_id in scope.allowed_brand_ids
