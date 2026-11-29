# Roadmap phát triển AI Chatbot Agent cho Rentzy

## 1. Bối cảnh và mục tiêu

Rentzy hiện đã có nền tảng chatbot gồm FastAPI, LangGraph, PostgreSQL, Qdrant, Redis, tìm kiếm catalog bằng hình ảnh, ghi nhớ ngữ cảnh sản phẩm, RAG chính sách và luồng thu thập nhu cầu tư vấn.

Mục tiêu ưu tiên của giai đoạn tiếp theo là **tăng chuyển đổi từ hội thoại thành yêu cầu thuê đồ có thể xử lý**, đồng thời bảo đảm hệ thống đủ an toàn và ổn định để chuẩn bị chạy thật.

Các nguyên tắc bắt buộc:

- Backend là nguồn sự thật duy nhất cho catalog, tồn kho, lịch thuê, thông tin khách hàng và trạng thái nghiệp vụ.
- LLM chỉ nhận diện intent, trích xuất tham số và gọi action/tool của backend.
- LLM không được tự suy đoán sản phẩm còn hàng theo ngày, không tự xác nhận đặt thuê và không tuyên bố thao tác thành công nếu backend chưa trả kết quả thành công.
- Không gửi PII thô, secret, mã serial hoặc quyền truy cập database trực tiếp cho LLM.
- Mọi thay đổi phải giải quyết ở mức tổng quát, không hard-code theo một sản phẩm, thương hiệu hay tình huống cụ thể.
- Database runtime và bản backup không được đưa lên Git.

## 2. Thứ tự ưu tiên tổng thể

| Ưu tiên | Giai đoạn | Kết quả cần đạt |
|---|---|---|
| P0 | Release gate và độ tin cậy | Hệ thống an toàn, test ổn định, không rò rỉ DB và không trả câu trả lời rỗng |
| P1 | Chuẩn hóa Catalog API | Chatbot đọc được đầy đủ thông tin thuê, giá, cọc, size và số lượng hiện tại |
| P2 | Stylist tư vấn có hướng dẫn | Chatbot thu thập đúng nhu cầu và đề xuất sản phẩm có căn cứ |
| P3 | Availability và yêu cầu thuê | Kiểm tra tình trạng theo khoảng ngày và tạo yêu cầu thuê qua backend |
| P4 | Analytics, handoff và feedback | Đo được funnel, quản lý chuyển người thật và cải thiện chất lượng liên tục |

---

## 3. P0 — Release gate và độ tin cậy

### 3.1. Mục tiêu

Loại bỏ các rủi ro có thể làm sai dữ liệu, làm hỏng trải nghiệm hoặc gây sự cố khi triển khai production.

### 3.2. Phạm vi công việc

#### A. Không theo dõi database trong Git

- Bổ sung quy tắc ignore cho `db/*.db`, các file SQLite phụ trợ và file database tạm.
- Gỡ các file database đang được Git theo dõi bằng `git rm --cached`, không xóa file đang sử dụng trên máy.
- Giữ script restore và tài liệu phục hồi để có thể tái tạo database từ backup.
- Không commit file backup dump hoặc dữ liệu production.

#### B. Bắt buộc xác thực session trong production

- Production phải từ chối khởi động nếu session authentication bị tắt.
- Token/session phải được backend xác minh trước khi đọc hoặc ghi dữ liệu hội thoại.
- Không tin các định danh khách hàng do LLM hoặc client tự truyền mà chưa xác thực.
- Thêm giới hạn request và chống replay ở các action có tác động nghiệp vụ.

#### C. Không trả HTTP 200 với nội dung rỗng

- Nếu LLM hoặc reply writer lỗi, backend phải trả fallback message hợp lệ hoặc lỗi có cấu trúc.
- Ghi lại `error_code`, `request_id`, stage bị lỗi và latency; không ghi prompt chứa PII.
- Phân biệt lỗi tạm thời, lỗi cấu hình và lỗi dữ liệu để client có cách xử lý phù hợp.

#### D. Ổn định test suite

- Tách test unit khỏi integration/live tests.
- Mỗi test sử dụng database tạm hoặc transaction rollback; tuyệt đối không sửa `db/rentzy_kb.db`.
- Mock network và LLM ở unit tests.
- Gắn marker rõ ràng cho test cần Docker, internet, API thật hoặc model thật.
- Sửa các test cũ bị lệch contract auth/API hiện tại.
- Bảo đảm thư mục test không bị `.gitignore` che mất ngoài ý muốn.

