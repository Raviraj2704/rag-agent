"""Day 4 - users, Argon2 password hashing, JWT access/refresh tokens, and auth endpoints."""
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException  
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Boolean, DateTime, Integer, String, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column
from app.db import Base, Document, SessionLocal, Workspace, ensure_user_default_workspace

from app.db import Base, Document, SessionLocal
from app.limits import limiter

log = logging.getLogger("auth")

ALGORITHM = "HS256"
MAX_FAILED_LOGINS = 8
FAILED_LOGIN_WINDOW = 900  # 15 minutes


class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    jwt_secret: str = ""
    jwt_access_minutes: int = 30
    jwt_refresh_days: int = 14
    registration_open: bool = True


auth_settings = AuthSettings()

if len(auth_settings.jwt_secret) < 32:
    raise RuntimeError(
        "JWT_SECRET is missing or too short. Add a random value of at least 32 characters to .env. "
        'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
    )


# ---------- model ----------
class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)  # bump to revoke all tokens
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


# ---------- passwords ----------
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)  # OWASP-recommended minimum
_DUMMY_HASH = _hasher.hash("dummy-password-used-for-timing")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# ---------- tokens ----------
def _unauthorized(detail: str = "Invalid or expired token") -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def _make_token(user: User, kind: str, lifetime: timedelta) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id,
        "type": kind,
        "tv": user.token_version,
        "iat": now,
        "exp": now + lifetime,
    }
    return jwt.encode(payload, auth_settings.jwt_secret, algorithm=ALGORITHM)


def issue_tokens(user: User, db: Optional[Session] = None) -> dict:
    access_lifetime = timedelta(minutes=auth_settings.jwt_access_minutes)
    return {
        "access_token": _make_token(user, "access", access_lifetime),
        "refresh_token": _make_token(user, "refresh", timedelta(days=auth_settings.jwt_refresh_days)),
        "token_type": "bearer",
        "expires_in": int(access_lifetime.total_seconds()),
        "user": user_out(user, db=db),
    }


def decode_token(token: str, kind: str) -> dict:
    try:
        claims = jwt.decode(
            token,
            auth_settings.jwt_secret,
            algorithms=[ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.PyJWTError:
        raise _unauthorized()
    if claims.get("type") != kind:
        raise _unauthorized()
    return claims


def peek_user_id(authorization: Optional[str]) -> Optional[str]:
    """Signature-checked user id from an Authorization header, without a DB call (rate limiter)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        return decode_token(authorization[7:].strip(), "access")["sub"]
    except HTTPException:
        return None


bearer_scheme = HTTPBearer(auto_error=False)


def current_user_id(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> str:
    """Dependency for every protected route. Uses a short-lived session so streaming
    responses never hold a database connection."""
    if credentials is None:
        raise _unauthorized("Not authenticated")
    claims = decode_token(credentials.credentials, "access")
    with SessionLocal() as db:
        row = db.execute(
            select(User.is_active, User.token_version).where(User.id == claims["sub"])
        ).first()
    if row is None or not row.is_active or row.token_version != claims.get("tv"):
        raise _unauthorized()
    return claims["sub"]


def get_session():
    with SessionLocal() as db:
        yield db


# ---------- schemas ----------
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field("", max_length=100)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=10, max_length=2000)


class DeleteAccountRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=128)

def user_out(user: User, db: Optional[Session] = None) -> dict:
    workspaces: list[dict] = []
    if db is not None:
        from app.workspaces import list_user_workspaces

        workspaces = list_user_workspaces(db, user.id)
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "workspaces": workspaces,
    }


# ---------- routes ----------
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/register", status_code=201)
def register(body: RegisterRequest, db: Session = Depends(get_session)):
    if not auth_settings.registration_open:
        raise HTTPException(403, "Registration is currently closed")
    email = body.email.lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "An account with this email already exists")
    clean_name = body.name.strip()
    user = User(email=email, name=clean_name, password_hash=hash_password(body.password))
    db.add(user)
    db.flush()
    ensure_user_default_workspace(db, user.id, label=clean_name or email.split("@")[0])
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "An account with this email already exists")
    return issue_tokens(user, db=db)


@router.post("/login")
def login(body: LoginRequest, db: Session = Depends(get_session)):
    email = body.email.lower()
    fail_key = f"login-fail:{email}"
    wait = limiter.blocked(fail_key, MAX_FAILED_LOGINS, FAILED_LOGIN_WINDOW)
    if wait:
        raise HTTPException(
            429,
            f"Too many failed attempts. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
    user = db.scalar(select(User).where(User.email == email))
    # Always run one hash check so response time doesn't reveal whether the email exists.
    valid = verify_password(user.password_hash if user else _DUMMY_HASH, body.password)
    if user is None or not valid or not user.is_active:
        limiter.record(fail_key)
        raise HTTPException(401, "Invalid email or password")
    limiter.reset(fail_key)
    return issue_tokens(user, db=db)


@router.post("/refresh")
def refresh(body: RefreshRequest, db: Session = Depends(get_session)):
    claims = decode_token(body.refresh_token, "refresh")
    user = db.get(User, claims["sub"])
    if user is None or not user.is_active or user.token_version != claims.get("tv"):
        raise _unauthorized()
    return issue_tokens(user, db=db)


@router.get("/me")
def me(user_id: str = Depends(current_user_id), db: Session = Depends(get_session)):
    user = db.get(User, user_id)
    if user is None:
        raise _unauthorized()
    return user_out(user, db=db)


@router.post("/logout-all", status_code=204)   
def logout_all(user_id: str = Depends(current_user_id), db: Session = Depends(get_session)):
    """Signs the user out everywhere by invalidating every access and refresh token."""
    user = db.get(User, user_id)
    if user is None:
        raise _unauthorized()
    user.token_version += 1
    db.commit()


@router.post("/delete-account", status_code=204)
def delete_account(
    body: DeleteAccountRequest,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_session),
):
    """Permanently deletes the account and ALL of the user's documents, chunks and chats."""
    from app.chat_store import Conversation  # local import avoids a circular import

    user = db.get(User, user_id)
    if user is None or not verify_password(user.password_hash, body.password):
        raise HTTPException(403, "Incorrect password")
    db.execute(delete(Document).where(Document.owner_id == user_id))  # chunks cascade in the DB
    db.execute(delete(Conversation).where(Conversation.user_id == user_id))  # messages cascade
    db.delete(user)
    db.commit()
    log.info("Account deleted: %s", user_id)