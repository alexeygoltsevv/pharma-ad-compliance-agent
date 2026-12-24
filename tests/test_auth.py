"""Tests for password hashing, JWT tokens, and RBAC helpers."""
from __future__ import annotations

import uuid

import jwt
import pytest

from pharma_ad_compliance.auth import (
    AuthConfigError,
    TenantScope,
    check_brand_access,
    create_access_token,
    decode_access_token,
    has_min_role,
    hash_password,
    require_min_role,
    verify_password,
)

_TEST_SECRET = "test-secret-key-with-at-least-32-bytes!!"


class TestPasswordHashing:
    def test_argon2_roundtrip(self) -> None:
        hashed = hash_password("Str0ng!Pass#2026")
        assert hashed.startswith("$argon2")
        assert verify_password("Str0ng!Pass#2026", hashed) is True
        assert verify_password("wrong-password", hashed) is False

    def test_verify_password_rejects_malformed_hash(self) -> None:
        assert verify_password("anything", "not-a-valid-argon2-hash") is False


class TestJwtTokens:
    def test_token_roundtrip_with_env_secret(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _TEST_SECRET)
        user_id = uuid.uuid4()
        org_id = uuid.uuid4()

        token = create_access_token(user_id, org_id, "reviewer")
        payload = decode_access_token(token)

        assert payload.sub == user_id
        assert payload.org_id == org_id
        assert payload.role == "reviewer"
        assert payload.exp > 0

    def test_missing_secret_fails_loudly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PHARMA_AD_JWT_SECRET", raising=False)
        with pytest.raises(AuthConfigError):
            create_access_token(uuid.uuid4(), uuid.uuid4(), "author")
        with pytest.raises(AuthConfigError):
            decode_access_token("abc.def.ghi")

    def test_short_secret_fails_loudly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PHARMA_AD_JWT_SECRET", "too-short")
        with pytest.raises(AuthConfigError):
            create_access_token(uuid.uuid4(), uuid.uuid4(), "author")

    def test_expired_token_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _TEST_SECRET)
        token = create_access_token(uuid.uuid4(), uuid.uuid4(), "author", expires_minutes=-5)
        with pytest.raises(jwt.ExpiredSignatureError):
            decode_access_token(token)

    def test_tampered_token_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _TEST_SECRET)
        token = create_access_token(uuid.uuid4(), uuid.uuid4(), "author")
        parts = token.split(".")
        tampered = f"{parts[0]}.{parts[1]}.{'A' if parts[2][0] != 'A' else 'B'}{parts[2][1:]}"
        with pytest.raises(jwt.InvalidSignatureError):
            decode_access_token(tampered)

    def test_wrong_secret_rejected(self) -> None:
        token = create_access_token(uuid.uuid4(), uuid.uuid4(), "admin", secret=_TEST_SECRET)
        other_secret = "another-secret-key-with-at-least-32-bytes!"
        with pytest.raises(jwt.InvalidSignatureError):
            decode_access_token(token, secret=other_secret)

    def test_invalid_role_claim_rejected(self) -> None:
        token = jwt.encode(
            {
                "sub": str(uuid.uuid4()),
                "org_id": str(uuid.uuid4()),
                "role": "superadmin",
                "exp": 4_102_444_800,
            },
            _TEST_SECRET,
            algorithm="HS256",
        )
        with pytest.raises(jwt.InvalidTokenError):
            decode_access_token(token, secret=_TEST_SECRET)


class TestRbacMatrix:
    @pytest.mark.parametrize(
        ("role", "required", "expected"),
        [
            ("author", "author", True),
            ("author", "reviewer", False),
            ("author", "admin", False),
            ("reviewer", "author", True),
            ("reviewer", "reviewer", True),
            ("reviewer", "admin", False),
            ("admin", "author", True),
            ("admin", "reviewer", True),
            ("admin", "admin", True),
        ],
    )
    def test_has_min_role_matrix(self, role: str, required: str, expected: bool) -> None:
        assert has_min_role(role, required) is expected  # type: ignore[arg-type]

    def test_require_min_role_raises_permission_error(self) -> None:
        with pytest.raises(PermissionError, match="reviewer"):
            require_min_role("author", "reviewer", action="edit OHLP")
        with pytest.raises(PermissionError, match="admin"):
            require_min_role("reviewer", "admin", action="read audit logs")
        require_min_role("admin", "admin", action="read audit logs")

    def test_check_brand_access(self) -> None:
        org_id = uuid.uuid4()
        user_id = uuid.uuid4()
        brand_1 = uuid.uuid4()
        brand_2 = uuid.uuid4()

        org_wide = TenantScope(
            org_id=org_id, user_id=user_id, role="admin", allowed_brand_ids=None
        )
        assert check_brand_access(org_wide, brand_1) is True
        assert check_brand_access(org_wide, None) is True

        restricted = TenantScope(
            org_id=org_id,
            user_id=user_id,
            role="author",
            allowed_brand_ids=frozenset({brand_1}),
        )
        assert check_brand_access(restricted, brand_1) is True
        assert check_brand_access(restricted, brand_2) is False
        assert check_brand_access(restricted, None) is False
