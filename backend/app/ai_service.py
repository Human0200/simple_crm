"""OpenAI-compatible AI provider configuration and chat completion helper."""
from __future__ import annotations

import json
import os
from typing import Any

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from . import models

AI_SETTINGS_ID = 2
DEFAULT_AI_BASE_URL = "https://routerai.ru/api/v1"
DEFAULT_AI_MODEL = "deepseek/deepseek-v4-pro"
AI_MODEL_PRESETS = [
    "deepseek/deepseek-v4-pro",
    "deepseek/deepseek-v4-flash",
    "deepseek/deepseek-chat",
    "openai/gpt-4o-mini",
    "openai/gpt-4.1",
    "anthropic/claude-sonnet-4.5",
    "google/gemini-2.5-flash",
    "qwen/qwen3-32b",
]


class AISettingsIn(BaseModel):
    base_url: str = Field(default=DEFAULT_AI_BASE_URL, max_length=500)
    api_key: str = Field(default="", max_length=500)
    model: str = Field(default=DEFAULT_AI_MODEL, max_length=200)
    enabled: bool = True

    @field_validator("base_url", "model")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("api_key")
    @classmethod
    def _strip_key(cls, value: str) -> str:
        return (value or "").strip()


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def load_ai_config(db: Session) -> dict[str, Any]:
    """Load AI config from IntegrationSettings(id=2) with fallback to AI_* env vars."""
    env_base_url = (os.getenv("AI_BASE_URL", "") or "").strip().rstrip("/")
    env_api_key = (os.getenv("AI_API_KEY", "") or "").strip()
    env_model = (os.getenv("AI_MODEL", "") or "").strip()

    data: dict[str, Any] = {
        "base_url": env_base_url,
        "api_key": env_api_key,
        "model": env_model,
        "enabled": True,
        "source": "env" if (env_base_url or env_api_key or env_model) else "default",
    }

    row = db.get(models.IntegrationSettings, AI_SETTINGS_ID)
    stored = _parse_json_dict(row.data_json if row else None)
    if stored:
        if stored.get("base_url"):
            data["base_url"] = str(stored["base_url"]).strip().rstrip("/")
        if stored.get("api_key"):
            data["api_key"] = str(stored["api_key"]).strip()
        if stored.get("model"):
            data["model"] = str(stored["model"]).strip()
        if "enabled" in stored:
            data["enabled"] = bool(stored["enabled"])
        data["source"] = "database"

    data["configured"] = bool(
        data.get("enabled", True)
        and data["base_url"]
        and data["model"]
        and data["api_key"]
    )
    return data


def public_ai_settings(db: Session) -> dict[str, Any]:
    """Return safe public AI settings (never exposes api_key)."""
    cfg = load_ai_config(db)
    api_key_set = bool(cfg.get("api_key"))
    return {
        "base_url": cfg["base_url"] or DEFAULT_AI_BASE_URL,
        "model": cfg["model"] or DEFAULT_AI_MODEL,
        "enabled": bool(cfg.get("enabled", True)),
        "api_key_set": api_key_set,
        "api_key_configured": api_key_set,
        "configured": bool(cfg.get("configured")),
        "source": cfg.get("source") or "default",
        "presets": list(AI_MODEL_PRESETS),
        "default_base_url": DEFAULT_AI_BASE_URL,
    }


def save_ai_config(db: Session, payload: AISettingsIn | dict[str, Any]) -> dict[str, Any]:
    """Persist AI config in IntegrationSettings(id=2); empty api_key keeps previous key."""
    if isinstance(payload, AISettingsIn):
        values = payload.model_dump()
    else:
        values = AISettingsIn(**payload).model_dump()

    old = load_ai_config(db)
    if not values["api_key"]:
        values["api_key"] = old.get("api_key") or ""
    if not values["base_url"]:
        values["base_url"] = DEFAULT_AI_BASE_URL
    if not values["model"]:
        values["model"] = DEFAULT_AI_MODEL
    values["base_url"] = values["base_url"].rstrip("/")

    row = db.get(models.IntegrationSettings, AI_SETTINGS_ID)
    if row is None:
        row = models.IntegrationSettings(id=AI_SETTINGS_ID, data_json="{}")
        db.add(row)
    row.data_json = json.dumps(values, ensure_ascii=False)
    db.commit()
    return public_ai_settings(db)


def require_ai(db: Session) -> dict[str, Any]:
    cfg = load_ai_config(db)
    if not cfg.get("configured"):
        raise HTTPException(
            503,
            "ИИ не подключён: укажите URL, модель и API-ключ в Интеграциях → ИИ",
        )
    return cfg


def chat_completion(
    db: Session,
    *,
    system: str,
    user: str,
    temperature: float = 0.2,
    json_object: bool = False,
    timeout: float = 90,
) -> str:
    """OpenAI-compatible /chat/completions call against configured AI provider."""
    cfg = require_ai(db)
    body: dict[str, Any] = {
        "model": cfg["model"],
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if json_object:
        body["response_format"] = {"type": "json_object"}
    try:
        response = httpx.post(
            cfg["base_url"].rstrip("/") + "/chat/completions",
            headers={
                "Authorization": f'Bearer {cfg["api_key"]}',
                "Content-Type": "application/json",
            },
            json=body,
            timeout=timeout,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(
            502,
            "ИИ-провайдер недоступен или вернул ответ неверного формата",
        ) from exc
    if not isinstance(content, str) or not content.strip():
        raise HTTPException(502, "ИИ вернул пустой ответ")
    return content.strip()


def test_ai_provider(db: Session) -> dict[str, Any]:
    """Run a lightweight test completion against the configured AI provider."""
    cfg = load_ai_config(db)
    if not cfg.get("enabled", True):
        raise HTTPException(409, "Интеграция ИИ отключена")
    if not cfg.get("base_url") or not cfg.get("model"):
        raise HTTPException(409, "Укажите base URL и модель ИИ")
    if not cfg.get("api_key"):
        raise HTTPException(409, "Укажите API-ключ провайдера")

    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    try:
        response = httpx.post(
            url,
            headers={
                "Authorization": f'Bearer {cfg["api_key"]}',
                "Content-Type": "application/json",
            },
            json={
                "model": cfg["model"],
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": "Reply with exactly: ok"},
                    {"role": "user", "content": "ping"},
                ],
            },
            timeout=45,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            502, f"Провайдер недоступен: {exc.__class__.__name__}"
        ) from exc

    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(
            502, f"Провайдер вернул не JSON (HTTP {response.status_code})"
        ) from None

    if isinstance(payload, dict) and payload.get("error"):
        err = payload["error"]
        message = err.get("message") if isinstance(err, dict) else str(err)
        raise HTTPException(502, f"Ошибка провайдера: {message}")

    if response.status_code >= 400:
        raise HTTPException(502, f"HTTP {response.status_code} от провайдера")

    return {"ok": True, "model": cfg["model"], "base_url": cfg["base_url"]}