#### E. Observability cơ bản

- Structured logging theo `request_id`, `session_id` đã hash, intent, action, latency và status.
- Metrics tối thiểu: tỷ lệ lỗi, fallback, câu trả lời rỗng, timeout, tool failure và latency p50/p95.
- Health check tách trạng thái app, database, Redis, vector store và dịch vụ catalog.

### 3.3. File dự kiến chỉnh sửa

Danh sách cụ thể cần được xác nhận lại bằng CodeGraph trước khi triển khai:

- `.gitignore`
- `app/core/config.py`
- Các middleware/router xử lý session và chat
- `app/services/reply_writer.py`
- Cấu hình pytest và các fixture database/network/LLM
- Tài liệu vận hành restore database

### 3.4. Kiểm thử

- Production config không cho phép tắt auth.
- Request không có token, token sai và token hết hạn đều bị từ chối đúng contract.
- Lỗi model không bao giờ tạo `reply_message=""`.
- Chạy toàn bộ unit test không làm thay đổi checksum của database thật.
- Kiểm tra `git status` không xuất hiện database runtime hoặc backup mới.

### 3.5. Tiêu chí hoàn thành

- Test bắt buộc trong CI đạt 100%.
- Không còn test tác động vào database dùng thật.
- Không có đường dẫn production nào bỏ qua session auth.
- Không có phản hồi chat thành công nhưng nội dung rỗng.
- Database không còn được Git theo dõi.

---

## 4. P1 — Chuẩn hóa và mở rộng Catalog API

### 4.1. Mục tiêu

Biến dữ liệu catalog hiện có thành contract ổn định để chatbot có thể tư vấn chính xác về sản phẩm, giá, cọc, size và khả năng thuê hiện tại.

### 4.2. Nguồn dữ liệu hiện tại

Catalog service nằm tại `app/services/rentzy_catalog.py`, dùng base URL:

```text
https://api.rentzy.vn
```

Các endpoint đang dùng:

- `POST /v1/consumer/product/list`
- `GET /v1/product/product-detail/{product_id}`
- `GET /v1/brand`
- `GET /v1/brand/{brand_id}`

Product detail hiện có thể cung cấp các nhóm dữ liệu quan trọng:

- Trạng thái thuê/bán: `canBeRented`, `isRentEnabled`, `canBeSold`, `allowToPurchasing`.
- Giá: `rentalPrice`, `originalRentalPrice`, `depositPrice`, `salePrice`, `originalPrice`.
- Hình ảnh và mô tả: `primaryImageUrl`, `imageUrls`, `description`.
- Phân loại: `brand`, `category`, `categories`, `madeIn`.
- Size và tồn hiện tại: `attributeSets`, `attributeSerials`, `variants`, `sizeMeasurements`.
- Thông tin bổ sung: `moreInfo`, `moreInfoOutside`.

### 4.3. Thiết kế contract nội bộ

Tạo model chuẩn hóa, ví dụ `ProductRentalFacts`, chỉ chứa dữ liệu chatbot cần:

- `product_id`, `product_code`, `name`.
- `brand`, `categories`.
- `is_rent_enabled`, `can_be_rented`, `can_be_sold`.
- `rental_price`, `original_rental_price`, `deposit_price`.
- `sale_price`, `original_price` nếu cần hiển thị.
- `sizes[]` gồm tên size, số lượng thuê hiện tại và thông tin đo tương ứng.
- `primary_image_url`, `image_urls`.
- `description`, `customer_safe_more_info`.
- `source_updated_at` hoặc `fetched_at`.

Không đưa `attributeSerials.serials` vào context của LLM. Nếu backend cần serial để xử lý tồn kho, serial phải được giữ nội bộ.

### 4.4. Tool/action dự kiến

- `get_product_detail(product_id)`
- `get_product_rental_options(product_id)`
- `search_catalog_products(filters, pagination)`
- `check_current_rentable_quantity(product_id, size)`

Mỗi tool trả kết quả có cấu trúc với `status`, `data`, `error_code`, `checked_at` và `source`.

### 4.5. Quy tắc nghiệp vụ

