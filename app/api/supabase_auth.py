import re
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException, Request, Response
from httpx import InvalidURL, RequestError
from starlette.requests import HTTPConnection

from ..config import get_settings

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def can_send_credentials(connection: HTTPConnection) -> bool:
    return connection.url.scheme in {"https", "wss"} or connection.url.hostname in LOOPBACK_HOSTS


def public_auth_config() -> dict[str, str]:
    settings = get_settings()
    url = settings.supabase_url.strip().rstrip("/")
    key = settings.supabase_publishable_key.strip()
    try:
        parts = urlsplit(url)
        parts.port  # Validate an explicitly configured port.
        secure = parts.scheme == "https" or (
            parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS
        )
        if (
            secure and parts.hostname and parts.username is None and parts.password is None
            and not parts.path and not parts.query and not parts.fragment
            and re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", key)
        ):
            return {"url": url, "publishable_key": key}
    except ValueError:
        pass
    raise HTTPException(503, "Rehearse needs a Supabase project URL and publishable key.")


def sign_in_required() -> HTTPException:
    return HTTPException(
        401,
        "Sign in to Rehearse.",
        headers={"X-Rehearse-Login-Required": "1", "Cache-Control": "no-store"},
    )


async def verify_account(connection: HTTPConnection, token: object) -> str:
    if not can_send_credentials(connection):
        raise HTTPException(403, "Open Rehearse over HTTPS to sign in.")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,8192}", token):
        raise sign_in_required()
    config = public_auth_config()
    try:
        response = await connection.app.state.auth_http.get(
            f"{config['url']}/auth/v1/user",
            headers={
                "apikey": config["publishable_key"],
                "Authorization": f"Bearer {token}",
            },
        )
    except (InvalidURL, RequestError):
        raise HTTPException(503, "Supabase sign-in is temporarily unavailable.") from None
    if response.status_code in {401, 403}:
        raise sign_in_required()
    if not response.is_success:
        raise HTTPException(503, "Supabase sign-in is temporarily unavailable.")
    try:
        user = response.json()
        if user.get("is_anonymous"):
            raise sign_in_required()
        return str(UUID(user["id"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        raise HTTPException(503, "Supabase returned an invalid account response.") from None


async def verify_http_account(connection: HTTPConnection) -> str:
    scheme, _, token = connection.headers.get("authorization", "").partition(" ")
    return await verify_account(connection, token if scheme.lower() == "bearer" else None)


def account_owner(account_id: str) -> str:
    return f"supabase:{account_id}"


async def require_account_owner(request: Request, response: Response) -> str:
    response.headers["Cache-Control"] = "no-store"
    return account_owner(await verify_http_account(request))
