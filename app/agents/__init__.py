"""
Rentzy Multi-Agent System Package (4-Core Architecture)
=======================================================
Hệ thống Multi-Agent của Rentzy được tổ chức thành 4 Core Sub-Agents chuyên trách:

1. `overview`: Thông tin Rentzy và chính sách dịch vụ
   - Chỉ tra cứu Qdrant cho câu hỏi chính sách; thông tin liên hệ và giới thiệu đi theo dữ liệu backend.

2. `product`: Chuyên gia Sản phẩm & Stylist (Product & Stylist Agent)
   - Tìm kiếm sản phẩm trong catalog Rentzy và session, không tra cứu Qdrant.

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