- `rentableQuantities` chỉ được mô tả là số lượng thuê hiện tại do catalog trả về.
- Không dùng `rentableQuantities` để khẳng định còn hàng cho một khoảng ngày trong tương lai.
- Nếu dữ liệu thiếu hoặc mâu thuẫn, trả `unknown` và hướng người dùng sang kiểm tra availability.
- Giá và cọc phải giữ nguyên kiểu tiền tệ, không để LLM tự tính hoặc tự làm tròn.

### 4.6. File dự kiến chỉnh sửa/tạo mới

- `app/services/rentzy_catalog.py`
- `app/services/rentzy_brands.py`
- Model/schema catalog nội bộ
- Tool/action registry cho catalog
- Unit tests và contract tests cho API catalog

### 4.7. Kiểm thử

- Parse đủ các dạng response: field thiếu, `null`, list rỗng, nhiều size, sản phẩm chỉ bán hoặc ngừng thuê.
- Contract test với snapshot đã loại PII/serial.
- Timeout, retry có giới hạn, rate limit và response schema sai.
- Bảo đảm serial không xuất hiện trong prompt/log/output gửi người dùng.

### 4.8. Tiêu chí hoàn thành

- Một product detail được chuẩn hóa ổn định thành `ProductRentalFacts`.
- Chatbot trả lời đúng giá thuê, tiền cọc, size và trạng thái thuê hiện tại từ backend.
- Không tuyên bố availability theo ngày từ catalog hiện tại.

---

## 5. P2 — Guided stylist và đề xuất sản phẩm có căn cứ

### 5.1. Mục tiêu

Chuyển chatbot từ tìm kiếm sản phẩm đơn giản thành trợ lý tư vấn, thu thập đủ tiêu chí trước khi đề xuất và giải thích được vì sao từng lựa chọn phù hợp.

### 5.2. Thông tin cần thu thập

- Dịp sử dụng: tiệc, cưới, đi làm, chụp ảnh, du lịch hoặc nhu cầu khác.
- Ngày bắt đầu và ngày kết thúc thuê.
- Size hoặc số đo người dùng tự nguyện cung cấp.
- Khoảng ngân sách.
- Màu sắc, phong cách, độ trang trọng và kiểu dáng mong muốn.
- Showroom/khu vực nhận đồ nếu có liên quan.

Chỉ hỏi những trường còn thiếu và cần thiết cho bước hiện tại; không tạo cảm giác như một biểu mẫu dài.

### 5.3. Pipeline đề xuất

1. LLM nhận diện intent và trích xuất tiêu chí.
2. Backend kiểm tra và chuẩn hóa tiêu chí.
3. Lọc sản phẩm được phép thuê.
4. Lọc theo size và ngân sách.
5. Lọc/xếp hạng theo dịp, category, phong cách và màu sắc.
6. Với các ứng viên đầu, gọi product detail để re-ground dữ liệu mới nhất.
7. Nếu đã có rental availability API, kiểm tra theo ngày; nếu chưa có, ghi rõ trạng thái ngày chưa được xác nhận.
8. Trả tối đa 4 lựa chọn để tránh gây quá tải.

### 5.4. Cách trình bày kết quả

Mỗi sản phẩm cần có:

- Tên, hình ảnh và link.
- Giá thuê và tiền cọc nếu có.
- Size phù hợp hoặc size hiện có.
- Lý do phù hợp với nhu cầu.
- Trạng thái availability rõ ràng: đã kiểm tra, chưa kiểm tra hoặc không xác định.
- CTA tiếp theo: kiểm tra lịch, yêu cầu tư vấn hoặc chọn sản phẩm khác.

### 5.5. Quản lý trạng thái hội thoại

Session state lưu các tiêu chí đã xác nhận, nhưng:

- Người dùng có thể sửa từng tiêu chí bất cứ lúc nào.
- Dữ liệu nhạy cảm phải tối thiểu hóa và có TTL.
- Dữ liệu backend luôn ghi đè suy luận của LLM.
- Không coi size do LLM suy đoán từ ảnh là dữ liệu đã xác nhận.

### 5.6. Feature flag

- Bật đề xuất sản phẩm qua feature flag theo môi trường hoặc tỷ lệ session.
- Có thể tắt nhanh mà không làm hỏng chat cơ bản.
- Ghi nhận phiên bản ranking/prompt để so sánh chất lượng.

