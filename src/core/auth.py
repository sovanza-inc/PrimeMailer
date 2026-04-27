"""
Authentication: bcrypt password hashing, signed session cookies, FastAPI dependencies.
"""
import logging
import os
import secrets
from typing import Optional

import bcrypt
from fastapi import HTTPException, Depends, Request, Cookie, Header
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from sqlalchemy.orm import Session

from src.core.database import get_db
from src.core.models import User, APIKey, utcnow

logger = logging.getLogger("prime_emails.auth")

# Use API_SECRET_KEY from .env to sign session cookies
SECRET_KEY = os.getenv("API_SECRET_KEY", "")
if not SECRET_KEY or SECRET_KEY == "change-me-to-a-random-secret":
    SECRET_KEY = secrets.token_hex(32)
    logger.warning("API_SECRET_KEY not set — generated ephemeral key (sessions reset on restart)")

SESSION_COOKIE_NAME = "primemailer_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30  # 30 days
serializer = URLSafeTimedSerializer(SECRET_KEY, salt="primemailer-session-v1")


# ── Password hashing ──

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    if not password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


# ── Session tokens ──

def create_session_token(user_id: str) -> str:
    return serializer.dumps({"uid": user_id})


def verify_session_token(token: str) -> Optional[str]:
    if not token:
        return None
    try:
        data = serializer.loads(token, max_age=SESSION_MAX_AGE)
        return data.get("uid")
    except (BadSignature, SignatureExpired):
        return None


# ── User helpers ──

def get_user_by_username(db: Session, username: str) -> Optional[User]:
    return db.query(User).filter(User.username == username, User.is_active == True).first()


def authenticate(db: Session, username: str, password: str) -> Optional[User]:
    """Return user if username + password match (and is_active), else None."""
    user = get_user_by_username(db, username)
    if not user or not verify_password(password, user.password_hash):
        return None
    user.last_login_at = utcnow()
    db.commit()
    return user


def ensure_admin_user(db: Session, username: str = "admin", default_password: str = None) -> User:
    """Create the default admin user if none exists. Returns the user."""
    existing = db.query(User).filter(User.username == username).first()
    if existing:
        return existing
    pw = default_password or secrets.token_urlsafe(12)
    user = User(
        username=username, email=f"{username}@primemailer.local", name="Administrator",
        password_hash=hash_password(pw), role="admin", is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    logger.info(f"Created default admin user '{username}' with password: {pw}")
    return user


# ── FastAPI dependencies ──

async def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """
    Resolve the current user from either:
      • session cookie (set after login)
      • API key in Authorization header (for external integrations)
    """
    # 1. Try session cookie
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    user_id = verify_session_token(cookie)
    if user_id:
        user = db.query(User).filter(User.id == user_id, User.is_active == True).first()
        if user:
            return user

    # 2. Try API key (Bearer or X-API-Key header)
    api_key_raw = (
        request.headers.get("x-api-key")
        or request.headers.get("authorization", "").replace("Bearer ", "")
    )
    if api_key_raw and api_key_raw.startswith("pmk_"):
        from src.core.integrations import verify_api_key
        key_row = verify_api_key(db, api_key_raw)
        if key_row:
            # Use a synthetic "user" for API key callers
            user = (
                db.query(User)
                .filter(User.role == "admin", User.is_active == True)
                .first()
            )
            if user:
                # Note: the request is scoped to the key's workspace
                request.state.api_key_workspace_id = key_row.workspace_id
                return user

    raise HTTPException(status_code=401, detail="Not authenticated")


async def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> Optional[User]:
    """Like get_current_user but returns None instead of 401."""
    try:
        return await get_current_user(request, db)
    except HTTPException:
        return None
