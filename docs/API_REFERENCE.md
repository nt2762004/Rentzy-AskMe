# API Rentzy chatbot

Tài liệu dành cho người tích hợp website, giao diện Admin và vận hành backend Rentzy chatbot.

Base URL ví dụ: `http://127.0.0.1:8000`. Prefix mặc định là `/api/v1`, do `API_V1_STR` cấu hình. Các path bên dưới dùng prefix mặc định. Toàn bộ URL, token, số điện thoại và dữ liệu trong ví dụ là minh họa, không phải thông tin đăng nhập hoặc dữ liệu khách thực.

## 1. Schema và quy ước

- [openapi.json](openapi.json) chứa schema của 39 path, 43 operation trong các router API, gồm cả hai operation Meta tùy chọn. Snapshot được bổ sung mô tả xác thực/lỗi phiên theo kiểm tra runtime; không phải schema tải từ máy production.
- Một số endpoint trả dictionary động và không khai báo `response_model`, nên schema thành công trong OpenAPI không liệt kê hết trường. Các trường nghiệp vụ quan trọng được mô tả ở các mục tương ứng bên dưới.
- Khi development, `/docs`, `/redoc` và `/api/v1/openapi.json` cung cấp tài liệu tự động theo cấu hình đang chạy. Production tắt ba URL này. API Meta chỉ xuất hiện trên server khi `META_CHANNEL_ENABLED=true`.
- JSON request dùng `Content-Type: application/json`; upload ảnh/Word dùng `multipart/form-data`.
- Response thành công mặc định là HTTP 200. Tạo visual evaluation case trả 201; callback OAuth trả 303. Không suy ra tác vụ nền đã xong từ HTTP 200 hoặc `accepted=true`.
- Middleware trả `X-Request-ID` để đối chiếu log. Giữ token và secret ngoài URL/log. Giá tiền catalog dùng VND.

Các lệnh `curl` dùng cú pháp shell POSIX; trên PowerShell có thể dùng `curl.exe` và đổi cách nối dòng. Chỉ chạy ví dụ ghi/xóa/sync trên dữ liệu test hoặc theo quyền vận hành đã được cấp.

Đặt `BASE=http://127.0.0.1:8000` trong shell. Thay mọi `chat_example` bằng session ID vừa được cấp và đặt `SESSION_TOKEN`, `ADMIN_TOKEN` từ response tương ứng trước khi gọi endpoint có xác thực; các dấu `<...>` là chỗ điền dữ liệu, không phải token dùng được.

### Xác thực

| Loại | Header hoặc dữ liệu | Áp dụng |
| --- | --- | --- |
| Public | Không cần token | Tạo phiên, đăng nhập Admin, health/readiness, các trang frontend |
| Chat | `X-Rentzy-Session-Token: <SESSION_TOKEN>` | Chat, lịch sử, reset, liên hệ, tìm ảnh của đúng `session_id` |
| Admin | `Authorization: Bearer <ADMIN_TOKEN>` | Knowledge, sync catalog, visual evaluation, status/start OAuth Drive |
| OAuth callback | `state`, `code` và cookie trình duyệt đã cấp lúc bắt đầu | Callback Drive; không đưa Admin bearer vào query string |
| Meta | Verify token ở GET; HMAC raw body ở POST | Chỉ khi bật kênh Meta |

Production bắt buộc `SESSION_AUTH_ENFORCED=true`. `/chat/contact` còn kiểm tra token ngay cả khi tắt cờ trong môi trường phát triển. Token chat không thay thế token Admin và không dùng được cho phiên khác.

CORS dùng `CORS_ALLOWED_ORIGINS` là danh sách origin; `allow_credentials=false`. Header được cho phép gồm `Accept`, `Authorization`, `Content-Type`, `X-Rentzy-Session-Token`. Luồng OAuth Drive nên chạy trong trình duyệt cùng origin với trang Admin để nhận cookie callback.

### Lỗi và gửi lại request

Lỗi FastAPI thông thường có dạng `{"detail":"..."}`; lỗi validation 422 có `detail` là mảng. Một số nghiệp vụ trả `detail` là object. Không giả định mọi lỗi đều có `code` hoặc `detail` luôn là chuỗi.

Các lỗi phiên có thêm mã để frontend xử lý:

| HTTP | `code` | Cách xử lý |
| --- | --- | --- |
| 401 | `session_invalid` | Phiên/token không hợp lệ hoặc hết hạn; giữ nội dung và cho khách chọn bắt đầu mới |
| 503 | `session_store_unavailable` | Kho phiên/xác thực chưa truy cập được; không coi là hết hạn và không tự tạo phiên thay thế |

```json
{
  "detail": "Dịch vụ phiên chat tạm thời chưa truy cập được. Vui lòng thử lại.",
  "code": "session_store_unavailable"
}
```

Form liên hệ có thể trả 409 với `detail` khi chưa có yêu cầu tư vấn hoặc khách gửi số khác số đã ghi nhận.

Nếu timeout hoặc mất kết nối sau khi gửi, kiểm tra trạng thái trước khi gửi lại request tư vấn, reset, sync hoặc xóa.

