# Triển khai Rentzy chatbot bằng Docker Compose

Nhánh `release` chỉ chứa mã chạy và cấu hình mẫu. Không có database, bản backup, khóa API hoặc file `.env` trong Git hay Docker image. PostgreSQL, Redis và Qdrant phải được cấp riêng và truy cập được từ máy chạy container.

## 1. Chuẩn bị máy chủ và dữ liệu

- Cài Docker Engine và Docker Compose plugin; dành đủ RAM cho ứng dụng và cache catalog (thực tế thường trên 400 MiB khi nạp xong, cộng thêm phần xử lý yêu cầu).
- Chuẩn bị PostgreSQL, Redis, Qdrant bên ngoài container. Nếu dùng dữ liệu hiện có, chuyển backup PostgreSQL và dữ liệu Qdrant bằng quy trình riêng, kiểm tra schema/vector trước khi chạy. Redis chứa session có thể bắt đầu mới nếu không cần giữ phiên cũ.
- Đặt reverse proxy HTTPS trước cổng `127.0.0.1:10000` của máy chủ. Không công khai cổng ứng dụng trực tiếp ra Internet.
- Cấp DNS/domain HTTPS cho chatbot và cấu hình Google OAuth consent/client nếu cần xuất tư vấn ra Google Drive.

## 2. Tạo cấu hình bí mật trên máy chủ

Sau khi checkout nhánh `release`, tạo `.env` từ `.env.example` ngay trên máy chủ và giới hạn quyền đọc (`chmod 600 .env` trên Linux). Điền giá trị thật; không đưa `.env` vào Git, Docker build context hoặc lệnh `docker build --build-arg`.

Các nhóm quan trọng cần kiểm tra:

- `ENVIRONMENT=production`, `DEBUG=false`, `ADMIN_PASSWORD` là bí mật mạnh tối thiểu 16 ký tự.
- `DATABASE_URL` là URL PostgreSQL thật (nên có TLS); `QDRANT_URL`/`QDRANT_API_KEY` và thông tin `REDIS_*` trỏ tới dịch vụ ngoài. Trong container, `localhost` là chính container, không phải máy chủ.
- `GEMINI_API_KEY` và các model được phép sử dụng đúng tài khoản/quota production.
- `CORS_ALLOWED_ORIGINS` bao gồm các origin website thực sự nhúng widget; không dùng `*` cho production.
- Nếu dùng Drive cá nhân: đặt `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI` và `GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY`. Redirect URI phải khớp **chính xác** URI HTTPS đã đăng ký trong Google Cloud: `https://<domain-chatbot>/api/v1/admin/drive/oauth/callback`. Nếu tái sử dụng kết nối Drive đã lưu trong PostgreSQL, giữ nguyên khóa mã hóa cũ; đổi khóa sẽ khiến refresh token cũ không giải mã được và phải kết nối lại.

Các URL/khóa trong `.env.example` chỉ là ví dụ. Nếu dịch vụ ngoài chặn IP, mở quyền truy cập từ máy chủ này trước khi triển khai. Dữ liệu backup không nằm trong nhánh này; bàn giao backup qua kênh riêng có kiểm soát.

## 3. Chạy và kiểm tra

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f rentzy-bot
curl -fsS http://127.0.0.1:10000/api/v1/health
curl -fsS http://127.0.0.1:10000/api/v1/ready
```

`/api/v1/ready` chỉ sẵn sàng sau khi dịch vụ ngoài và cache catalog hoàn tất; lần nạp cache đầu mỗi lần khởi động process có thể mất vài phút. Nếu lỗi PostgreSQL, production không tự chuyển sang SQLite. Nếu schema cũ không tương thích, ứng dụng không xóa bảng. Nếu Qdrant lỗi hoặc kích thước vector không khớp, ứng dụng không xóa collection để tạo lại; sửa cấu hình/dữ liệu rồi khởi động lại.

Kiểm tra tiếp qua domain HTTPS: `/`, `/admin`, asset widget, chat chữ, tra ảnh và một phiên xuất TXT lên Drive. `/docs` không phải tiêu chí kiểm tra vì endpoint này bị tắt trong production. Xác nhận callback OAuth hoạt động trên domain cuối cùng, không phải `localhost`.

Khi cập nhật, pull nhánh `release` rồi chạy lại `docker compose up -d --build`. Để dừng: `docker compose down` (không xóa dữ liệu của các dịch vụ ngoài). Theo dõi log/healthcheck và chuẩn bị bản sao lưu độc lập cho PostgreSQL và Qdrant.
