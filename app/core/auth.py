import hmac
import hashlib
import time
import secrets
from typing import Optional
from fastapi import Header, HTTPException, status, Depends
from app.core.config import settings

TOKEN_TTL_SECONDS = 7 * 86400  # 7 ngày

def verify_admin_password(password: str) -> bool:
    """So khớp mật khẩu quản trị sử dụng compare_digest chống timing attacks."""
    if not password or not settings.ADMIN_PASSWORD:
        return False
    return secrets.compare_digest(password.strip(), settings.ADMIN_PASSWORD.strip())


def generate_admin_token() -> str:
    """Tạo session token bảo mật được ký bằng HMAC-SHA256."""
    timestamp = int(time.time())
    secret = (settings.ADMIN_SESSION_SECRET or "rentzy_secret_key").encode("utf-8")
    payload = f"rentzy_admin:{timestamp}".encode("utf-8")
    signature = hmac.new(secret, payload, hashlib.sha256).hexdigest()[:32]
    return f"{timestamp}.{signature}"


def validate_admin_token(token: Optional[str]) -> bool:
    """Xác minh tính hợp lệ và thời hạn của session token."""
    if not token or "." not in token:
        return False
    
    parts = token.split(".", 1)
    if len(parts) != 2:
        return False
        
    ts_str, signature = parts
    try:
        ts = int(ts_str)
    except ValueError:
        return False
        
    now = int(time.time())
    # Kiểm tra thời hạn (không quá 7 ngày và không ở tương lai quá 60s)
    if now - ts > TOKEN_TTL_SECONDS or ts > now + 60:
        return False
        
    secret = (settings.ADMIN_SESSION_SECRET or "rentzy_secret_key").encode("utf-8")
    payload = f"rentzy_admin:{ts}".encode("utf-8")
    expected_sig = hmac.new(secret, payload, hashlib.sha256).hexdigest()[:32]
    
    return secrets.compare_digest(signature, expected_sig)


def verify_admin_access(authorization: Optional[str] = Header(default=None)) -> bool:
    """FastAPI Dependency để bảo vệ các endpoints nhạy cảm của Admin."""
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập quản trị viên (Thiếu Authorization Header)",
            headers={"WWW-Authenticate": "Bearer"},
        )
        
    token = authorization
    if token.startswith("Bearer "):
        token = token[7:].strip()
        
    if not validate_admin_token(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên làm việc quản trị viên không hợp lệ hoặc đã hết hạn",
            headers={"WWW-Authenticate": "Bearer"},
        )
        
    return True
