"""Encrypt model keys before writing to PostgreSQL. The wrapping key stays on the server."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from .config import get_settings


def _cipher(*, create: bool = False) -> Fernet:
    configured = get_settings().model_key_encryption_key.get_secret_value().strip()
    if configured:
        return Fernet(configured.encode("ascii"))

    # Single-host default. Publish the complete owner-only file atomically
    # so concurrent workers always read the same key on the first save.
    path = Path.home() / ".local/share/rehearse/model-key.fernet"
    if create and not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent) as temp:
            temp.write(Fernet.generate_key())
            temp.flush()
            os.fsync(temp.fileno())
            try:
                os.link(temp.name, path)
            except FileExistsError:
                pass
    return Fernet(path.read_bytes().strip())


def encrypt_model_key(owner: str, endpoint: str, key: str) -> bytes:
    try:
        data = json.dumps([owner, endpoint, key]).encode()
        return _cipher(create=True).encrypt(data)
    except (ValueError, OSError):
        raise HTTPException(503, "Cannot encrypt the API key. Check server key storage.") from None


def decrypt_model_key(owner: str, endpoint: str, ciphertext: bytes) -> str:
    try:
        # Bind the key to both its owner and the approved destination even
        # if someone edits the database row or moves the encrypted bytes.
        saved_owner, saved_url, key = json.loads(_cipher().decrypt(ciphertext))
        if saved_owner != owner or saved_url != endpoint:
            raise InvalidToken
        return key
    except (InvalidToken, ValueError, OSError, TypeError):
        raise HTTPException(
            503, "Cannot unlock the saved API key. Restore the server key or replace the API key in Settings.",
        ) from None
