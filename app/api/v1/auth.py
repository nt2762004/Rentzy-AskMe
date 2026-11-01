from fastapi import APIRouter, HTTPException, status, Depends, Header
from pydantic import BaseModel, Field
from typing import Optional
from app.core.auth import verify_admin_password, generate_admin_token, validate_admin_token

router = APIRouter(prefix="/auth", tags=["Admin Auth"])

class AdminLoginRequest(BaseModel):
    password: str = Field(..., description="Mật khẩu quản trị viên Rentzy")

class AdminLoginResponse(BaseModel):
    success: bool
    token: str
    message: str

class AdminVerifyResponse(BaseModel):
    valid: bool
    message: str

@router.post("/admin-login", response_model=AdminLoginResponse, summary="Đăng nhập trang quản trị Admin")
def admin_login(req: AdminLoginRequest):
    """
    Xác thực mật khẩu quản trị viên cấu hình trong biến môi trường ADMIN_PASSWORD:
    - Nếu đúng: cấp session token an toàn để truy cập /admin và các API quản trị.
    - Nếu sai: trả về HTTP 401 Unauthorized.
    """
    if not verify_admin_password(req.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Mật khẩu quản trị không chính xác. Vui lòng thử lại!",
            headers={"WWW-Authenticate": "Bearer"},
        )
        
    token = generate_admin_token()
    return AdminLoginResponse(
        success=True,
        token=token,
        message="Đăng nhập quản trị viên thành công!"
    )

@router.get("/admin-verify", response_model=AdminVerifyResponse, summary="Kiểm tra tính hợp lệ của phiên làm việc Admin")
def admin_verify(authorization: Optional[str] = Header(default=None)):
    """
    Kiểm tra token phiên làm việc hiện tại:
    - Trả về valid=True nếu token hợp lệ và còn hạn.
    - Trả về valid=False nếu token sai hoặc hết hạn.
    """
    if not authorization:
        return AdminVerifyResponse(valid=False, message="Chưa cung cấp token xác thực")
        
    token = authorization
    if token.startswith("Bearer "):
        token = token[7:].strip()
        
    is_valid = validate_admin_token(token)
    return AdminVerifyResponse(
        valid=is_valid,
        message="Phiên làm việc hợp lệ" if is_valid else "Phiên làm việc không hợp lệ hoặc đã hết hạn"
    )

@router.post("/admin-logout", summary="Đăng xuất khỏi trang quản trị")
def admin_logout():
    """Đăng xuất phiên làm việc của quản trị viên."""
    return {"success": True, "message": "Đã đăng xuất thành công"}
