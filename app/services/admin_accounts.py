"""Named admin identities; no shared-password or self-registration fallback."""

import hashlib
import hmac
import re
import secrets

from sqlalchemy import select, text

from app.db.postgres import SessionLocal, engine
from app.models.admin_account import AdminAccount


def normalize_email(value: str) -> str:
    email = (value or "").strip().lower()
    if len(email) > 255 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError("Invalid email")
    return email


def hash_password(password: str) -> str:
    if len(password) < 16:
        raise ValueError("Password must contain at least 16 characters")
    salt = secrets.token_bytes(32)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)
    return f"pbkdf2_sha256$600000${salt.hex()}${digest.hex()}"


def check_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, digest = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(actual, bytes.fromhex(digest))
    except (ValueError, TypeError):
        return False


def create_first_owner(email: str, password: str) -> AdminAccount | None:
    """Claim the first account exactly once; PostgreSQL serializes competing claims."""
    with SessionLocal() as db:
        if engine.dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(721156309)"))
        if db.execute(select(AdminAccount.id).limit(1)).first():
            return None
        account = AdminAccount(email=normalize_email(email), password_hash=hash_password(password), role="owner")
        db.add(account)
        db.commit()
        db.refresh(account)
        db.expunge(account)
        return account