## 2. Phiên và hội thoại

Nguồn: `app/api/v1/chat.py`, `app/schemas/chat.py`, `app/core/auth.py`.

### POST /api/v1/chat/session

Public; không có body. Tạo phiên khách và cấp capability token.

```sh
curl -X POST "$BASE/api/v1/chat/session"
```

Response:

```json
{
  "session_id": "chat_example",
  "session_token": "<SESSION_TOKEN>",
  "expires_in": 86400
}
```

`expires_in` là số giây theo `REDIS_TTL`. Lưu cả ID lẫn token. ID riêng lẻ không đủ để đọc/ghi phiên. Session data được gia hạn khi lưu, còn token có thời hạn riêng từ lúc cấp.

### POST /api/v1/chat/init

Public; endpoint tương thích với luồng khởi tạo hồ sơ cũ. Body gồm `session_id?`, `name?`, `phone?`, `email?`, `is_guest=false`. Nếu cung cấp tên thì tối thiểu hai ký tự sau trim; số/email được kiểm tra định dạng khi có giá trị.

**Hành vi thực tế:** luôn tạo phiên mới. `session_id` đầu vào không dùng để khôi phục; không tìm phiên cũ bằng số điện thoại. Nếu `is_guest=false` và có số hợp lệ thì tạo kèm hồ sơ; nếu không thì tạo khách. Đây không phải API đăng nhập/OTP hoặc API xác nhận yêu cầu tư vấn.

Response `ChatInitResponse` gồm các trường của session cộng `is_guest`, `has_contact_info`, `user_name`, `masked_phone`, `chat_history=[]`, `restored_from_history=false`.

### GET /api/v1/chat/history/{session_id}

Chat token. Không có body. Response `ChatHistoryResponse`:

```json
{
  "session_id": "chat_example",
  "is_active": true,
  "has_contact_info": false,
  "user_profile": null,
  "chat_history": [
    {"role": "user", "content": "Cho mình xem hotline", "image_url": null, "timestamp": "2026-12-03T10:00:00"}
  ],
  "contact_invited": false
}
```

Khi có hồ sơ, `user_profile` chỉ trả `name`, `masked_phone`, `masked_email`. Danh sách tin nhắn vẫn là nội dung hội thoại, không phải bản xuất đã ẩn mọi PII. Mỗi `ChatMessage` có `role`, `content`, `image_url`, `timestamp`; không có trường thẻ sản phẩm riêng. Ngữ cảnh sản phẩm được backend giữ để hỏi tiếp nhưng không xuất toàn bộ qua endpoint này.

### POST /api/v1/chat

Chat token. JSON `ChatRequest`:

| Trường | Yêu cầu | Ý nghĩa |
| --- | --- | --- |
| `session_id` | Bắt buộc | Phiên tương ứng token |
| `message` | Một trong hai | Chuỗi không rỗng sau trim |
| `client_action` | Một trong hai | `show_visual_search_guidance`, `get_support_hotline`, `get_showroom_address` |
| `user_profile` | Tương thích cũ | Không dùng để ghi đè hồ sơ backend trong chat thông thường |

Phải có đúng một trong `message` và `client_action`; có cả hai hoặc không có đều trả 422. Những tool nội bộ như `request_consultation`, `get_product_detail` không được gửi tùy ý qua `client_action`.

```sh
curl -X POST "$BASE/api/v1/chat" \
  -H 'Content-Type: application/json' \
  -H "X-Rentzy-Session-Token: $SESSION_TOKEN" \
  -d '{"session_id":"chat_example","message":"Mẫu thứ hai trong kết quả ảnh giá thuê bao nhiêu?"}'
```

Response `ChatResponse` luôn cần `session_id`, `intent`, `intent_title`, `confidence`, `reply_message`. Các trường còn lại:

| Trường | Cách dùng |
| --- | --- |
| `reply_error` | Có thể khác null dù HTTP 200: bộ viết phản hồi lỗi và backend dùng lời đáp an toàn |
| `intent` | Thường là `overview`, `product`, `booking`, `support`, `fallback`; một số đường chuyên biệt dùng nhãn khác |
| `need_clarification`, `suggested_options` | Hiển thị câu hỏi/gợi ý làm rõ |
| `products`, `recommendation_products` | Dữ liệu sản phẩm; nhóm tham khảo không phải kết quả nhận diện |
| `visual_result_type` | Trạng thái kết quả ảnh khi phù hợp; có thể null |
| `sources` | Nguồn/bằng chứng có thể kèm phản hồi; mỗi mục có thể chứa `title`, `document_title`, `url` và `asset_urls[]` (URL ảnh công khai từ tài liệu active) |
| `actions` | Thao tác UI đã được backend cho phép |
| `handled_by` | Thành phần xử lý, phục vụ chẩn đoán; không dùng làm bằng chứng đã tạo booking |
| `require_contact_info`, `offer_contact` | Mời thu thập liên hệ theo trạng thái backend |
| `has_contact_info`, `identity_updated` | Trạng thái hồ sơ trong phiên |
| `suggest_sales` | Cờ tương thích; không có nghĩa tự động gửi một thông báo đến Sales |

