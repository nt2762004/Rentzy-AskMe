"""
Rentzy Multi-Agent System Package (4-Core Architecture)
=======================================================
Hệ thống Multi-Agent của Rentzy được tổ chức thành 4 Core Sub-Agents chuyên trách:

1. `overview`: Đại sứ Tri thức toàn diện (Universal Knowledge Agent)
   - Truy xuất toàn bộ tri thức của Rentzy trên Qdrant & DB (Giới thiệu, Showroom, Chính sách cọc, Hoàn cọc, Giá thuê, Giao nhận, Hàng nhập mới từ hãng, Gói Membership).

2. `product`: Chuyên gia Sản phẩm & Stylist (Product & Stylist Agent)
   - Tìm kiếm trang phục theo màu sắc, kích cỡ, dịp tiệc, ngân sách và tư vấn qua hình ảnh (Gemini Multimodal Vision).

3. `booking`: Đặt lịch & Đăng ký gói (Booking & Membership Agent - Upcoming)
   - Tiếp nhận các yêu cầu giữ đồ, đặt thuê theo ngày hoặc kích hoạt gói Membership.

4. `support`: Kênh Chăm sóc khách hàng (Customer Support Agent)
   - Xử lý khiếu nại, sự cố giao nhận, kết nối gặp nhân viên tư vấn/sale và thông tin Hotline.
"""

from app.agents import overview, product, booking, support

# Backward-compatible references
from app.agents import overview as policy
from app.agents import overview as membership
from app.agents import product as catalog

__all__ = [
    "overview",
    "product",
    "booking",
    "support",
    "policy",
    "membership",
    "catalog",
]
