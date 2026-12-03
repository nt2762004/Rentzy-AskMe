# Dịch vụ và cấu hình triển khai Rentzy chatbot

Rentzy cấp tài khoản, đăng ký gói và quản lý các dịch vụ production. Source bàn giao gồm core chatbot, Docker/Compose và `.env.example`; secret, dữ liệu và backup được cấp riêng. Môi trường demo hiện dùng Free Tier.

Tra cứu thêm [chức năng chatbot](CHATBOT_FEATURES.md), [chi tiết API](API_REFERENCE.md) và [schema OpenAPI](openapi.json). Các tài liệu này đi kèm source; Dockerfile sao chép app/static vào image runtime.

## 1. Dịch vụ cần chuẩn bị

### Bắt buộc

| Dịch vụ | Cấu hình cần cấp | Yêu cầu triển khai |
| --- | --- | --- |
| Server ứng dụng | Docker Engine + Compose hoặc hosting chạy Docker; domain HTTPS | Mốc khởi đầu để benchmark: 1 CPU, 2 GB RAM cho riêng app; giữ 1 worker. Reverse proxy tới `127.0.0.1:10000`. Compose chỉ chạy app. |
| PostgreSQL | `DATABASE_URL` | Neon hoặc PostgreSQL tương thích, database production riêng, TLS và backup. Chọn compute/storage theo dữ liệu và tải thực tế. |
| Redis | `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, `REDIS_DB` | TCP Redis hỗ trợ HASH, SETEX, GETDEL, EXPIRE, EVAL. Lưu session/token; cấp đủ RAM, kết nối và operations. Nếu dùng Redis Cloud, 250 MB là mốc tham khảo để benchmark. |
| Qdrant | `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION_NAME` | Collection knowledge đúng model/chiều vector, đủ RAM/disk; có backup/snapshot. |
| Gemini API | `GEMINI_API_KEY`, các biến model/embedding trong `.env.example` | Project/billing của Rentzy; xác nhận quyền model và quota RPM/TPM/RPD thực tế. Đề xuất Paid API khi mở cho khách. |
| Rentzy API và ảnh | Cho phép server truy cập API/ảnh; xác nhận contract | Các endpoint đang tích hợp được liệt kê bên dưới. |

Các mức tài nguyên trên là điểm bắt đầu đo tải, không phải cam kết chịu tải. Nếu tự host PostgreSQL/Redis/Qdrant cùng máy, cấp thêm tài nguyên riêng. Chọn gói production theo quota, backup, SLA và tải; không mặc định Free Tier đủ dùng.

API hiện dùng:

- `https://api.rentzy.vn/v1/consumer/product/list`
- `https://api.rentzy.vn/v1/product/product-detail/{id}`
- `https://api.rentzy.vn/v1/brand` và `/v1/brand/{id}`
- `https://img.rentzy.vn`

Đổi domain, thêm auth hoặc thay response các API này cần cập nhật service; hiện chưa có biến môi trường chung cho toàn bộ endpoint.

### Theo tính năng

| Dịch vụ | Cấu hình cần cấp | Điều kiện sử dụng |
| --- | --- | --- |
| Google Drive | `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`, `GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY` | Cần cho luồng xuất tư vấn hiện tại. Bật Drive API, OAuth client Web, consent phù hợp production; Fernet key hợp lệ. Redirect URI: `https://<domain-chatbot>/api/v1/admin/drive/oauth/callback`. Admin liên kết tài khoản Rentzy; file lưu vào My Drive. |
| SerpAPI | `SERPAPI_KEY` | Google Lens dự phòng; chọn quota theo số lần fallback và throughput giờ. |
| Meta | `META_CHANNEL_ENABLED`, `META_VERIFY_TOKEN`, `META_APP_SECRET`, `META_PAGE_ACCESS_TOKEN` | Mặc định tắt; chỉ cấu hình khi triển khai kênh Meta. |