`actions` theo `ChatAction` có `type` thuộc `upload_image`, `call_support`, `open_map`, `open_zalo`; `label` và các trường phù hợp như `phone`, `display_phone`, `address`, `url`. Chỉ hiển thị thao tác được response cấp, không tạo URL hoặc số liên hệ từ văn bản LLM.

Ví dụ request nút nhanh:

```json
{"session_id":"chat_example","client_action":"get_support_hotline"}
```

### POST /api/v1/chat/contact

Chat token; chỉ dùng sau lời mời/yêu cầu tư vấn hợp lệ. JSON:

```json
{"session_id":"chat_example","phone":"0901234567","name":"Khách thử nghiệm","email":"customer@example.com"}
```

- `session_id`, `phone` bắt buộc. Số được chuẩn hóa về 10 chữ số bắt đầu bằng `0`.
- `name` tùy chọn; khi có nội dung phải dài 2–80 ký tự sau chuẩn hóa khoảng trắng.
- `email` tùy chọn; tối đa 255 ký tự, đúng định dạng khi có nội dung.
- Nếu chưa có trạng thái yêu cầu tư vấn phù hợp: 409. Nếu đã có số liên hệ và gửi một số khác: 409; dùng luồng đổi số trong chat.

Response `ChatContactResponse`: `accepted=true`, `masked_phone`, `reply_message`, `reply_error?`. `accepted` xác nhận ghi nhận, không xác nhận nhân viên đã liên hệ hoặc Drive đã đồng bộ. Lỗi ghi nhận outbox/phiên có thể trả 503; nội dung `detail` có thể nói dữ liệu đã được tiếp nhận một phần.

### POST /api/v1/chat/reset

Chat token; body `{"session_id":"chat_example"}`. Backend ghi snapshot tư vấn cuối nếu đủ điều kiện, xóa phiên cũ, thu hồi token cũ và tạo phiên mới. Response `ChatResetResponse` có `success`, `session_id` mới, `session_token` mới, `expires_in`, `message`.

Thay cả ID và token sau response thành công. Nếu token đã hết hạn, reset không vượt qua xác thực; sau khi khách chọn bắt đầu mới, dùng `/chat/session`. Nếu việc tạo mới thất bại, frontend cần giữ nội dung cũ thay vì xóa trước.

## 3. Tìm ảnh và đồng bộ catalog

Nguồn: `app/api/v1/products.py`, `app/schemas/product.py`.

### POST /api/v1/products/visual-search

Chat token; upload multipart:

| Form field | Yêu cầu | Giới hạn |
| --- | --- | --- |
| `image` | Bắt buộc | Ảnh JPEG, PNG hoặc WebP; tối đa `5 * 1024 * 1024` byte |
| `session_id` | Bắt buộc | Phiên đúng token |
| `message` | Tùy chọn | Yêu cầu đi kèm như màu, size, khoảng giá hoặc hỏi giá mẫu trong ảnh |
| `limit` | Mặc định 4 | Backend chuẩn hóa số lượng về 1–8; giá trị `0` dùng 4 |

```sh
curl -X POST "$BASE/api/v1/products/visual-search" \
  -H "X-Rentzy-Session-Token: $SESSION_TOKEN" \
  -F 'session_id=chat_example' \
  -F 'message=Tìm mẫu tương tự và cho mình biết giá' \
  -F 'limit=4' -F 'image=@dress.jpg'
```

Ảnh rỗng, vượt dung lượng hoặc không xử lý được trả **400**, không phải 413 trong endpoint hiện tại. Thiếu field hoặc sai kiểu form trả 422. Không tự đặt header multipart boundary khi dùng `curl -F`/`FormData`.

Response `VisualSearchResponse` gồm `session_id`, `intent`, `intent_title`, `reply_message`, `reply_error`, `visual_result_type`, `visual_search_issue`, `total_found`, `products`, `recommendation_products`, `suggested_options`, `image_url`, `handled_by`, `offer_contact`, `actions`, `require_contact_info`, `has_contact_info`.

| Trường hoặc giá trị | Ý nghĩa |
| --- | --- |
| `exact_match`, `similar_match` | Kết quả đã được backend đối chiếu ở mức tương ứng |
| `no_confident_match` | Chưa có kết quả nhận diện đủ tin cậy; `products=[]` |
| `visual_result_type=null` | Xử lý chưa khả dụng; xem `visual_search_issue` |
| `visual_search_issue` | `verification_unavailable`, `retrieval_unavailable`, `processing_unavailable` hoặc null |
| `total_found` | Số thẻ nhận diện trong response tại lúc dựng kết quả; không phải tổng catalog và không bao gồm toàn bộ nhóm tham khảo |
| `image_url` | Hiện là null trong luồng endpoint xử lý ảnh trong bộ nhớ |

