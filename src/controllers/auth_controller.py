import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import re
from secrets import randbelow, token_urlsafe

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from helpers.config import Settings
from helpers.email import send_password_reset_email, send_verification_email
from helpers.google_auth import verify_google_id_token
from helpers.jwt import (
    create_access_token,
    create_email_verification_token,
    create_password_reset_token,
    decode_token,
    password_hash_fingerprint,
)
from helpers.security import hash_password, verify_password
from models.token_model import RefreshToken
from models.user_model import User
from routes.schemes.auth import (
    LoginRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RegisterRequest,
)


# After a rotation the previous refresh token keeps working for this long, so a client
# whose response was lost (or that refreshed twice in parallel) is not signed out.
REFRESH_ROTATION_GRACE = timedelta(seconds=60)


class AuthController:
    @staticmethod
    def _hash_refresh_token(refresh_token: str) -> str:
        """Digest stored instead of the token, so a leaked table cannot be replayed.

        A plain SHA-256 is enough: the token is 64 random bytes, not a password.
        """
        return hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()

    @staticmethod
    async def _find_user_by_email(email: str, db: AsyncSession) -> User | None:
        """Case-insensitive lookup; an exact match wins if old rows differ only by case."""
        return await db.scalar(
            select(User)
            .where(func.lower(User.email) == email.lower())
            .order_by((User.email == email).desc(), User.id)
            .limit(1)
        )

    @staticmethod
    async def register(payload: RegisterRequest, db: AsyncSession, settings: Settings) -> dict[str, str]:
        existing_user = await db.scalar(
            select(User)
            .where((func.lower(User.email) == payload.email.lower()) | (User.username == payload.username))
            .limit(1)
        )
        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email or username already registered",
            )

        user = User(
            email=payload.email.lower(),
            username=payload.username,
            hashed_password=await asyncio.to_thread(hash_password, payload.password),
            auth_provider="local",
            is_verified=False,
        )
        db.add(user)
        await db.flush()

        verification_token = create_email_verification_token(
            user_id=user.id,
            email=user.email,
            settings=settings,
        )
        await send_verification_email(user.email, verification_token, settings)

        await db.commit()
        return {"message": "Check your email"}

    @staticmethod
    async def login(payload: LoginRequest, db: AsyncSession, settings: Settings) -> dict[str, str]:
        user = await AuthController._find_user_by_email(payload.email, db)
        if (
            not user
            or not user.hashed_password
            or not await asyncio.to_thread(verify_password, payload.password, user.hashed_password)
        ):
            if user and not user.hashed_password:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This account uses Google sign-in",
                )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

        if not user.is_verified:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Email is not verified")

        return await AuthController._issue_tokens(user.id, db, settings)

    @staticmethod
    async def google_login(id_token: str, db: AsyncSession, settings: Settings) -> dict[str, str]:
        # Fetches Google's certificates over HTTP, so keep it off the event loop.
        google_user = await asyncio.to_thread(verify_google_id_token, id_token, settings=settings)

        user = await db.scalar(select(User).where(User.google_id == google_user.google_id))
        if not user:
            user = await AuthController._find_user_by_email(google_user.email, db)
            if user:
                if user.google_id and user.google_id != google_user.google_id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Email linked to a different Google account",
                    )
                if not user.is_verified:
                    # Nobody proved ownership of this address before, so the password may
                    # belong to someone who registered it first. Drop it and any session.
                    user.hashed_password = None
                    await db.execute(delete(RefreshToken).where(RefreshToken.user_id == user.id))
                user.google_id = google_user.google_id
                user.is_verified = True
                user.auth_provider = "both" if user.hashed_password else "google"
            else:
                username = await AuthController._generate_unique_username(google_user.email, db)
                user = User(
                    email=google_user.email.lower(),
                    username=username,
                    hashed_password=None,
                    google_id=google_user.google_id,
                    auth_provider="google",
                    is_verified=True,
                )
                db.add(user)
                await db.flush()

        return await AuthController._issue_tokens(user.id, db, settings)

    @staticmethod
    async def refresh(refresh_token: str, db: AsyncSession, settings: Settings) -> dict[str, str]:
        token_record = await db.scalar(
            select(RefreshToken).where(
                RefreshToken.token == AuthController._hash_refresh_token(refresh_token)
            )
        )
        if not token_record:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

        now = datetime.now(timezone.utc)
        if token_record.expires_at <= now:
            await db.delete(token_record)
            await db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token has expired")

        user_id = token_record.user_id
        token_record.expires_at = min(token_record.expires_at, now + REFRESH_ROTATION_GRACE)
        return await AuthController._issue_tokens(user_id, db, settings)

    @staticmethod
    async def logout(refresh_token: str, db: AsyncSession) -> dict[str, str]:
        await db.execute(
            delete(RefreshToken).where(
                RefreshToken.token == AuthController._hash_refresh_token(refresh_token)
            )
        )
        await db.commit()
        return {"message": "Logged out"}

    @staticmethod
    async def verify_email(token: str, db: AsyncSession, settings: Settings) -> dict[str, str]:
        payload = decode_token(token, settings=settings, expected_type="email_verification")
        user_id = int(payload["sub"])
        email = payload.get("email")

        user = await db.scalar(select(User).where(User.id == user_id))
        if not user or user.email.lower() != str(email or "").lower():
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid verification token")

        if not user.is_verified:
            user.is_verified = True
            await db.commit()

        return {"message": "Email verified successfully"}

    @staticmethod
    async def _issue_tokens(user_id: int, db: AsyncSession, settings: Settings) -> dict[str, str]:
        access_token = create_access_token(user_id=user_id, settings=settings)
        refresh_token, expires_at = AuthController._new_refresh_token(settings)

        # Rotation leaves short-lived rows behind; clear this user's expired ones.
        await db.execute(
            delete(RefreshToken).where(
                RefreshToken.user_id == user_id,
                RefreshToken.expires_at <= datetime.now(timezone.utc),
            )
        )
        db.add(
            RefreshToken(
                token=AuthController._hash_refresh_token(refresh_token),
                user_id=user_id,
                expires_at=expires_at,
            )
        )
        await db.commit()

        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
        }

    @staticmethod
    async def _generate_unique_username(email: str, db: AsyncSession) -> str:
        base = re.sub(r"[^A-Za-z0-9_.-]", "", email.split("@", 1)[0])[:60]
        if len(base) < 3:
            base = "user"

        username = base
        while await db.scalar(select(User).where(User.username == username)):
            username = f"{base}_{randbelow(9000) + 1000}"[:80]

        return username

    @staticmethod
    def _new_refresh_token(settings: Settings) -> tuple[str, datetime]:
        expires_at = datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
        return token_urlsafe(64), expires_at

    @staticmethod
    async def request_password_reset(
        payload: PasswordResetRequest,
        db: AsyncSession,
        settings: Settings,
    ) -> dict[str, str]:
        user = await AuthController._find_user_by_email(payload.email, db)
        # Google-only accounts have no password to reset; skip silently so the
        # response stays identical and reveals nothing about the account.
        if user and user.hashed_password:
            reset_token = create_password_reset_token(
                user_id=user.id,
                email=user.email,
                hashed_password=user.hashed_password,
                settings=settings,
            )
            await send_password_reset_email(user.email, reset_token, settings)

        return {"message": "If an account with that email exists, a password reset link has been sent"}

    @staticmethod
    async def reset_password(
        payload: PasswordResetConfirmRequest,
        db: AsyncSession,
        settings: Settings,
    ) -> dict[str, str]:
        token_payload = decode_token(payload.token, settings=settings, expected_type="password_reset")
        user_id = int(token_payload["sub"])

        user = await db.scalar(select(User).where(User.id == user_id))
        if (
            not user
            or user.email.lower() != str(token_payload.get("email") or "").lower()
            or password_hash_fingerprint(user.hashed_password) != token_payload.get("pwd")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or already used reset token",
            )

        user.hashed_password = await asyncio.to_thread(hash_password, payload.new_password)
        # A reset proves control of the email, so the account counts as verified.
        user.is_verified = True
        # Force every existing session to log in again with the new password.
        await db.execute(delete(RefreshToken).where(RefreshToken.user_id == user.id))
        await db.commit()

        return {"message": "Password has been reset successfully"}
