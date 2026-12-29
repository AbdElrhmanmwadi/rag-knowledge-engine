from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.auth_controller import AuthController
from helpers.config import Settings, get_settings
from helpers.db import get_db
from helpers.rate_limit import auth_limiter, client_ip
from helpers.reset_password_page import reset_password_page
from routes.schemes.auth import (
    GoogleLoginRequest,
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshRequest,
    TokenResponse,
    RegisterRequest,
    VerifyEmailResponse,
)


auth_router = APIRouter(prefix="/auth", tags=["Auth"])

_QUARTER_HOUR = 15 * 60
_HOUR = 60 * 60


def _limit_ip(request: Request, action: str, limit: int, window_seconds: int) -> None:
    auth_limiter.hit(f"{action}:ip:{client_ip(request)}", limit, window_seconds)


@auth_router.post("/register", response_model=MessageResponse)
async def register(
    request: Request,
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _limit_ip(request, "register", 20, _HOUR)
    return await AuthController.register(payload, db, settings)


@auth_router.post("/login", response_model=TokenResponse)
async def login(
    request: Request,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    # Per account and address, so a stranger cannot lock the owner out from elsewhere.
    account_key = f"login:{client_ip(request)}:{payload.email.lower()}"
    _limit_ip(request, "login", 100, _QUARTER_HOUR)
    auth_limiter.hit(account_key, 10, _QUARTER_HOUR)
    tokens = await AuthController.login(payload, db, settings)
    auth_limiter.reset(account_key)
    return tokens


@auth_router.post("/google", response_model=TokenResponse)
async def google_login(
    request: Request,
    payload: GoogleLoginRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _limit_ip(request, "google", 100, _QUARTER_HOUR)
    return await AuthController.google_login(payload.id_token, db, settings)


@auth_router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: Request,
    payload: RefreshRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _limit_ip(request, "refresh", 300, _QUARTER_HOUR)
    return await AuthController.refresh(payload.refresh_token, db, settings)


@auth_router.post("/logout", response_model=MessageResponse)
async def logout(payload: LogoutRequest, db: AsyncSession = Depends(get_db)):
    return await AuthController.logout(payload.refresh_token, db)


@auth_router.get("/verify-email", response_model=VerifyEmailResponse)
async def verify_email(
    token: str,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    return await AuthController.verify_email(token, db, settings)


@auth_router.post("/request-password-reset", response_model=MessageResponse)
async def request_password_reset(
    request: Request,
    payload: PasswordResetRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    # Counted whether or not the account exists, so the limit reveals nothing.
    _limit_ip(request, "reset-request", 20, _HOUR)
    auth_limiter.hit(f"reset-request:{payload.email.lower()}", 5, _HOUR)
    return await AuthController.request_password_reset(payload, db, settings)


@auth_router.get("/reset-password", response_class=HTMLResponse, include_in_schema=False)
async def reset_password_form():
    """Landing page for the emailed link when no separate web frontend is deployed."""
    return reset_password_page()


@auth_router.post("/reset-password", response_model=MessageResponse)
async def reset_password(
    request: Request,
    payload: PasswordResetConfirmRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _limit_ip(request, "reset", 30, _HOUR)
    return await AuthController.reset_password(payload, db, settings)