`ProductCard` gồm `product_id`, `name`, `category`, `rental_price`, `similarity_score`; các trường bổ sung: `color`, `brand_price`, `available_sizes`, `primary_image_url`, `product_detail_url`, `status`, `description`, `rerank_reason`, `brand_name`, `match_type`, `is_coming`, `availability_status`. `match_type` có thể là `exact`, `same_design_variant`, `catalog_visual_match` hoặc null; `is_coming` là boolean hoặc null (`true` nếu hàng sắp về); `availability_status` có thể là `available`, `coming_soon` hoặc null. `RecommendationProductCard` thêm `recommendation_reason`.

Không coi `similarity_score` là xác suất hoặc lời hứa còn hàng theo ngày thuê. Một response 200 vẫn có thể mang `reply_error` hoặc `visual_search_issue`; frontend phải xét nội dung thay vì chỉ xét HTTP.

### API sync cho Admin

Tất cả endpoint trong bảng này cần Admin bearer. Tham số khởi chạy là **query**, không phải JSON body.

| Method và path | Input | Response chính |
| --- | --- | --- |
| `POST /api/v1/products/catalog-sync` | `force_refresh=false` | `accepted`, `message`; nếu bị chặn có `reason` và trạng thái hiện tại/`active_sync` |
| `GET /api/v1/products/catalog-sync-status` | Không | `running`, `phase`, số sản phẩm/ảnh/batch xử lý, lỗi, thời điểm, `last_result`, `cache` |
| `POST /api/v1/products/catalog-visual-sync` | `max_products?` | `accepted`, `message`, `max_products`; tác vụ embedding catalog/ma trận NumPy |
| `GET /api/v1/products/catalog-visual-sync-status` | Không | Trạng thái tác vụ, coverage/cache/model và tiến độ tùy trạng thái dịch vụ |

Fingerprint sync và visual embedding sync không thay thế nhau. `accepted=false` có thể vẫn là HTTP 200, với `sync_already_running` hoặc `other_sync_running`. Theo dõi status; tác vụ nền không phải job bền vững tự tiếp tục sau khi tiến trình chết.

## 4. Xác thực Admin và Google Drive

### Tài khoản Admin

| Method và path | Input | Response và lỗi |
| --- | --- | --- |
| `POST /api/v1/auth/admin-login` | JSON `{"password":"<ADMIN_PASSWORD>"}`; chuỗi 1–256 ký tự | `{"success":true,"token":"<ADMIN_TOKEN>"}`; 401 mật khẩu sai, 503 kho phiên chưa sẵn sàng |
| `GET /api/v1/auth/admin-verify` | Header Authorization nếu có | `{"valid":true/false}`; token không hợp lệ thường trả 200 với `valid=false` |
| `POST /api/v1/auth/admin-logout` | Header Authorization nếu có | `{"success":true}`; thu hồi token được cung cấp |

Mỗi lần đăng nhập có token độc lập. TTL tối đa theo `ADMIN_TOKEN_TTL_SECONDS` (mặc định 604800 giây), idle theo `ADMIN_SESSION_IDLE_SECONDS` (mặc định 1800 giây). Truy cập Admin hợp lệ chạm thời gian idle; `/admin-verify` cũng kiểm tra/chạm token. Không có API đăng ký tài khoản Admin hoặc đặt mật khẩu mới qua website.

```sh
curl -X POST "$BASE/api/v1/auth/admin-login" \
  -H 'Content-Type: application/json' -d '{"password":"<ADMIN_PASSWORD>"}'
curl "$BASE/api/v1/knowledge/stats" -H "Authorization: Bearer $ADMIN_TOKEN"
```

### Google Drive

| Method và path | Xác thực/Input | Response |
| --- | --- | --- |
| `GET /api/v1/admin/drive/status` | Admin bearer | `configured`, `connected`, `status`, `google_email`, `last_error`, `last_sync_error`, `pending_exports`, `can_connect` |
| `POST /api/v1/admin/drive/oauth/start` | Admin bearer; không body | `authorization_url`; cấp cookie HttpOnly SameSite=Lax, hạn 600 giây |
| `GET /api/v1/admin/drive/oauth/callback` | Query `state`, `code` và cookie cùng trình duyệt | HTTP 303 đến `/admin?drive=connected` hoặc `/admin?drive=error`; xóa cookie callback |

Mở `authorization_url` trong cùng trình duyệt đã gọi start. State dùng một lần, PKCE, nonce cookie và token Admin đang còn hiệu lực được kiểm tra khi callback. Cookie callback hiện gắn đường dẫn `/api/v1/admin/drive/oauth/callback`; nếu đổi prefix API cần xét cả đường dẫn này và redirect URI.

Start có thể trả 409 khi đã liên kết tài khoản, 503 khi cấu hình/điều kiện OAuth chưa phù hợp, hoặc 401 khi thiếu Admin token. Callback thể hiện lỗi bằng redirect, không phải mặc định trả JSON lỗi. Chưa có endpoint disconnect/reconnect/delete-account.

## 5. Quản trị knowledge

Tất cả endpoint `/api/v1/knowledge/...` cần Admin bearer, **ngoại trừ** `GET /api/v1/knowledge/assets/{asset_id}` là endpoint công khai phục vụ ảnh đính kèm của tài liệu đang `active`. Nguồn: `app/api/v1/knowledge.py`, `app/schemas/knowledge.py`.

