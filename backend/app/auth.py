import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer, OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session, joinedload

from . import models
from .database import get_db, utc_now

SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key-change-me")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")
api_bearer = HTTPBearer(auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def normalize_utc_naive(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user(
    token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)
) -> models.User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Не удалось подтвердить учётные данные",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    user = db.query(models.User).filter(models.User.id == int(user_id)).first()
    if user is None or not user.active:
        raise credentials_exception
    return user


def get_current_admin(
    current_user: models.User = Depends(get_current_user),
) -> models.User:
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступно только администратору",
        )
    return current_user


def hash_api_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_api_token() -> str:
    return "scrm_" + secrets.token_urlsafe(32)


def generate_agent_token() -> str:
    return "crm_" + secrets.token_urlsafe(32)


def extract_api_token(raw_value: Optional[str]) -> str:
    """Extract scrm_... or crm_... token, stripping accidental Bearer/quotes/extra text."""
    value = (raw_value or "").strip().strip('"').strip("'").strip()
    if not value:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Укажите API-токен (Authorization: Bearer … или X-API-Key)",
            headers={"WWW-Authenticate": "Bearer"},
        )
    scheme, _, rest = value.partition(" ")
    if scheme.lower() == "bearer":
        value = rest.strip().strip('"').strip("'").strip()
    match = re.search(r"(?:scrm|crm)_[A-Za-z0-9_-]+", value)
    token = match.group(0) if match else value
    if not token or len(token) > 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный API-токен",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token


def parse_api_token_scopes(token: models.ApiToken) -> list[str]:
    try:
        parsed = json.loads(token.scopes_json or '["read", "write"]')
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return ["read", "write"]


def get_api_token_and_actor(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(api_bearer),
    api_key: Optional[str] = Security(api_key_header),
    db: Session = Depends(get_db),
) -> tuple[models.ApiToken, models.User]:
    """Аутентификация внешнего API по Bearer или X-API-Key, возвращая (token, actor)."""
    raw_header = None
    if credentials and credentials.credentials:
        raw_header = credentials.credentials
    elif api_key:
        raw_header = api_key

    raw = extract_api_token(raw_header)

    token = (
        db.query(models.ApiToken)
        .options(joinedload(models.ApiToken.actor_user))
        .filter(
            models.ApiToken.token_hash == hash_api_token(raw),
            models.ApiToken.enabled.is_(True),
            models.ApiToken.revoked_at.is_(None),
        )
        .first()
    )
    if token is None or token.actor_user is None or not token.actor_user.active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный API-токен",
            headers={"WWW-Authenticate": "Bearer"},
        )
    expires_at = normalize_utc_naive(token.expires_at)
    if expires_at is not None and expires_at <= utc_now():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Срок действия API-токена истёк",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token.last_used_at = utc_now()
    db.add(token)
    db.commit()
    return token, token.actor_user


def get_api_actor(
    token_and_actor: tuple[models.ApiToken, models.User] = Depends(get_api_token_and_actor),
) -> models.User:
    """Аутентификация внешнего API по Bearer или X-API-Key."""
    return token_and_actor[1]


def require_api_scope(scope_name: str):
    """Dependency enforcing that the API token grants `scope_name` ('read' or 'write')."""

    def _checker(
        token_and_actor: tuple[models.ApiToken, models.User] = Depends(get_api_token_and_actor),
    ) -> models.User:
        token, actor = token_and_actor
        if scope_name not in parse_api_token_scopes(token):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Недостаточно прав API-токена",
            )
        return actor

    return _checker


def require_api_admin_write(
    token_and_actor: tuple[models.ApiToken, models.User] = Depends(get_api_token_and_actor),
) -> tuple[models.ApiToken, models.User]:
    """Dependency enforcing 'write' scope and active admin actor_user."""
    token, actor = token_and_actor
    if "write" not in parse_api_token_scopes(token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Недостаточно прав API-токена",
        )
    if not actor.active or not actor.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступно только администратору",
        )
    return token, actor
