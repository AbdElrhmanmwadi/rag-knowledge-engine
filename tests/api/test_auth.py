import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from controllers.auth_controller import AuthController
from helpers.config import Settings
from helpers.jwt import create_access_token, create_token
from models.user_model import User
from routes.schemes.auth import LoginRequest, RegisterRequest, PasswordResetRequest, PasswordResetConfirmRequest


def _settings() -> Settings:
    return Settings(
        APP_NAME="test",
        APP_DESCRIPTION="test",
        APP_VERSION="1.0.0",
        FILE_MAX_SIZE=1,
        FILE_DEFAULT_CHUNK_SIZE=1,
        POSTGRES_USERNAME="u",
        POSTGRES_PASSWORD="p",
        POSTGRES_HOST="h",
        POSTGRES_PORT=5432,
        POSTGRES_DB="d",
        GENERATION_BACKEND="COHERE",
        EMBEDDING_BACKEND="COHERE",
        TRANSLATION_ENGINE="LIBRETRANSLATE",
        VECTOR_DB_BACKEND="PGVECTOR",
        VECTOR_DB_PATH="qdrant_db",
        VECTOR_DB_DISTANCE_METHOD="cosine",
        PRIMARY_LANG="en",
        DEFAULT_LANG="en",
        JWT_SECRET_KEY="test-secret-key-that-is-long-enough-for-testing-purposes-1234567890",
        GOOGLE_CLIENT_ID="test-client-id.apps.googleusercontent.com",
    )


class TestRegister:
    @pytest.mark.asyncio
    async def test_register_success(self, mock_db, settings):
        mock_db.scalar = AsyncMock(return_value=None)
        payload = RegisterRequest(email="new@example.com", username="newuser", password="password123")

        with patch("controllers.auth_controller.send_verification_email", new_callable=AsyncMock):
            result = await AuthController.register(payload, mock_db, settings)

        assert result["message"] == "Check your email"
        mock_db.add.assert_called_once()
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_register_duplicate_email(self, mock_db, settings):
        existing = User(id=1, email="taken@example.com", username="other", hashed_password="hash", auth_provider="local", is_verified=True)
        mock_db.scalar = AsyncMock(return_value=existing)
        payload = RegisterRequest(email="taken@example.com", username="newuser", password="password123")

        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            await AuthController.register(payload, mock_db, settings)
        assert exc_info.value.status_code == 409

    @pytest.mark.asyncio
    async def test_register_duplicate_username(self, mock_db, settings):
        existing = User(id=1, email="other@example.com", username="taken", hashed_password="hash", auth_provider="local", is_verified=True)
        mock_db.scalar = AsyncMock(return_value=existing)
        payload = RegisterRequest(email="new@example.com", username="taken", password="password123")

        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            await AuthController.register(payload, mock_db, settings)
        assert exc_info.value.status_code == 409