### Upload và nạp mới

| Method và path | Input | Response chính |
| --- | --- | --- |
| `POST /api/v1/knowledge/upload-docx` | Multipart `file` bắt buộc; `topic?`, `approver?` | `document_id`, `title`, `record_id`, `topic`, `sub_topic`, `version`, `updated_at`, `status`, `total_chunks`, `message` |
| `POST /api/v1/knowledge/upload-docx-batch` | Multipart nhiều field `files`; `topic?`, `approver?` áp dụng chung | `total_files`, `successful_count`, `failed_count`, `pending_count`, `results`, `errors`, `pending`, `stopped_reason`, `resume_after`, `total_chunks_ingested`, `message` |
| `POST /api/v1/knowledge/extract-image` | Multipart `file` bắt buộc (PNG/JPEG/WebP, ≤ 5 MiB); `topic?`, `approver?`, `hints?` | `ImageExtractPreviewResponse`: `title`, `topic`, `sub_topic`, `layout_type`, `extraction_confidence`, `warnings[]`, `full_markdown`, `chunks[]` (chưa ghi DB/Qdrant) |
| `POST /api/v1/knowledge/upload-image` | Multipart `file` bắt buộc (PNG/JPEG/WebP, ≤ 5 MiB); `topic?`, `approver?`, `hints?` | `document_id`, `title`, `record_id`, `topic`, `sub_topic`, `version`, `updated_at`, `status`, `layout_type`, `warnings[]`, `total_chunks`, `assets[]`, `message` |
| `POST /api/v1/knowledge/ingest` | JSON `DocumentCreate` | `DocumentResponse`: `id`, `title`, `metadata`, `created_at`, `updated_at_dt` |
| `POST /api/v1/knowledge/ingest-with-assets` | Multipart: `document_json` (JSON `DocumentCreate` bắt buộc), `files?` (danh sách ảnh đính kèm; bắt buộc nếu `content_type=image_asset`) | `id`, `document_id`, `title`, `status`, `total_chunks`, `assets[]`, `message` |
| `POST /api/v1/knowledge/seed-excel` | Không body | `total_ingested`, `documents`, `message`; cần file training Excel được cấp riêng |

Upload Word chỉ chấp nhận tên file `.docx` không rỗng. Upload ảnh knowledge (`extract-image`, `upload-image`, `ingest-with-assets`) chỉ chấp nhận PNG, JPEG, WebP tối đa 5 MiB mỗi ảnh và chuẩn hóa sang WebP tối đa 1600px trước khi lưu `document_assets` trong PostgreSQL/SQLite. Khi người dùng chọn chế độ bỏ text (`content_type=image_asset`) ở màn xem trước Admin, vẫn bắt buộc đính kèm ít nhất 1 file ảnh trong `files`. Endpoint Word chưa khai báo trần byte riêng như ảnh; cần giới hạn upload ở gateway. Không dùng giới hạn 5 MiB của ảnh để suy ra giới hạn Word.

Hết quota embedding ở upload đơn trả 429:

```json
{"detail":{"reason":"embedding_quota_exhausted","quota_scope":"<scope>","resume_after":null}}
```

Upload batch có thể trả HTTP 200 nhưng chỉ hoàn thành một phần. Khi hết quota, những file chưa xong nằm trong `pending`, `stopped_reason=embedding_quota_exhausted`; không gửi lại toàn bộ `results` đã thành công. Lỗi file có thể nằm trong `errors` thay vì lỗi HTTP của cả batch.

Ví dụ multipart:

```sh
curl -X POST "$BASE/api/v1/knowledge/upload-docx" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -F 'file=@policy.docx' -F 'topic=chinh_sach' -F 'approver=Rentzy Business Team'
```

`DocumentCreate` bắt buộc có `title`, `content`, `metadata`. Trong metadata bắt buộc `topic`, `updated_at`, `approver`, `source_url`. `updated_at` là chuỗi được mô tả YYYY-MM-DD; `source_url` là chuỗi, không phải kiểm chứng URL đang truy cập được. `status` là `active` hoặc `inactive`, mặc định `active`; `version` mặc định `1.0`.

Metadata tùy chọn gồm `record_id`, `document_title`, `sub_topic`, `target_audience`, `effective_date`, `section_title`, `parent_section`, `heading_level`, `breadcrumb`, `content_type`, `key_terms`, `question`, `answer`. Schema đầy đủ nằm trong OpenAPI.

```json
{
  "title": "Chính sách thử nghiệm",
  "content": "Nội dung đã được bộ phận nghiệp vụ phê duyệt.",
  "metadata": {
    "topic": "chinh_sach",
    "status": "active",
    "updated_at": "2026-12-03",
    "approver": "Rentzy Business Team",
    "source_url": "https://example.com/policy"
  }
}
```

### Tìm kiếm và thống kê

