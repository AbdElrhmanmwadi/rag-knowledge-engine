import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from routes.schemes.auth import RegisterRequest, LoginRequest, GoogleLoginRequest, RefreshRequest, LogoutRequest


class TestRegisterValidation:
    def test_valid_register(self):
        req = RegisterRequest(email="user@example.com", username="valid_user", password="password123")
        assert req.email == "user@example.com"

    def test_invalid_email(self):
        with pytest.raises(Exception):
            RegisterRequest(email="not-an-email", username="valid_user", password="password123")

    def test_short_username(self):
        with pytest.raises(Exception):
            RegisterRequest(email="user@example.com", username="ab", password="password123")

    def test_username_invalid_characters(self):
        with pytest.raises(Exception):
            RegisterRequest(email="user@example.com", username="user name!", password="password123")

    def test_short_password(self):
        with pytest.raises(Exception):
            RegisterRequest(email="user@example.com", username="valid_user", password="short")

    def test_long_password(self):
        with pytest.raises(Exception):
            RegisterRequest(email="user@example.com", username="valid_user", password="x" * 129)


class TestLoginValidation:
    def test_valid_login(self):
        req = LoginRequest(email="user@example.com", password="password123")
        assert req.email == "user@example.com"

    def test_invalid_email(self):
        with pytest.raises(Exception):
            LoginRequest(email="bad", password="password123")

    def test_empty_password(self):
        with pytest.raises(Exception):
            LoginRequest(email="user@example.com", password="")


class TestGoogleLoginValidation:
    def test_short_token(self):
        with pytest.raises(Exception):
            GoogleLoginRequest(id_token="short")

    def test_valid_token(self):
        req = GoogleLoginRequest(id_token="x" * 100)
        assert len(req.id_token) == 100


class TestRefreshValidation:
    def test_short_token(self):
        with pytest.raises(Exception):
            RefreshRequest(refresh_token="short")

    def test_valid_token(self):
        req = RefreshRequest(refresh_token="x" * 32)
        assert len(req.refresh_token) == 32


class TestLogoutValidation:
    def test_short_token(self):
        with pytest.raises(Exception):
            LogoutRequest(refresh_token="short")

    def test_valid_token(self):
        req = LogoutRequest(refresh_token="x" * 32)
        assert len(req.refresh_token) == 32
