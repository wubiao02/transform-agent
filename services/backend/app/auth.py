import hashlib
import hmac
import secrets
import time
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from .config import settings
from .db import get_db
from .models import LoginSession, User


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310_000).hex()
    return f"{salt}:{digest}"


def verify_password(password: str, stored: str) -> bool:
    if ":" not in stored:
        return False
    salt, expected = stored.split(":", 1)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310_000).hex()
    return hmac.compare_digest(digest, expected)


def sign_in(db: Session, user: User, response: Response):
    token = secrets.token_urlsafe(32)
    db.add(LoginSession(user_id=user.id, token_hash=hashlib.sha256(token.encode()).hexdigest(), expires_at=time.time() + 86400))
    db.commit()
    response.set_cookie("lingua_session", token, httponly=True, secure=settings.cookie_secure, samesite="lax", max_age=86400, path="/")


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get("lingua_session", "")
    session = db.scalar(select(LoginSession).where(LoginSession.token_hash == hashlib.sha256(token.encode()).hexdigest(), LoginSession.expires_at > time.time()))
    user = db.get(User, session.user_id) if session else None
    if not user or not user.active:
        raise HTTPException(401, "请先登录工作台")
    return user


def editor(user: User = Depends(current_user)) -> User:
    if user.role not in ("admin", "editor", "reviewer"):
        raise HTTPException(403, "当前账号没有编辑权限")
    return user


def reviewer(user: User = Depends(current_user)) -> User:
    if user.role not in ("admin", "reviewer"):
        raise HTTPException(403, "当前账号没有批准权限")
    return user