| Method và path | Input | Response |
| --- | --- | --- |
| `POST /api/v1/knowledge/search` | JSON `query` bắt buộc, `top_k=5` trong 1–50, `filter?` | `query`, `total_results`, `results[]` |
| `GET /api/v1/knowledge/stats` | Không | `total_documents`, `active_documents`, `inactive_documents`, `total_chunks`, `qdrant_points_count`, `collection_name` |
| `GET /api/v1/knowledge/documents` | Query `topic?`, `status?` | Danh sách tài liệu, `total_chunks`, `total_assets`; hiện chưa có offset/limit |
| `GET /api/v1/knowledge/documents/{doc_id}` | Path ID | Nội dung, metadata tài liệu, `total_chunks`, `chunks[]`, `assets[]` (`asset_id`, `filename`, `mime_type`, `width`, `height`, `size_bytes`, `url`, `admin_url`); 404 nếu không có |
| `GET /api/v1/knowledge/documents/{doc_id}/assets/{asset_id}` | Path `doc_id`, `asset_id` (Admin bearer) | File ảnh nhị phân của tài liệu (kể cả `inactive`); 404 nếu không tìm thấy |
| `GET /api/v1/knowledge/assets/{asset_id}` | Path `asset_id` (Công khai, không cần bearer) | File ảnh nhị phân cho widget; chỉ trả 200 khi tài liệu đang `active`, trả 404 nếu `inactive` hoặc đã xóa |

`SearchFilter` hỗ trợ `status` (mặc định active), `record_id`, `document_id`, `topic`, `sub_topic`, `content_type`, `approver`, `version`, `source_url`. Mỗi search result có `chunk_id`, `question?`, `answer?`, `content`, `score`, `metadata` theo `ChunkMetadata`.

Chi tiết chunk có breadcrumb, section/parent/heading, key terms, liên kết chunk trước/sau và `qdrant_status`: `present`, `missing` hoặc `unavailable`. Stats có thể báo số point là 0 khi không đọc được Qdrant; không dùng giá trị này thay cho readiness.

### Sửa và xóa

| Method và path | Input | Response chính |
| --- | --- | --- |
| `PUT /api/v1/knowledge/documents/{doc_id}/status` | Query **`new_status`** bắt buộc, `active` hoặc `inactive` | `document_id`, `new_status`, `message` |
| `PUT /api/v1/knowledge/documents/{doc_id}` | JSON `DocumentUpdate`, chỉ gửi trường cần đổi | `document_id`, `title`, `topic`, `sub_topic`, `status`, `version`, `updated_at`, `total_chunks`, `message` |
| `DELETE /api/v1/knowledge/documents/{doc_id}` | Path ID | `document_id`, `cleanup_status`, `message` |
| `POST /api/v1/knowledge/documents/batch-delete` | JSON `{"document_ids":["<id>"]}`; ít nhất một ID | `deleted_count`, `deleted_ids`, `cleanup_status`, `message` |
| `POST /api/v1/knowledge/reconcile-qdrant` | Query `dry_run=false` | `collection_name`, `total_qdrant_points`, `active_documents`, `inactive_documents`, `synced_to_active`, `synced_to_inactive`, `orphan_points_deleted`, `dry_run`, `message` |

`DocumentUpdate` có các trường tùy chọn: `title`, `content`, `status`, `topic`, `sub_topic`, `record_id`, `question`, `answer`, `source_url`, `updated_at`, `approver`, `version`, `breadcrumb`, `content_type`. Đổi nội dung/tiêu đề sẽ phân đoạn và tạo embedding lại; đổi metadata cập nhật payload tương ứng.

`cleanup_status=completed|pending` nói về việc dọn vector. `pending` không có nghĩa tài liệu vẫn còn nguyên trong database. Batch response `deleted_ids` dùng danh sách đã yêu cầu; đối chiếu `deleted_count` khi có ID không tồn tại. Endpoint ID đơn không tìm thấy trả 404.

### Đồng bộ thương hiệu

| Method và path | Input | Response |
| --- | --- | --- |
| `POST /api/v1/knowledge/sync-brands` | Không body | `accepted`, `message` hoặc `reason` và trạng thái sync |
| `GET /api/v1/knowledge/sync-brands/status` | Không | Trạng thái registry persistent, tiến độ scan catalog, số brand/alias, version, lỗi và độ cũ của sync |

Có thể nhận `accepted=false` với HTTP 200 nếu đang có tác vụ sync. Chờ tác vụ hiện tại và đọc status trước khi khởi chạy lại.

## 6. Đánh giá chất lượng tìm ảnh

Tất cả endpoint `/api/v1/visual-evaluation/...` cần Admin bearer. Nguồn: `app/api/v1/visual_evaluation.py`, `app/schemas/visual_evaluation.py`.

