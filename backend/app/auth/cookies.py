from typing import Literal
from fastapi import Response

from auth import handler
from core.config import getSettings

REFRESH_TOKEN_COOKIE = "refresh_token"
SESSION_COOKIE = "has_session"
REFRESH_COOKIE_PATH = "/auth"


def _cookie_samesite() -> Literal["lax", "strict", "none"]:
    settings = getSettings()
    if settings.COOKIE_SAMESITE is not None:
        return settings.COOKIE_SAMESITE
    return "lax" if settings.ENVIRONMENT == "local" else "none"


def _cookie_secure(samesite: Literal["lax", "strict", "none"]) -> bool:
    if samesite == "none":
        return True
    return getSettings().ENVIRONMENT != "local"


def _refresh_max_age() -> int:
    return int(handler.REFRESH_TOKEN_EXPIRE_DAYS.total_seconds())


def set_auth_cookies(response: Response, refresh_token: str) -> None:
    samesite = _cookie_samesite()
    secure = _cookie_secure(samesite)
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


def clear_auth_cookies(response: Response) -> None:
    samesite = _cookie_samesite()
    secure = _cookie_secure(samesite)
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