### 5.7. File dự kiến chỉnh sửa/tạo mới

- Dialogue graph và state schema.
- Agent/node tư vấn sản phẩm.
- Catalog search/ranking service.
- Action registry.
- Reply formatting cho recommendation cards.
- Unit, integration và conversation regression tests.

### 5.8. Kiểm thử

- Hội thoại thiếu từng loại tiêu chí.
- Người dùng đổi ngân sách, ngày, size hoặc dịp giữa chừng.
- Không có sản phẩm phù hợp và có sản phẩm thay thế.
- Catalog timeout hoặc product detail thay đổi sau lần search đầu.
- Không bịa giá, size, ảnh, availability hoặc lý do không có trong dữ liệu.
- Đánh giá offline trên bộ hội thoại chuẩn theo relevance, groundedness và task completion.

### 5.9. Tiêu chí hoàn thành

- Chatbot thu thập đủ tiêu chí tối thiểu mà không hỏi lặp.
- Mọi đề xuất đều truy vết được về dữ liệu catalog.
- Không quá 4 sản phẩm trong một lượt đề xuất.
- Người dùng luôn có bước tiếp theo rõ ràng.

---

## 6. P3 — Rental availability và tạo yêu cầu thuê

### 6.1. Mục tiêu

Cho phép chatbot tiến gần đến chuyển đổi thật: kiểm tra sản phẩm có thể thuê theo khoảng ngày và tạo một yêu cầu thuê không ràng buộc để nhân viên hoặc hệ thống tiếp tục xử lý.

### 6.2. API backend cần bổ sung

#### A. Kiểm tra availability

```http
POST /v1/rental/availability/check
```

Input dự kiến:

```json
{
  "product_id": 7219,
  "size": "S",
  "start_date": "YYYY-MM-DD",
  "end_date": "YYYY-MM-DD",
  "showroom_id": "optional"
}
```

Output dự kiến:

```json
{
  "status": "available | unavailable | unknown",
  "available_quantity": 1,
  "alternatives": [],
  "checked_at": "ISO-8601",
  "source_version": "string"
}
```

Validation bắt buộc:

- Ngày bắt đầu không ở trước ngày hiện tại theo timezone `Asia/Ho_Chi_Minh`.
- Ngày kết thúc không trước ngày bắt đầu.
- Product và size phải tồn tại và được phép thuê.
- Backend xử lý buffer giao/nhận, vệ sinh, đơn đã giữ và đơn đã xác nhận.
- Kết quả `unknown` được dùng khi nguồn tồn kho không khả dụng; không tự đổi thành `available`.

#### B. Tạo yêu cầu thuê không ràng buộc

```http
POST /v1/rental/requests
```

Input dự kiến:

```json
{
  "idempotency_key": "uuid",
  "contact_token": "backend-issued-token",
  "product_id": 7219,
  "size": "S",
  "start_date": "YYYY-MM-DD",
  "end_date": "YYYY-MM-DD",
  "showroom_id": "optional",
  "notes": "optional"
}
```

Output phải gồm ID yêu cầu, trạng thái authoritative và bước tiếp theo. API phải idempotent để retry không tạo trùng.

#### C. Giữ hàng tạm thời — giai đoạn sau MVP

```http
POST /v1/rental/holds
```

Chỉ triển khai khi backend hỗ trợ transaction/lock nguyên tử, TTL rõ ràng và xác thực OTP hoặc tài khoản. Chatbot không được tự tạo hold chỉ dựa trên dữ liệu LLM trích xuất.

### 6.3. Action của chatbot

- `check_rental_availability`
- `create_rental_request`
- `create_temporary_hold` — chỉ mở sau khi API và auth đạt yêu cầu

LLM chỉ thu thập/thể hiện tham số. Backend phải kiểm tra lại product, size, ngày, liên hệ, quyền và trạng thái tồn kho.

### 6.4. Luồng MVP

1. Người dùng chọn sản phẩm hoặc yêu cầu gợi ý.
2. Chatbot thu thập size và khoảng ngày.
3. Backend kiểm tra availability.
4. Nếu có hàng, chatbot hỏi xác nhận để tạo yêu cầu tư vấn/thuê.
5. Backend tạo rental request idempotent.
6. Chatbot chỉ xác nhận thành công khi nhận kết quả thành công cùng request ID từ backend.
7. Nếu hết hàng, đề xuất ngày/size/sản phẩm thay thế từ dữ liệu backend.