| Method và path | Input | Response |
| --- | --- | --- |
| `GET /api/v1/visual-evaluation/summary` | Không | `active_cases`, `cases_by_type`, `latest_run` |
| `GET /api/v1/visual-evaluation/cases` | Query `active_only=true`, `case_type?`, `offset=0` (≥0), `limit=100` (1–500) | Danh sách `VisualEvaluationCaseOut` |
| `POST /api/v1/visual-evaluation/cases` | JSON `VisualEvaluationCaseCreate` | HTTP 201, case vừa tạo |
| `PATCH /api/v1/visual-evaluation/cases/{case_id}` | JSON `VisualEvaluationCaseUpdate` | Case sau cập nhật; 404 nếu không có |
| `POST /api/v1/visual-evaluation/cases/seed-catalog` | Query `product_limit=100` (1–2000), `images_per_product=1` (1–6) | `success`, `products_selected`, `cases_created`, `duplicates_skipped` |
| `POST /api/v1/visual-evaluation/runs` | Query theo bảng dưới | `accepted`, `retriever_name`, `output_dimensionality`, `candidate_product_limit`, `images_per_product` |
| `GET /api/v1/visual-evaluation/status` | Không | `running`, `phase`, `run_id`, bộ đếm xử lý/cache, `last_error`, `last_metrics` |
| `GET /api/v1/visual-evaluation/runs/{run_id}` | Path ID | ID/retriever/version/status, `total_cases`, `processed_cases`, `metrics`, `error`, thời điểm; 404 nếu không có |

`VisualEvaluationCaseCreate` gồm `query_image_url` HTTP(S) bắt buộc; `expected_product_id` bắt buộc trừ khi `case_type=not_in_catalog`; `expected_brand_id?`, `expected_brand_name?`, `case_type=catalog_original`, `source=manual`, `notes?`. ID tối đa 100 ký tự, brand name tối đa 255, case type 2–50 và source 2–100 ký tự.

Case output thêm `id`, `is_active`, `created_at`, `updated_at`. Update hỗ trợ đổi identity, `case_type`, `source`, `notes`, `is_active`; không có trường sửa `query_image_url` và chưa có DELETE case. Dùng `is_active=false` để loại case khỏi bộ active.

| Query khi chạy benchmark | Mặc định và giới hạn |
| --- | --- |
| `retriever_name` | `fingerprint`; hỗ trợ `fingerprint` hoặc `gemini` |
| `limit` | Không đặt; nếu đặt trong 1–5000 |
| `output_dimensionality` | 768; Gemini chỉ chấp nhận 768, 1536 hoặc 3072 |
| `candidate_product_limit` | 100; trong 10–2000 |
| `images_per_product` | 1; trong 1–6 |

Đang chạy benchmark có thể trả HTTP 200 với `accepted=false`, `reason=benchmark_already_running`. Không có API hủy benchmark. Tác vụ tải ảnh/gọi Gemini có thể sử dụng mạng và quota thật.

## 7. Meta webhook tùy chọn

Hai endpoint này **không được mount khi `META_CHANNEL_ENABLED=false`**. Nguồn: `app/api/v1/meta_webhook.py`.

### GET /api/v1/meta/webhook

Query dùng đúng tên `hub.mode`, `hub.verify_token`, `hub.challenge`. Khi mode là `subscribe` và verify token đúng cấu hình, trả HTTP 200 `text/plain` chứa challenge. Sai điều kiện trả 403.

### POST /api/v1/meta/webhook

Gửi JSON raw body cùng `X-Hub-Signature-256: sha256=<hex digest>`. Digest là HMAC-SHA256 của **đúng byte raw body** bằng `META_APP_SECRET`; không serialize JSON lại sau khi tính chữ ký.

```json
{
  "object": "page",
  "entry": [{"messaging": [{"sender": {"id": "<TEST_SENDER_ID>"}, "message": {"text": "Tôi cần tư vấn"}}]}]
}
```

| Response text | HTTP | Ý nghĩa |
| --- | --- | --- |
| `INVALID_SIGNATURE` | 401 | Thiếu/sai chữ ký hoặc secret |
| `INVALID_JSON` | 400 | Không parse được JSON |
| `IGNORED_EVENT` | 200 | Object không phải `page`/`instagram` |
| `EVENT_RECEIVED` | 200 | Đã nhận event; xử lý tin nhắn ở background |

Echo bị bỏ qua; backend lấy text, quick reply payload hoặc postback. Phiên có dạng `meta_<sender_id>`. HTTP 200 chỉ là tiếp nhận webhook, chưa xác nhận đã gửi phản hồi ra Meta. Không có endpoint website để tạo chữ ký thay cho Meta.

## 8. Health metrics và trang giao diện

| Method và path | Xác thực | Response |
| --- | --- | --- |
| `GET /api/v1/health` | Public | `status=online`, `project`, `api_version` |
| `HEAD /api/v1/health` | Public | Kiểm tra HTTP không cần body |
| `GET /api/v1/ready` | Public | 200 khi sẵn sàng, 503 khi không; JSON `status`, `components`, `checked_at`; `Cache-Control: no-store` |
| `GET /api/v1/metrics` | Không có token trong code | Prometheus text |
| `GET /metrics` | Không có token trong code | Cùng nội dung metrics ở root |
| `GET /`, `HEAD /` | Public | Trang website hoặc thông báo root khi thiếu file |
| `GET /admin`, `HEAD /admin` | Public shell | HTML Admin; dữ liệu quản trị vẫn cần Admin bearer |
| `GET /static/...` | Public | Asset frontend |