Tham chiếu gói/quota: [Render](https://render.com/docs/free), [Neon](https://neon.com/docs/introduction/plans), [Redis Cloud](https://redis.io/docs/latest/operate/rc/subscriptions/view-essentials-subscription/essentials-plan-details/), [Qdrant](https://qdrant.tech/documentation/cloud/), [Gemini](https://ai.google.dev/gemini-api/docs/rate-limits), [SerpAPI](https://serpapi.com/pricing). Xác nhận lại trong dashboard khi đăng ký.

## 2. Cấu hình ứng dụng

Tạo `.env` từ [`.env.example`](../.env.example), giữ model và thông số cache khớp dữ liệu đã bàn giao.

| Biến | Giá trị hoặc yêu cầu |
| --- | --- |
| `ENVIRONMENT` | `production` |
| `DEBUG` | `false` |
| `ADMIN_PASSWORD` | Bí mật riêng, tối thiểu 16 ký tự |
| `SESSION_AUTH_ENFORCED` | `true` |
| `CORS_ALLOWED_ORIGINS` | Origin chính xác của website/domain chatbot; không dùng `*` |
| `REDIS_HOST` | Hostname, không phải URL `redis://`; không dùng localhost của container cho dịch vụ ngoài |
| `EMBEDDING_MODEL_NAME`, `EMBEDDING_DIMENSION` | Khớp Qdrant knowledge; chiều mẫu hiện tại là `3072` |
| `CATALOG_RETRIEVAL_DIMENSION` | Khớp visual embedding cache; mẫu hiện tại là `768` |
| `ENABLE_UNIFIED_PRODUCT_TOOL_GRAPH`, `ENABLE_UNIFIED_VISUAL_TOOL` | Khai báo rõ theo bản đã nghiệm thu. Production mặc định tắt khi không khai báo; hai cờ này chưa có trong file mẫu hiện tại. |
| `CATALOG_SYNC_ON_STARTUP`, `CATALOG_RETRIEVAL_SYNC_ON_STARTUP` | Giữ `false` khi đã bàn giao cache; lần sync đầu chạy riêng trước mở dịch vụ |
| `CATALOG_SYNC_MAX_WORKERS` | File mẫu là `6`; trên máy nhỏ bắt đầu `1` hoặc `2`, đo RAM trước tăng |

Redis client hiện chưa có cấu hình TLS/ACL username riêng. Cần mạng riêng được bảo vệ hoặc proxy/tunnel tương thích; nếu dịch vụ yêu cầu TLS/username trực tiếp thì phải bổ sung hỗ trợ trong core. Không tự thêm biến `REDIS_SSL` vì code chưa đọc biến này.

## 3. Dữ liệu cần bàn giao

- PostgreSQL: tài liệu/chunk, brand registry, `product_visual_fingerprints`, `visual_embedding_cache`. Bàn giao manifest số lượng, model, dimension và preprocessing version.
- Qdrant: snapshot knowledge collection, tên/chiều vector và point ID khớp chunk PostgreSQL. Restore vào đích mới, đối chiếu trước mở dịch vụ.
- Hoặc khởi tạo mới: nạp tài liệu và lần lượt sync brand, fingerprint, visual embedding qua Admin; cần quota/thời gian cho lần nạp đầu. Schema rỗng chưa đủ để tra cứu.
- Redis có thể bắt đầu mới nếu chấp nhận kết thúc phiên cũ. Với bộ seed mới, không mang theo dữ liệu khách, kết nối Drive hoặc refresh token cá nhân. Secret/backup chuyển qua kênh riêng, không đưa vào Git/image.

## 4. Khởi chạy và kiểm tra

Các lệnh dành cho host Linux, chạy tại source release đã bàn giao:

```sh
# Chỉ tạo khi chưa có .env; điền cấu hình trước khi chạy app.
if [ ! -f .env ]; then cp .env.example .env; fi
chmod 600 .env
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 rentzy-bot
curl -fsS http://127.0.0.1:10000/api/v1/health
curl -fsS http://127.0.0.1:10000/api/v1/ready
```

- Cấu hình HTTPS/proxy cho `/`, `/admin`, `/api/v1/`, `/static/`; giới hạn request ở gateway và bảo vệ `/metrics`, `/api/v1/metrics`.
- `/ready` kiểm tra PostgreSQL, Redis và Qdrant định kỳ; trả 200 khi sẵn sàng, 503 khi không sẵn sàng hoặc kết quả kiểm tra đã quá hạn. Response có `status`, `components`, `checked_at`. Kiểm tra thêm cache fingerprint và log `[CatalogRetrieval:Matrix] ... ready=True`, rồi smoke test chat/ảnh/hỏi tiếp/auth; thử xuất Drive bằng dữ liệu giả nếu sử dụng.
- Khi thay `.env`, dùng `docker compose up -d --force-recreate rentzy-bot` để nhận cấu hình mới. Giữ image cũ và backup PostgreSQL/Qdrant trước cập nhật.

## 5. Lưu ý ảnh hưởng triển khai

- Worker tư vấn truy vấn PostgreSQL khoảng mỗi 10 giây, kể cả khi không có khách; tính compute Neon theo hoạt động này, không chỉ theo lượt chat.
- Cache ảnh và khóa sync nằm trong từng tiến trình; giữ 1 worker/instance đến khi kiểm thử scale và RAM. Test tải trên đúng build, dữ liệu và hạ tầng đích.
- Drive cần liên kết mới với tài khoản Rentzy cho bộ seed mới; lưu Fernet key để phục hồi. External OAuth app còn Testing có thể hết hạn refresh token sau 7 ngày với scope Drive; dùng cấu hình consent production phù hợp. Hiện chưa có UI tự đổi/kết nối lại tài khoản đã liên kết.
