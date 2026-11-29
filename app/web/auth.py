"""Office app login: users table (owner | builder), Argon2 password hashes (doc 09 A2), expiring
session cookie, rate-limited login."""
from __future__ import annotations

import time
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.db.models import User

_failures: dict[str, list[float]] = {}
MAX_FAILURES = 10
WINDOW_S = 15 * 60
_hasher = PasswordHasher()


@dataclass
class CurrentUser:
    id: int
    name: str
    role: str  # owner | builder

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def create_user(db: Session, *, name: str, email: str, password: str, role: str) -> User:
    if role not in ("owner", "builder"):
        raise ValueError("role must be owner or builder")
    u = User(name=name, email=email.strip().lower(), password_hash=hash_password(password), role=role)
    db.add(u)
    db.commit()
    return u


def too_many_failures(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _failures.get(ip, []) if now - t < WINDOW_S]
    _failures[ip] = recent
    return len(recent) >= MAX_FAILURES


def verify_login(db: Session, email: str, password: str, ip: str) -> User | None:
    u = db.query(User).filter_by(email=email.strip().lower()).one_or_none()
    ok = False
    if u:
        try:
            ok = _hasher.verify(u.password_hash, password)
        except (VerificationError, InvalidHashError):
            ok = False
    if not ok:
        _failures.setdefault(ip, []).append(time.time())
        return None
    if _hasher.check_needs_rehash(u.password_hash):
        u.password_hash = _hasher.hash(password)
        db.commit()
    return u


def require_login(request: Request, db: Session = Depends(get_db)) -> CurrentUser:
    uid = request.session.get("uid")
    u = db.get(User, uid) if uid else None
    if u is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return CurrentUser(id=u.id, name=u.name, role=u.role)