```json
{
  "status": "ready",
  "components": {"postgres": true, "redis": true, "qdrant": true},
  "checked_at": "2026-12-03T03:00:00+00:00"
}
```

Readiness là snapshot probe mỗi 10 giây, deadline mỗi thành phần 3 giây; snapshot quá 30 giây chuyển thành không sẵn sàng. Probe không tạo schema/collection. `checked_at` có thể null khi chưa probe lần nào. Chỉ kiểm tra ba backend này, không xác nhận Gemini/Drive/Lens/cache catalog hoạt động.

GET metrics và các HEAD/HTML/static route không nằm trong snapshot OpenAPI đã xuất vì được ẩn khỏi schema hoặc là route frontend. Bảo vệ metrics ở gateway nếu chỉ dành cho vận hành.

## 9. API ngoài do backend gọi

Đây là các phụ thuộc outbound của chatbot, không phải endpoint mới do FastAPI cung cấp. Contract ghi theo cách code hiện đang gọi; thay đổi từ nhà cung cấp cần đối chiếu và cập nhật service.

| Dịch vụ | Method và endpoint | Cách dùng trong dự án |
| --- | --- | --- |
| Catalog Rentzy | `POST https://api.rentzy.vn/v1/consumer/product/list` | Quét catalog để đồng bộ dữ liệu và đối chiếu ảnh; JSON có `search` rỗng, `pagination.page`, `pagination.pageSize`; đọc `items` hoặc một số cấu trúc `data.items`/`data.content` |
| Chi tiết Rentzy | `GET https://api.rentzy.vn/v1/product/product-detail/{id}` | Đọc object sản phẩm có `id`, thông tin brand, giá, ảnh, size rồi chuẩn hóa |
| Danh sách brand | `GET https://api.rentzy.vn/v1/brand` | Cập nhật brand registry |
| Chi tiết brand | `GET https://api.rentzy.vn/v1/brand/{id}` | Bổ sung thông tin brand khi cần |
| Ảnh catalog | `https://img.rentzy.vn/...` | Ghép đường dẫn tương đối, tải ảnh làm fingerprint/embedding |
| Gemini | SDK `google-genai`, adapter trong dịch vụ LLM/embedder | Phân loại, viết phản hồi, phân tích ảnh và embedding; khóa/model/quota từ cấu hình |
| SerpAPI/Lens | `POST https://serpapi.com/image`, `GET https://serpapi.com/search` | Upload ảnh và tìm Lens dự phòng khi được sử dụng; cần `SERPAPI_KEY` |
| Google OAuth | `https://accounts.google.com/o/oauth2/v2/auth`, `POST https://oauth2.googleapis.com/token` | Kết nối tài khoản Drive, đổi code/làm mới token qua luồng OAuth |
| Google Drive | SDK Google Drive API v3 | Tìm/tạo thư mục, tạo/cập nhật/xóa file tư vấn theo chức năng worker |
| Meta Send API | `POST https://graph.facebook.com/{META_API_VERSION}/me/messages` | Gửi typing/text/quick replies khi bật kênh Meta |
| PostgreSQL, Redis, Qdrant | SQL, Redis protocol, Qdrant client | Lưu dữ liệu, token/phiên và vector knowledge; không phải API khách gọi trực tiếp |

Ví dụ payload quét catalog để đồng bộ dữ liệu phục vụ tìm ảnh:

```json
{"search":"","pagination":{"page":1,"pageSize":20}}
```

Code gọi API catalog/brand hiện không gửi token khách hàng Rentzy theo một luồng đăng nhập riêng. Nếu Rentzy thay domain, yêu cầu auth mới hoặc thay cấu trúc response, cần cập nhật các service; chưa có một biến môi trường chung đổi tất cả endpoint catalog/brand/ảnh.

Nguồn: `app/services/rentzy_catalog.py`, `app/services/rentzy_brands.py`, `app/services/reverse_image.py`, `app/services/llm.py`, `app/services/embedder.py`, `app/services/drive_oauth.py`, `app/services/meta.py`.

## 10. Kiểm tra khi tích hợp hoặc bàn giao

1. Tạo phiên, gọi chat/history với đúng token; xác nhận token sai phiên bị từ chối.
2. Gửi ảnh, đọc riêng `products` và `recommendation_products`, thử hỏi tiếp giá/size theo đúng mẫu.
3. Chỉ gửi form khi backend mời; thử chưa đủ điều kiện, số sai, đổi số và xác nhận.
4. Kiểm tra phản hồi 503/401; frontend giữ bản nháp và cho khách chọn bắt đầu mới khi phiên hết hạn.
5. Đăng nhập Admin, nạp tài liệu test, tìm/sửa/bật tắt/xóa và theo dõi `cleanup_status`.
6. Khởi chạy từng tác vụ sync/benchmark rồi kiểm tra status, không dừng ở `accepted=true`.
7. Nếu dùng Drive/Meta, kiểm tra bằng tài khoản và dữ liệu test đã được cho phép; không suy từ unit test thành tích hợp live đã được nghiệm thu.
8. Đối chiếu snapshot OpenAPI khi đổi route/schema và kiểm tra trên image sẽ bàn giao.
