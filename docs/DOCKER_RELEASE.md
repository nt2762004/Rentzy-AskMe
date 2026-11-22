# Triển khai Rentzy chatbot bằng Docker Compose

Nhánh `release` chỉ chứa mã chạy và cấu hình mẫu. Không có database, bản backup, khóa API hoặc file `.env` trong Git hay Docker image. PostgreSQL, Redis và Qdrant phải được cấp riêng và truy cập được từ máy chạy container.

Đây là gói triển khai, **không phải** bản sao dữ liệu đang chạy. Bên nhận cần chuẩn bị hạ tầng và dữ liệu theo mục 1 trước khi bật chatbot cho khách.

## 1. Chuẩn bị máy chủ và dữ liệu

- Cài Docker Engine và Docker Compose plugin; dành đủ RAM cho ứng dụng và cache catalog (thực tế thường trên 400 MiB khi nạp xong, cộng thêm phần xử lý yêu cầu).
- Chuẩn bị PostgreSQL, Redis, Qdrant bên ngoài container. Nếu dùng dữ liệu hiện có, chuyển bản sao PostgreSQL **mới được xác nhận đầy đủ** và snapshot Qdrant qua kênh bảo mật riêng. Khôi phục vào đích đã xác định, so sánh số bản ghi catalog/fingerprint/visual embedding và số point, tên collection, kích thước vector Qdrant với nguồn trước khi mở truy cập. Không khôi phục đè lên cơ sở dữ liệu đang sử dụng; Redis có thể bắt đầu mới nếu không cần giữ phiên chat cũ.
- Đặt reverse proxy HTTPS trước cổng `127.0.0.1:10000` của máy chủ. Không công khai cổng ứng dụng trực tiếp ra Internet.
- Cấp DNS/domain HTTPS cho chatbot và cấu hình Google OAuth consent/client nếu cần xuất tư vấn ra Google Drive.

## 2. Tạo cấu hình trên máy chủ

Sau khi checkout nhánh `release`, tạo `.env` từ `.env.example` ngay trên máy chủ và giới hạn quyền đọc (`chmod 600 .env` trên Linux). Điền giá trị thật; không đưa `.env` vào Git, Docker build context hoặc lệnh `docker build --build-arg`.

Các nhóm quan trọng cần kiểm tra:

- `ENVIRONMENT=production`, `DEBUG=false`, `ADMIN_PASSWORD` là bí mật mạnh tối thiểu 16 ký tự; `SESSION_AUTH_ENFORCED=true` là bắt buộc để API chat kiểm tra token phiên.
- `DATABASE_URL` là URL PostgreSQL thật (nên có TLS); `QDRANT_URL`/`QDRANT_API_KEY` và thông tin `REDIS_*` trỏ tới dịch vụ ngoài. Trong container, `localhost` là chính container, không phải máy chủ.
- `GEMINI_API_KEY` và các model được phép sử dụng đúng tài khoản/quota production.
- `CORS_ALLOWED_ORIGINS` bao gồm các origin website thực sự nhúng widget; không dùng `*` cho production.
- Với gói dữ liệu bàn giao mới, **không** sao chép kết nối Gmail, refresh token, Drive file ID hay khóa mã hóa cũ. Rentzy tạo OAuth client và `GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY` mới, đặt `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`; redirect URI phải khớp **chính xác** URI HTTPS đã đăng ký: `https://<domain-chatbot>/api/v1/admin/drive/oauth/callback`. Sau khi ứng dụng chạy, Admin kết nối tài khoản Google Workspace được chọn; code hiện lưu TXT trong **My Drive** của tài khoản đó, không phải Shared Drive. Workspace cần cho phép quyền `drive.file`; chỉ thử xuất bằng phiên dùng dữ liệu giả, không dùng dữ liệu khách thật.

Các URL/khóa trong `.env.example` chỉ là ví dụ. Nếu dịch vụ ngoài chặn IP, mở quyền truy cập từ máy chủ này trước khi triển khai. Dữ liệu backup không nằm trong nhánh này; bàn giao backup qua kênh riêng có kiểm soát.

Trước khi chạy, kiểm tra file cấu hình bằng `docker compose config --quiet` (không in giá trị secret ra terminal). Nếu không có file `.env`, Compose sẽ báo lỗi; không bỏ `env_file` để lách bước cấu hình. Không trỏ môi trường thử nghiệm vào PostgreSQL/Redis/Qdrant production để làm các phép thử có ghi.

## 3. Chạy và kiểm tra

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f rentzy-bot
curl -fsS http://127.0.0.1:10000/api/v1/health
curl -fsS http://127.0.0.1:10000/api/v1/ready
```

`/api/v1/health` chỉ xác nhận tiến trình HTTP đang trả lời. `/api/v1/ready` và healthcheck Compose hiện **chỉ kiểm tra PostgreSQL, Redis, Qdrant**; chúng có thể báo đạt **trước khi** cache tra ảnh hoàn tất. Vì vậy, trước khi mở widget cho khách, phải thấy log `[CatalogFingerprint:CacheDone]` và `[CatalogRetrieval:Matrix] ... ready=True`, đối chiếu số sản phẩm/vector với dữ liệu đã khôi phục, rồi thử tra ảnh trên dữ liệu thử. Nếu một bước cache lỗi hoặc thiếu dữ liệu, không coi tra ảnh đã sẵn sàng dù `/ready` trả 200. Cache trong RAM được nạp lại sau mỗi lần khởi động tiến trình và có thể mất vài phút.

Nếu lỗi PostgreSQL, production không tự chuyển sang SQLite. Nếu schema cũ không tương thích, ứng dụng không xóa bảng. Nếu Qdrant lỗi hoặc kích thước vector không khớp, ứng dụng không xóa collection để tạo lại; sửa cấu hình/dữ liệu rồi khởi động lại. Nếu `/ready` trả 503, xem trạng thái từng thành phần trong JSON và log; không sửa bằng cách tắt kiểm tra bảo mật hoặc xóa dữ liệu.

Kiểm tra tiếp qua domain HTTPS: `/`, `/admin`, asset widget và Lit nội bộ, tạo phiên chat, gửi chữ, tra ảnh và hỏi tiếp đúng sản phẩm; xác nhận API lịch sử từ chối yêu cầu thiếu/sai token phiên. Với Drive, liên kết Gmail qua Admin rồi thử một phiên có số điện thoại bằng dữ liệu thử: TXT được tạo và cập nhật đúng cùng file. `/docs` không phải tiêu chí kiểm tra vì endpoint này bị tắt trong production. Xác nhận callback OAuth hoạt động trên domain cuối cùng, không phải `localhost`.

Khi cập nhật, pull nhánh `release` rồi chạy lại `docker compose up -d --build`. Để dừng: `docker compose down` (không xóa dữ liệu của các dịch vụ ngoài). Theo dõi log/healthcheck và chuẩn bị bản sao lưu độc lập cho PostgreSQL và Qdrant.
