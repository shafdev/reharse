from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from httpx import URL, InvalidURL

from ..config import get_settings
from .supabase_auth import can_send_credentials, public_auth_config, verify_http_account

router = APIRouter()
PUBLIC_MODEL_ENDPOINTS = {
    "https://api.openai.com/v1": "gpt-4o",
    "https://api.deepseek.com": "deepseek-flash",
}


def parse_model_key(value: object) -> str | None:
    if isinstance(value, str):
        key = value.strip()
        if 0 < len(key) <= 4096 and all(33 <= ord(character) <= 126 for character in key):
            return key
    return None


async def require_model_key(request: Request) -> str:
    if not can_send_credentials(request):
        raise HTTPException(403, "Use HTTPS to send your model API key.")
    key = parse_model_key(request.headers.get("X-OpenAI-API-Key"))
    if key is None:
        raise HTTPException(401, "Enter your model API key to start chatting.")
    return key


def normalize_model_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        url = URL(value.strip())
    except InvalidURL:
        return None
    if url.scheme not in {"http", "https"} or not url.host:
        return None
    if url.userinfo or url.query or url.fragment:
        return None
    return str(url).rstrip("/")


def model_endpoints() -> tuple[str, dict[str, str]]:
    settings = get_settings()
    default = normalize_model_url(settings.openai_base_url)
    if default is None:
        raise HTTPException(503, "The default OpenAI base URL is misconfigured.")

    endpoints = PUBLIC_MODEL_ENDPOINTS.copy()
    for url, model in settings.openai_endpoint_models.items():
        normalized = normalize_model_url(url)
        if normalized and model.strip():
            endpoints[normalized] = model.strip()
    endpoints[default] = settings.openai_model
    return default, endpoints


def resolve_model_endpoint(value: object) -> tuple[str, str]:
    default, endpoints = model_endpoints()
    url = default if value is None else normalize_model_url(value)
    if url is None or url not in endpoints:
        raise HTTPException(400, "Choose an OpenAI base URL supported by this Rehearse server.")
    return url, endpoints[url]


@router.get("/api/auth-config")
async def auth_config(request: Request, response: Response) -> dict[str, str]:
    if not can_send_credentials(request):
        raise HTTPException(403, "Open Rehearse over HTTPS to sign in.")
    response.headers["Cache-Control"] = "no-store"
    return public_auth_config()


@router.get("/api/session")
async def get_session(
    request: Request, response: Response,
) -> dict[str, str | dict[str, str]]:
    response.headers["Cache-Control"] = "no-store"
    await verify_http_account(request)
    base_url, endpoints = model_endpoints()
    return {
        "model_host": urlsplit(base_url).hostname or "the model provider",
        "model": endpoints[base_url],
        "base_url": base_url,
        "endpoints": endpoints,
    }
