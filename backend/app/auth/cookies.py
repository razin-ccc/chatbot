from fastapi import Response

from auth import handler
from core.config import getSettings

REFRESH_TOKEN_COOKIE = "refresh_token"
ACCESS_TOKEN_COOKIE = "access_token"
SESSION_COOKIE = "has_session"
REFRESH_COOKIE_PATH = "/auth"


def _cookie_secure() -> bool:
    return getSettings().ENVIRONMENT != "local"


def _cookie_samesite() -> str:
    """Cross-site (Vercel frontend + Render/Railway backend) needs 'none'.

    SameSite=None requires Secure, which is only safe over HTTPS, so 'lax'
    is kept for local development over HTTP.
    """
    if getSettings().ENVIRONMENT == "local":
        return "lax"
    return "none"


def _refresh_max_age() -> int:
    return int(handler.REFRESH_TOKEN_EXPIRE_DAYS.total_seconds())


def set_auth_cookies(response: Response, refresh_token: str) -> None:
    secure = _cookie_secure()
    samesite = _cookie_samesite()
    max_age = _refresh_max_age()

    response.set_cookie(
        key=REFRESH_TOKEN_COOKIE,
        value=refresh_token,
        httponly=True,
        secure=secure,
        samesite=samesite,
        max_age=max_age,
        path=REFRESH_COOKIE_PATH,
    )
    response.set_cookie(
        key=SESSION_COOKIE,
        value="1",
        httponly=True,
        secure=secure,
        samesite=samesite,
        max_age=max_age,
        path="/",
    )


def set_access_cookie(response: Response, access_token: str) -> None:
    """Set the short-lived access token as an httpOnly cookie.

    The browser sends it automatically on every same-site/cross-site (SameSite=None)
    request to the backend, so client code never needs to read the token out of
    JavaScript-accessible storage.
    """
    secure = _cookie_secure()
    samesite = _cookie_samesite()
    response.set_cookie(
        key=ACCESS_TOKEN_COOKIE,
        value=access_token,
        httponly=True,
        secure=secure,
        samesite=samesite,
        max_age=int(handler.ACCESS_TOKEN_EXPIRE_MINUTES.total_seconds()),
        path="/",
    )


def clear_access_cookie(response: Response) -> None:
    secure = _cookie_secure()
    samesite = _cookie_samesite()
    response.delete_cookie(
        ACCESS_TOKEN_COOKIE,
        path="/",
        secure=secure,
        samesite=samesite,
    )


def clear_auth_cookies(response: Response) -> None:
    secure = _cookie_secure()
    samesite = _cookie_samesite()
    response.delete_cookie(
        REFRESH_TOKEN_COOKIE,
        path=REFRESH_COOKIE_PATH,
        secure=secure,
        samesite=samesite,
    )
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=secure,
        samesite=samesite,
    )