### 6.5. Bảo mật và riêng tư

- Dùng contact token thay cho gửi số điện thoại/email thô vào prompt.
- Mask PII trong log và analytics.
- Action thay đổi trạng thái phải yêu cầu xác nhận rõ ràng từ người dùng.
- Rate limit theo session/contact/IP đã hash.
- Có audit log cho mỗi lần kiểm tra, tạo request và tạo hold.
- Không để model chọn endpoint hoặc truyền tham số tùy ý ngoài schema allowlist.

### 6.6. Kiểm thử

- Boundary theo ngày, timezone và khoảng thuê giao nhau.
- Race condition khi hai người cùng yêu cầu sản phẩm cuối.
- Retry, timeout và idempotency.
- Product ngừng thuê giữa hội thoại.
- Token liên hệ sai/hết hạn.
- Prompt injection cố gọi action không được phép.
- LLM không được tuyên bố thành công khi backend lỗi hoặc timeout.

### 6.7. Tiêu chí hoàn thành

- Availability theo ngày đến từ rental backend, không phải suy luận từ catalog.
- Rental request không bị tạo trùng khi retry.
- Mọi thay đổi trạng thái có audit trail và xác nhận người dùng.
- MVP chỉ tạo yêu cầu không ràng buộc; chưa tự động giữ hàng/thanh toán.

---

## 7. P4 — Analytics, handoff và feedback loop

### 7.1. Mục tiêu

Đo được chatbot có giúp người dùng tìm và thuê sản phẩm hay không, đồng thời tạo quy trình rõ ràng khi cần chuyển cho nhân viên.

### 7.2. First-party event model

Event không chứa PII thô, tối thiểu gồm:

- `chat_session_started`
- `intent_detected`
- `recommendation_requested`
- `recommendation_shown`
- `product_viewed`
- `availability_checked`
- `availability_unavailable`
- `rental_request_started`
- `rental_request_created`
- `handoff_requested`
- `handoff_accepted`
- `conversation_feedback_submitted`
- `tool_failed`

Thuộc tính gợi ý: session ID đã hash, channel, experiment/version, product ID, category, status, latency và timestamp.

### 7.3. Funnel chính

```text
Chat started
  -> Recommendation shown
  -> Product selected
  -> Availability checked
  -> Rental request started
  -> Rental request created
  -> Rental confirmed ngoài chatbot
```

Backend first-party event là nguồn chuẩn. Có thể map các event phù hợp sang GA4 để phân tích web, nhưng không phụ thuộc GA4 làm nguồn nghiệp vụ.

### 7.4. Human handoff

Trạng thái handoff cần lưu bền vững:

- `requested`
- `queued`
- `assigned`
- `in_progress`
- `resolved`
- `closed`

Payload cho nhân viên chỉ gồm dữ liệu cần thiết: tóm tắt nhu cầu, sản phẩm đã xem, size/ngày đã xác nhận, availability gần nhất và contact token. Nhân viên có thể tiếp quản mà không cần đọc toàn bộ prompt nội bộ.

### 7.5. Feedback và eval

- Cho phép đánh giá hữu ích/không hữu ích ở cấp câu trả lời hoặc hội thoại.
- Lưu reason code, không yêu cầu người dùng cung cấp dữ liệu nhạy cảm.
- Xây bộ eval từ lỗi thật đã ẩn danh: sai sản phẩm, sai giá, bịa availability, hỏi lặp, action sai hoặc handoff chậm.
- Theo dõi theo phiên bản prompt/model/ranking/tool contract.

### 7.6. Metrics quan trọng

- Recommendation click/select rate.
- Availability check rate.
- Rental request conversion rate.
- Tool success/error/timeout rate.
- Grounded response rate.
- Handoff rate và thời gian nhận xử lý.
- Tỷ lệ người dùng phải hỏi lại hoặc bỏ cuộc.

### 7.7. Kiểm thử

- Event phát đúng một lần khi retry.
- Không có PII trong event payload.
- Handoff không mất trạng thái khi restart.
- Dashboard đối chiếu được với dữ liệu backend.
- Feedback không làm gián đoạn hội thoại.

