"""Shared Fernet encryption helpers for channel/exchange session credentials."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

DEFAULT_INSECURE_SECRET = "dev-secret-key-change-me"
MIN_SECRET_KEY_LEN = 32

_CONFIG_ERROR_MSG = (
    "Настройте SECRET_KEY (минимум 32 символа, отличный от значения по умолчанию): "
    "он защищает сессии аккаунтов."
)
_DECRYPT_ERROR_MSG = (
    "Не удалось открыть сессию. Проверьте SECRET_KEY или подключите аккаунт повторно."
)


class CryptoConfigError(RuntimeError):
    """Raised when SECRET_KEY is unset, default, or shorter than 32 characters."""


class CryptoDecryptError(RuntimeError):
    """Raised when encrypted session credentials cannot be decrypted or parsed."""


def get_secret_key() -> str:
    """Read SECRET_KEY dynamically from environment so tests and deployments can override it."""
    return (os.getenv("SECRET_KEY", DEFAULT_INSECURE_SECRET) or "").strip()


def get_fernet(*, as_http: bool = True) -> Fernet:
    """Derive a Fernet cipher from SHA-256(SECRET_KEY), rejecting weak/default keys."""
    secret = get_secret_key()
    if (
        not secret
        or secret == DEFAULT_INSECURE_SECRET
        or len(secret) < MIN_SECRET_KEY_LEN
    ):
        if as_http:
            raise HTTPException(status_code=503, detail=_CONFIG_ERROR_MSG)
        raise CryptoConfigError(_CONFIG_ERROR_MSG)
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


def encrypt_secret(data: dict[str, Any], *, as_http: bool = True) -> str:
    """Encrypt a JSON-serializable credential dict into a Fernet token string."""
    if not isinstance(data, dict):
        raise ValueError("Секрет должен быть словарём")
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return get_fernet(as_http=as_http).encrypt(raw).decode("utf-8")


def decrypt_secret(token: str, *, as_http: bool = True) -> dict[str, Any]:
    """Decrypt a Fernet token string back into a dict. Never logs secret contents."""
    if not token or not isinstance(token, str):
        raise CryptoDecryptError(_DECRYPT_ERROR_MSG)
    fernet = get_fernet(as_http=as_http)
    try:
        decoded = fernet.decrypt(token.encode("utf-8"))
        parsed = json.loads(decoded.decode("utf-8"))
    except (InvalidToken, ValueError, TypeError, UnicodeDecodeError):
        raise CryptoDecryptError(_DECRYPT_ERROR_MSG) from None
    if not isinstance(parsed, dict):
        raise CryptoDecryptError(_DECRYPT_ERROR_MSG)
    return parsed
