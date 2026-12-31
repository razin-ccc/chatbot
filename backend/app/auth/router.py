from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from auth import handler
from auth.cookies import (
    REFRESH_TOKEN_COOKIE,
    clear_auth_cookies,
    set_auth_cookies,
)
from auth.model import Token
from auth.service import (
    authenticate_user,
    create_refresh_session,
    get_current_active_user,
    get_session_by_refresh_token,
    logout_service,
    prune_user_sessions,
    revoke_refresh_cookie_session,
    rotate_refresh_token,
    verify_refresh_token,
)
from core.config import getSettings
from core.database import get_db
from core.errors import (
    BadRequest,
    ConflictError,
    ForbiddenError,
    TooManyRequestsError,
    UnauthorizedError,
    UnknownError,
)
from core.logging import logger
from schemas.models import User
from schemas.schema import UserCreate, UserMeResponse, UserResponse
from services.user import create_user_service, normalize_email

auth_router = APIRouter(prefix="/auth")


def _get_client_ip(request: Request) -> str:
    settings = getSettings()
    if settings.TRUST_PROXY_HEADERS:
        real_ip = request.headers.get("x-real-ip")
        if real_ip and real_ip.strip():
            return real_ip.strip()
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            parts = [part.strip() for part in forwarded_for.split(",") if part.strip()]
            if parts:
                return parts[-1]
    return request.client.host if request.client else "unknown"


def _resolve_refresh_token(request: Request) -> str:
    token = request.cookies.get(REFRESH_TOKEN_COOKIE)
    if not token:
        raise UnauthorizedError("Refresh token is required")
    return token


def _token_response(access_token: str, refresh_token: str | None = None) -> JSONResponse:
    payload = Token(access_token=access_token, token_type="bearer")
    response = JSONResponse(content=payload.model_dump(exclude_none=True))
    if refresh_token:
        set_auth_cookies(response, refresh_token)
    return response


def _clear_session_response() -> JSONResponse:
    response = JSONResponse(content={"message": "Session cleared"})
    clear_auth_cookies(response)
    return response


@auth_router.get("/me", status_code=status.HTTP_200_OK, response_model=UserMeResponse)
async def get_me(current_user: User = Depends(get_current_active_user)):
    return UserMeResponse(
        id=current_user.id,
        email=current_user.email,
        permissions=sorted(current_user.permissions),
    )


@auth_router.post("/clear-session", status_code=status.HTTP_200_OK)
async def clear_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Clear auth cookies and revoke the refresh session without requiring an access token."""
    refresh_token = request.cookies.get(REFRESH_TOKEN_COOKIE)
    response = _clear_session_response()

    try:
        await revoke_refresh_cookie_session(db, refresh_token)
    except Exception:
        await db.rollback()

    return response


@auth_router.post(
    "/register", status_code=status.HTTP_201_CREATED, response_model=UserResponse
)
async def register_user(
    request: Request,
    user: UserCreate,
    db: AsyncSession = Depends(get_db),
):
    """Register a new user."""
    settings = getSettings()
    if not settings.ALLOW_PUBLIC_REGISTRATION:
        raise ForbiddenError("Registration is currently disabled")

    client_ip = _get_client_ip(request)
    rate_limit_key = f"ip:{client_ip}"
    redis_service = request.app.state.redis_service
    acquired = await redis_service.try_acquire_rate_limit(
        rate_limit_key,
        action="register",
        limit_seconds=settings.REGISTRATION_RATE_LIMIT_SECONDS,
    )
    if not acquired:
        raise TooManyRequestsError(
            "Too many registration attempts. Please try again later."
        )

    try:
        return await create_user_service(db, user)
    except (ConflictError, BadRequest):
        raise
    except Exception:
        await redis_service.release_rate_limit(rate_limit_key, action="register")
        raise


@auth_router.post("/login", status_code=status.HTTP_200_OK)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    settings = getSettings()
    redis_service = request.app.state.redis_service
    client_ip = _get_client_ip(request)
    normalized_email = normalize_email(form_data.username)

    ip_key = f"ip:{client_ip}"
    account_key = f"email:{normalized_email}"

    ip_allowed = await redis_service.check_rate_limit_quota(
        ip_key,
        action="login_ip",
        max_attempts=settings.LOGIN_IP_RATE_LIMIT_MAX_ATTEMPTS,
    )
    account_allowed = await redis_service.check_rate_limit_quota(
        account_key,
        action="login_account",
        max_attempts=settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
    )
    if not ip_allowed or not account_allowed:
        raise TooManyRequestsError(
            "Too many login attempts. Please try again later."
        )

    user = await authenticate_user(normalized_email, form_data.password, db)
    if not user:
        await redis_service.increment_rate_limit_counter(
            ip_key,
            action="login_ip",
            window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS,
        )
        await redis_service.increment_rate_limit_counter(
            account_key,
            action="login_account",
            window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS,
        )
        raise UnauthorizedError("Incorrect email or password")

    await redis_service.release_rate_limit(account_key, action="login_account")
    await prune_user_sessions(db, user.id, settings.MAX_REFRESH_SESSIONS_PER_USER)

    user_scopes = list(user.permissions)
    access_token = handler.create_access_token(user.email, scopes=user_scopes)
    refresh_token = handler.create_refresh_token(user.email, scopes=user_scopes)
    await create_refresh_session(db, user, refresh_token)

    return _token_response(access_token, refresh_token)


@auth_router.post("/refresh", status_code=status.HTTP_200_OK)
async def refresh_access_token(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    refresh_token = _resolve_refresh_token(request)
    new_access_token, new_refresh_token = await rotate_refresh_token(
        db, refresh_token
    )
    return _token_response(new_access_token, new_refresh_token)


@auth_router.post("/logout", status_code=status.HTTP_200_OK)
async def logout(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Revoke a refresh session. Requires a valid access token."""
    response = _clear_session_response()
    refresh_token = request.cookies.get(REFRESH_TOKEN_COOKIE)

    if not refresh_token:
        return response

    try:
        refresh_user, _ = await verify_refresh_token(refresh_token, db)
        if refresh_user.id != current_user.id:
            raise UnauthorizedError("Refresh token does not belong to current user")

        session = await get_session_by_refresh_token(db, refresh_token)
        if session is not None:
            await logout_service(db, refresh_token, current_user)
    except UnauthorizedError:
        pass
    except Exception as e:
        logger.exception("Logout failed for user %s", current_user.id)
        raise UnknownError("Logout failed") from e

    return response