### 7.8. Tiêu chí hoàn thành

- Có thể đo toàn bộ funnel từ bắt đầu chat đến rental request.
- Có alert cho tool failure và conversion giảm bất thường.
- Handoff có trạng thái rõ ràng và có chủ sở hữu.
- Dữ liệu feedback đi vào bộ regression/eval định kỳ.

---

## 8. Chiến lược kiểm thử và phát hành

### 8.1. Các tầng kiểm thử

- **Unit:** parser, validation, normalization, ranking và state transition.
- **Contract:** catalog API, availability API và rental request API.
- **Integration:** graph + tool + backend giả lập.
- **Conversation regression:** bộ hội thoại đại diện cho các intent và trường hợp lỗi.
- **Security:** auth bypass, prompt injection, excessive agency, PII leakage và replay.
- **Load:** catalog search, availability check và chat concurrency.
- **Live smoke:** tập nhỏ, có kiểm soát, không tạo booking/hold thật ngoài môi trường test.

### 8.2. Quy trình rollout

1. Bật trong development với API giả lập.
2. Chạy staging với dữ liệu test và observability đầy đủ.
3. Canary theo tỷ lệ session nội bộ/nhỏ.
4. So sánh error rate, latency và funnel với baseline.
5. Tăng dần tỷ lệ khi đạt ngưỡng.
6. Có kill switch riêng cho recommendation, availability và rental action.

### 8.3. Điều kiện rollback

- Tool error hoặc timeout vượt ngưỡng.
- Có phản hồi xác nhận sai trạng thái thuê.
- Phát hiện PII/serial trong prompt, log hoặc analytics.
- Conversion giảm mạnh hoặc latency vượt SLO.
- Backend contract thay đổi không tương thích.

---

## 9. Thứ tự triển khai đề xuất

### Sprint 1 — P0

- Git hygiene cho database.
- Production auth guard.
- Fallback response và error contract.
- Tách test database/network/LLM.
- Logging, metrics và health checks cơ bản.

### Sprint 2 — P1

- `ProductRentalFacts` và catalog normalization.
- Tool product detail/rental options.
- Contract tests và chống lộ serial.

### Sprint 3 — P2

- Criteria state và guided questions.
- Filtering/ranking pipeline.
- Recommendation cards và feature flag.
- Conversation eval baseline.

### Sprint 4 — P3 MVP

- Availability API và tool.
- Rental request API idempotent và tool.
- Xác nhận người dùng, audit log và security tests.

### Sprint 5 — P4

- First-party analytics events.
- Funnel dashboard.
- Durable handoff lifecycle.
- Feedback-to-eval workflow.

### Sau MVP

- OTP/tài khoản khách hàng.
- Temporary hold nguyên tử có TTL.
- Thanh toán/đặt cọc nếu nghiệp vụ và bảo mật đã sẵn sàng.
- Tối ưu ranking bằng dữ liệu chuyển đổi đã ẩn danh.

---

## 10. Các quyết định đã khóa

- Mục tiêu chính: tạo chuyển đổi, không chỉ trả lời FAQ.
- Giai đoạn sản phẩm: chuẩn bị chạy thật.
- Có thể bổ sung backend API.
- Catalog API hiện tại chỉ là nguồn sự thật cho thông tin sản phẩm và số lượng thuê hiện tại.
- Rental backend là nguồn sự thật cho availability theo khoảng ngày.
- MVP tạo **rental request không ràng buộc**, chưa tự giữ hàng.
- Temporary hold chỉ được triển khai với API nguyên tử và xác thực OTP/tài khoản.
- Timezone nghiệp vụ: `Asia/Ho_Chi_Minh`.
- Kênh ưu tiên đầu tiên: web chatbot.

## 11. Quy tắc phê duyệt trước khi code

Trước khi triển khai mỗi phase, cần tạo implementation plan riêng cho phase đó, bao gồm:

- Mục tiêu và phạm vi chính xác.
- Các file sẽ tạo/chỉnh sửa sau khi kiểm tra bằng CodeGraph.
- Contract/schema thay đổi.
- Migration và khả năng tương thích ngược.
- Các bước triển khai cụ thể.
- Phương án test và rollback.

Chỉ bắt đầu code sau khi người dùng xác nhận implementation plan của phase tương ứng. Không tự ý commit hoặc push.
