from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from httpx import URL, InvalidURL

from .. import db
from ..config import get_settings
from ..model_keys import decrypt_model_key, encrypt_model_key
from .supabase_auth import can_send_credentials, public_auth_config, require_account_owner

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


async def resolve_model_credentials(
    owner: str, credential_id: object, supplied_key: object, base_url: object,
) -> tuple[str, str, str]:
    """Resolve the verified owner's saved key or a legacy one-request credential."""
    if credential_id is None:
        key = parse_model_key(supplied_key)
        if key is None:
            raise HTTPException(401, "Enter your model API key to start chatting.")
        endpoint, model = resolve_model_endpoint(base_url)
        return key, endpoint, model

    saved = await db.get_model_credential(owner)
    if not saved or saved["credential_id"] != credential_id:
        raise HTTPException(409, "Model settings changed. Reload Rehearse to refresh them.")
    endpoint, model = resolve_model_endpoint(saved["base_url"])
    if base_url is not None and normalize_model_url(base_url) != endpoint:
        raise HTTPException(400, "The saved API key belongs to another endpoint.")
    key = decrypt_model_key(owner, endpoint, saved["encrypted_key"])
    return key, endpoint, model


@router.put("/api/model-settings")
async def save_model_settings(
    payload: dict, owner: str = Depends(require_account_owner),
) -> dict[str, str]:
    if not isinstance(payload.get("base_url"), str):
        raise HTTPException(400, "Choose a supported model endpoint.")
    endpoint, _ = resolve_model_endpoint(payload["base_url"])
    key = parse_model_key(payload.get("key"))
    if not key:
        raise HTTPException(400, "Enter an API key for this endpoint.")
    encrypted = encrypt_model_key(owner, endpoint, key)
    credential_id = await db.save_model_credential(owner, endpoint, encrypted)
    return {"base_url": endpoint, "credential_id": credential_id}


@router.delete("/api/model-settings")
async def clear_model_settings(owner: str = Depends(require_account_owner)) -> dict[str, bool]:
    await db.delete_model_credential(owner)
    return {"cleared": True}


@router.get("/api/auth-config")
async def auth_config(request: Request, response: Response) -> dict[str, str]:
    if not can_send_credentials(request):
        raise HTTPException(403, "Open Rehearse over HTTPS to sign in.")
    response.headers["Cache-Control"] = "no-store"
    return public_auth_config()


@router.get("/api/session")
async def get_session(
    owner: str = Depends(require_account_owner),
) -> dict[str, str | dict[str, str]]:
    base_url, endpoints = model_endpoints()
    saved = await db.get_model_credential(owner)
    credential_id = ""
    if saved and saved["base_url"] in endpoints:
        base_url = saved["base_url"]
        credential_id = saved["credential_id"]
    return {
        "credential_id": credential_id,
        "model_host": urlsplit(base_url).hostname or "the model provider",
        "model": endpoints[base_url],
        "base_url": base_url,
        "endpoints": endpoints,
    }
