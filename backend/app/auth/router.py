from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from auth import handler
from auth.cookies import (
    ACCESS_TOKEN_COOKIE,
    REFRESH_TOKEN_COOKIE,
    clear_access_cookie,
    clear_auth_cookies,
    set_access_cookie,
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
    ConflictError,
    ForbiddenError,
    TooManyRequestsError,
    UnauthorizedError,
    UnknownError,
)
from schemas.models import User
from schemas.schema import UserCreate, UserMeResponse, UserResponse
from services.user import create_user_service, get_user_by_email

auth_router = APIRouter(prefix="/auth")


def _resolve_refresh_token(request: Request) -> str:
    token = request.cookies.get(REFRESH_TOKEN_COOKIE)
    if not token:
        raise UnauthorizedError("Refresh token is required")
    return token


def _token_response(access_token: str, refresh_token: str | None = None) -> JSONResponse:
    payload = Token(access_token=access_token, token_type="bearer")
    response = JSONResponse(content=payload.model_dump(exclude_none=True))
    # Access token is httpOnly; the browser attaches it to every backend request.
    set_access_cookie(response, access_token)
    if refresh_token:
        set_auth_cookies(response, refresh_token)
    return response


def _clear_session_response() -> JSONResponse:
    response = JSONResponse(content={"message": "Session cleared"})
    clear_access_cookie(response)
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

    # Rate limit before any account lookup so the endpoint cannot be used as an
    # email-existence oracle.
    client_ip = request.client.host if request.client else "unknown"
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

    if await get_user_by_email(db, user.email):
        await redis_service.release_rate_limit(rate_limit_key, action="register")
        raise ConflictError("Email already exists")

    try:
        return await create_user_service(db, user)
    except Exception:
        await redis_service.release_rate_limit(rate_limit_key, action="register")
        raise


@auth_router.post("/login", status_code=status.HTTP_200_OK)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    # Rate limit login attempts by IP without revealing whether the email exists.
    settings = getSettings()
    client_ip = request.client.host if request.client else "unknown"
    redis_service = request.app.state.redis_service
    acquired = await redis_service.try_acquire_rate_limit(
        f"ip:{client_ip}",
        action="login",
        limit_seconds=settings.LOGIN_RATE_LIMIT_SECONDS,
    )
    if not acquired:
        raise TooManyRequestsError(
            "Too many login attempts. Please try again later."
        )

    user = await authenticate_user(form_data.username, form_data.password, db)
    if not user:
        raise UnauthorizedError("Incorrect email or password")

    settings = getSettings()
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
        raise UnknownError(f"Logout failed: {e}") from e

    return response
