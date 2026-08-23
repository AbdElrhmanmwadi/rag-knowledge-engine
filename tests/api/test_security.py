import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from helpers.security import hash_password, verify_password, PASSWORD_HASH_PREFIX


class TestHashPassword:
    def test_hash_starts_with_prefix(self):
        hashed = hash_password("mypassword")
        assert hashed.startswith(PASSWORD_HASH_PREFIX)

    def test_different_passwords_produce_different_hashes(self):
        h1 = hash_password("password1")
        h2 = hash_password("password2")
        assert h1 != h2

    def test_same_password_produces_different_hashes_due_to_salt(self):
        h1 = hash_password("password")
        h2 = hash_password("password")
        assert h1 != h2


class TestVerifyPassword:
    def test_correct_password(self):
        hashed = hash_password("mypassword")
        assert verify_password("mypassword", hashed) is True

    def test_wrong_password(self):
        hashed = hash_password("mypassword")
        assert verify_password("wrongpassword", hashed) is False

    def test_empty_password_against_hash(self):
        hashed = hash_password("mypassword")
        assert verify_password("", hashed) is False

    def test_long_password_verification(self):
        long_pw = "x" * 200
        hashed = hash_password(long_pw)
        assert verify_password(long_pw, hashed) is True

    def test_long_password_wrong(self):
        hashed = hash_password("short")
        assert verify_password("x" * 200, hashed) is False
