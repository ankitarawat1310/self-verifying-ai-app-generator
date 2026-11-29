"""Sign-up, login, sessions and roles.

Passwords are hashed with scrypt (Python standard library, no native extension to install). Sessions are
HS256 JWTs signed with SVAGA_JWT_SECRET, sent as an HttpOnly cookie (so the browser's EventSource and
download links carry them) or as a Bearer header (scripts, tests).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from . import ratelimit

COOKIE = "svaga_session"
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}

router = APIRouter(prefix="/auth", tags=["auth"])


# ---- passwords ------------------------------------------------------------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, salt_b64, digest_b64 = stored.split("$")
    digest = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), dklen=32, **_SCRYPT)
    return hmac.compare_digest(digest, base64.b64decode(digest_b64))


# ---- tokens ---------------------------------------------------------------------------------------

def issue_token(settings, user: dict) -> str:
    now = datetime.now(UTC)
    payload = {"sub": str(user["id"]), "role": user["role"], "iat": now,
               "exp": now + timedelta(hours=settings.session_hours)}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def _token_from(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get(COOKIE)


def current_user(request: Request) -> dict:
    token = _token_from(request)
    if not token:
        raise HTTPException(401, "Sign in first")
    settings = request.app.state.settings
    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Session expired or invalid; sign in again") from None
    with request.app.state.db.pool.connection() as conn:
        user = conn.execute("SELECT id, email, role, disabled FROM users WHERE id = %s",
                            (int(claims["sub"]),)).fetchone()
    if not user or user["disabled"]:
        raise HTTPException(401, "Account not found or disabled")
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Admins only")
    return user


# ---- endpoints ------------------------------------------------------------------------------------

class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=10, max_length=200, description="At least 10 characters")

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip().lower()
        if not _EMAIL.match(v):
            raise ValueError("enter a valid email address")
        return v


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=200)


class UserOut(BaseModel):
    id: int
    email: str
    role: str


class SessionOut(BaseModel):
    user: UserOut
    access_token: str
    token_type: str = "bearer"


def _set_cookie(response: Response, request: Request, token: str) -> None:
    s = request.app.state.settings
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=s.cookie_secure,
                        max_age=s.session_hours * 3600, path="/")


@router.post("/signup", response_model=SessionOut, status_code=201)
def signup(body: Credentials, request: Request, response: Response) -> SessionOut:
    if not request.app.state.settings.allow_signup:
        raise HTTPException(403, "Sign-up is closed on this server")
    with request.app.state.db.pool.connection() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE email = %s", (body.email,)).fetchone()
        if exists:
            raise HTTPException(409, "An account with this email already exists")
        user = conn.execute("INSERT INTO users (email, password_hash, role) VALUES (%s, %s, 'user') "
                            "RETURNING id, email, role", (body.email, hash_password(body.password))).fetchone()
    token = issue_token(request.app.state.settings, user)
    _set_cookie(response, request, token)
    return SessionOut(user=UserOut(**user), access_token=token)


@router.post("/login", response_model=SessionOut)
def login(body: LoginIn, request: Request, response: Response) -> SessionOut:
    email = body.email.strip().lower()
    db = request.app.state.db
    ratelimit.check_login(db, email, request.app.state.settings)
    with db.pool.connection() as conn:
        user = conn.execute("SELECT id, email, role, password_hash, disabled FROM users WHERE email = %s",
                            (email,)).fetchone()
    ok = bool(user) and not user["disabled"] and verify_password(body.password, user["password_hash"])
    ratelimit.record_login(db, email, ok)
    if not ok:
        raise HTTPException(401, "Wrong email or password")
    token = issue_token(request.app.state.settings, user)
    _set_cookie(response, request, token)
    return SessionOut(user=UserOut(id=user["id"], email=user["email"], role=user["role"]), access_token=token)


@router.post("/logout", status_code=204)
def logout(response: Response) -> Response:
    response.delete_cookie(COOKIE, path="/")
    response.status_code = 204
    return response


@router.get("/me", response_model=UserOut)
def me(user: dict = Depends(current_user)) -> UserOut:
    return UserOut(id=user["id"], email=user["email"], role=user["role"])


def bootstrap_admin(db, settings) -> None:
    """Create or reset the admin account from SVAGA_ADMIN_EMAIL / SVAGA_ADMIN_PASSWORD, if both are set."""
    if not (settings.admin_email and settings.admin_password):
        return
    with db.pool.connection() as conn:
        conn.execute(
            "INSERT INTO users (email, password_hash, role) VALUES (%s, %s, 'admin') "
            "ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash, role = 'admin'",
            (settings.admin_email.strip().lower(), hash_password(settings.admin_password)),
        )