class TestLogin:
    @pytest.mark.asyncio
    async def test_login_success(self, mock_db, settings):
        from helpers.security import hash_password
        user = User(
            id=1, email="user@example.com", username="user1",
            hashed_password=hash_password("password123"),
            auth_provider="local", is_verified=True,
        )
        mock_db.scalar = AsyncMock(return_value=user)

        payload = LoginRequest(email="user@example.com", password="password123")
        result = await AuthController.login(payload, mock_db, settings)

        assert "access_token" in result
        assert "refresh_token" in result
        assert result["token_type"] == "bearer"

    @pytest.mark.asyncio
    async def test_login_wrong_password(self, mock_db, settings):
        from helpers.security import hash_password
        user = User(
            id=1, email="user@example.com", username="user1",
            hashed_password=hash_password("password123"),
            auth_provider="local", is_verified=True,
        )
        mock_db.scalar = AsyncMock(return_value=user)

        payload = LoginRequest(email="user@example.com", password="wrongpassword")
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            await AuthController.login(payload, mock_db, settings)
        assert exc_info.value.status_code == 401

    @pytest.mark.asyncio
    async def test_login_nonexistent_user(self, mock_db, settings):
        mock_db.scalar = AsyncMock(return_value=None)
        payload = LoginRequest(email="nobody@example.com", password="password123")

        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            await AuthController.login(payload, mock_db, settings)
        assert exc_info.value.status_code == 401

    @pytest.mark.asyncio
    async def test_login_unverified_email(self, mock_db, settings):
        from helpers.security import hash_password
        user = User(
            id=1, email="user@example.com", username="user1",
            hashed_password=hash_password("password123"),
            auth_provider="local", is_verified=False,
        )
        mock_db.scalar = AsyncMock(return_value=user)

        payload = LoginRequest(email="user@example.com", password="password123")
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            await AuthController.login(payload, mock_db, settings)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_login_google_only_account(self, mock_db, settings):
        user = User(
            id=2, email="google@example.com", username="google_user",
            hashed_password=None, google_id="google-sub-999",
            auth_provider="google", is_verified=True,
        )
        mock_db.scalar = AsyncMock(return_value=user)

        payload = LoginRequest(email="google@example.com", password="password123")
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            await AuthController.login(payload, mock_db, settings)
        assert exc_info.value.status_code == 403


class TestPasswordReset:
    @pytest.mark.asyncio
    async def test_request_password_reset_existing_user(self, mock_db, settings):
        from helpers.security import hash_password
        user = User(
            id=1, email="user@example.com", username="user1",
            hashed_password=hash_password("password123"),
            auth_provider="local", is_verified=True,
        )
        mock_db.scalar = AsyncMock(return_value=user)

        payload = PasswordResetRequest(email="user@example.com")
        with patch("controllers.auth_controller.send_password_reset_email", new_callable=AsyncMock):
            result = await AuthController.request_password_reset(payload, mock_db, settings)

        assert "message" in result

    @pytest.mark.asyncio
    async def test_request_password_reset_nonexistent_user(self, mock_db, settings):
        mock_db.scalar = AsyncMock(return_value=None)
        payload = PasswordResetRequest(email="nobody@example.com")

        result = await AuthController.request_password_reset(payload, mock_db, settings)
        assert "message" in result

    @pytest.mark.asyncio
    async def test_request_password_reset_google_only_user(self, mock_db, settings):
        user = User(
            id=1, email="google@example.com", username="google_user",
            hashed_password=None, google_id="google-sub-999",
            auth_provider="google", is_verified=True,
        )
        mock_db.scalar = AsyncMock(return_value=user)

        payload = PasswordResetRequest(email="google@example.com")
        result = await AuthController.request_password_reset(payload, mock_db, settings)
        assert "message" in result


class TestJWT:
    def test_create_and_decode_access_token(self, settings):
        token = create_access_token(user_id=42, settings=settings)
        from helpers.jwt import decode_token
        payload = decode_token(token, settings=settings, expected_type="access")
        assert payload["sub"] == "42"
        assert payload["type"] == "access"

    def test_decode_wrong_type_raises(self, settings):
        token = create_access_token(user_id=42, settings=settings)
        from helpers.jwt import decode_token
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            decode_token(token, settings=settings, expected_type="refresh")
        assert exc_info.value.status_code == 401

    def test_decode_invalid_token_raises(self, settings):
        from helpers.jwt import decode_token
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            decode_token("invalid.token.here", settings=settings, expected_type="access")
        assert exc_info.value.status_code == 401

    def test_decode_expired_token_raises(self, settings):
        from datetime import timedelta
        from helpers.jwt import create_token, decode_token
        from fastapi import HTTPException

        token = create_token(
            subject="1",
            settings=settings,
            expires_delta=timedelta(seconds=-10),
            token_type="access",
        )
        with pytest.raises(HTTPException) as exc_info:
            decode_token(token, settings=settings, expected_type="access")
        assert exc_info.value.status_code == 401
