# Báo cáo Benchmark Chịu tải & Thông số Đo lường — Rentzy Chatbot

> **Mục tiêu:** Đánh giá khả năng đáp ứng của Rentzy Chatbot đối với lưu lượng thực tế từ Google Analytics 4 (GA4) và ghi nhận toàn bộ thông số đo đạc trên Docker (`1 CPU / 2 GiB RAM`).  
> **Mã nguồn benchmark:** [`app/services/load_benchmark.py`](../app/services/load_benchmark.py), [`app/tasks/run_capacity_benchmark.py`](../app/tasks/run_capacity_benchmark.py), [`tests/test_load_benchmark_and_rate_limit.py`](../tests/test_load_benchmark_and_rate_limit.py).

---

## 1. Mục tiêu tải đối chiếu từ GA4 Rentzy (28 ngày)

- **Lưu lượng web từ 3 ảnh GA4:**
  - `~44,000` phiên truy cập (`session_start ≈ 44N`), trung bình `~1,500 – 1,600 sessions/ngày`.
  - `~18,000` người dùng hoạt động tại Việt Nam (+ `~3,200` quốc tế: US, China, Sweden, Singapore, Ireland, Australia...).
  - `~66,000` lượt xem trang (`page_view`); mobile web chiếm ưu thế lớn (`M_product_list_visited = 107N`, `M_product_detail_visited = 78N`).
- **Quy đổi sang tải dự kiến cho Chatbot:**
  - **Mức trung bình (tỷ lệ mở & chat `5% – 12%`):** `~80 – 190` phiên chat/ngày (`~250 – 700 turns/ngày`, `~1 – 3 turns/phút`).
  - **Giờ cao điểm tối / ngày chiến dịch (x2.5 – x3, dồn 25–35% vào 20h–22h):** `~200 – 500` phiên chat/ngày (`~500 – 1,800 turns/ngày`), đỉnh đồng thời **`5 – 15 CCU`** (`~10 – 35 RPM` gọi Gemini API).

---

## 2. Phân bổ kịch bản mô phỏng (`WORKLOAD_SCENARIOS`)

Mỗi đợt benchmark tự động phân bổ các request theo đúng hành vi sử dụng trên widget:

| Tỷ lệ | Kịch bản (`kind`) | Endpoint | Mô tả thao tác |
| ---: | --- | --- | --- |
| **35%** | `faq_greeting` | `POST /api/v1/chat` | Chào hỏi, hỏi địa chỉ showroom / hotline (`client_action`) |
| **25%** | `rag_policy` | `POST /api/v1/chat` | Hỏi gói Membership (Qdrant RAG + Postgres `active` + media policy) |
| **20%** | `burst_multi_turn` | `POST /api/v1/chat` | Gửi gộp nhiều tin nhắn (`burst_messages`: phí ship + lưu ý trả hàng) |
| **15%** | `visual_search` | `POST /api/v1/products/visual-search` | Tải ảnh PNG mẫu + câu hỏi giá/tình trạng |
| **5%** | `contact_capture` | `POST /api/v1/chat` | Yêu cầu biểu mẫu liên hệ tư vấn |

---

## 3. Bộ thông số đo lường sử dụng (`Metrics Dictionary`)

### 3.1. Nhóm Thông lượng & Sức chứa (`Throughput & Capacity`)
- **`ccu` (`ccu_level`):** Số luồng người dùng ảo gửi hội thoại đồng thời trong một đợt đo.
- **`pure_rps`:** Thông lượng xử lý thuần của hệ thống (`success_count / (duration_wall_s - total_cooldown_wait_s)`), không bị làm méo bởi thời gian ngủ chờ rate limit.
- **`effective_rpm`:** Số request hoàn thành thành công thực tế mỗi phút (`(success_count / duration_wall_s) * 60`).
- **`success_rate_pct` & `fallback_rate_pct`:** Tỷ lệ request HTTP `2xx` trả câu trả lời bình thường vs tỷ lệ rơi vào `safe_reply_fallback()`.
- **`estimated_monthly_turns` & `estimated_monthly_chat_sessions`:** Suy rộng thận trọng cho 28 ngày dựa trên cửa sổ `120 phút` cao điểm/ngày (`sustainable_rpm * 120 * 28`, chia trung bình `3.0 turns/phiên chat`).

### 3.2. Nhóm Độ trễ (`Latency Breakdown`)
- **`p50_latency_ms` / `p95_latency_ms` / `p99_latency_ms`:** Trung vị, phân vị 95% và phân vị 99% độ trễ xử lý thuần server + AI (loại trừ thời gian ngủ chờ rate limit).
- **`chat_p50_ms` / `chat_p95_ms`:** Độ trễ thuần tách riêng cho `POST /api/v1/chat`.
- **`visual_p50_ms` / `visual_p95_ms`:** Độ trễ thuần tách riêng cho `POST /api/v1/products/visual-search`.
- **`e2e_p95_ms`:** Tổng thời gian thực tế đầu-cuối (bao gồm cả thời gian chờ hồi quota `cooldown` khi chạy Free Tier).

### 3.3. Nhóm Rate Limit & Cooldown Gemini (`Free-Tier Pacing`)
- **`target_rpm`:** Trần tốc độ bắn request phía client (mặc định `8.0 RPM` cho Gemini Free Tier; `0.0` cho Offline).
- **`rate_limit_hits`:** Số request gặp tín hiệu cạn quota (`HTTP 429`, `HTTP 503` quota, `reply_error` / `visual_search_issue = processing_unavailable`).
- **`cooldown_wait_events` & `total_cooldown_wait_s`:** Số lần bộ `RateLimitPacer` tạm dừng toàn bộ worker để chờ cửa sổ 60s hồi quota (mặc định `65s`, tối đa `3` retries) và tổng thời gian đã ngủ.
- **`recovered_after_retry` & `retry_recovery_rate_pct`:** Số request bị rate limit nhưng phục hồi thành công sau khi chờ hết cooldown.

### 3.4. Nhóm Tài nguyên Docker & Điểm nghẽn Nội bộ (`Resource & Contention`)
- **`idle_rss_mb` & `peak_rss_mb`:** RAM tiến trình/container lúc vừa `/ready` và mức đỉnh trong quá trình chạy tải (đo qua `docker stats --no-stream` hoặc `process_rss_mb()`).
- **`cpu_peak_pct`:** Mức sử dụng CPU đỉnh của container (`docker stats`).
- **`db_pool_errors` & `redis_lock_errors`:** Số lỗi kẹt pool kết nối SQLAlchemy (`QueuePool` / `OperationalError`) và lỗi tranh chấp/mất khóa phiên Redis (`409` / session error).

### 3.5. Ngưỡng đánh giá (`Verdict`)
- **`PASS`:** `success_rate_pct >= 98.0%`, `chat_p95_ms <= 5,000 ms`, `db_pool_errors == 0`, và `peak_rss_mb <= 1,200 MiB`.
- **`WARN`:** `success_rate_pct >= 85.0%` và `db_pool_errors == 0`, nhưng độ trễ vượt SLO hoặc chạm rate limit.
- **`FAIL`:** Dưới ngưỡng `WARN`, gặp lỗi DB pool, hoặc OOM.

---

## 4. Kết quả đo đạc thực tế trên Docker (`1 CPU / 2 GiB RAM`)

### 4.1. Tầng 1 — Offline Concurrency Benchmark (trong Linux Docker, mock AI `120ms`, 0 đốt quota)

Cấu hình container: `--memory=2g --cpus=1`, image build từ source `main` với `Dockerfile` release.

| Stage | CCU | Reqs | Success | Wall (s) | Pure p50 / p95 / p99 (ms) | Chat p50 / p95 (ms) | Visual p50 / p95 (ms) | Pure RPS | Eff RPM | Idle → Peak RSS (MiB) | DB/Redis Err | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| `offline-ccu-5` | 5 | 45 | **100.0%** | 3.725 | 263.19 / 698.63 / 731.33 | 258.70 / 518.11 | 694.88 / 737.91 | 12.08 | 724.79 | 198.80 → 205.96 | 0 / 0 | **PASS** |
| `offline-ccu-15` | 15 | 45 | **100.0%** | 2.320 | 415.46 / 740.50 / 891.11 | 352.78 / 732.49 | 704.06 / 899.96 | 19.39 | 1,163.58 | 205.67 → 210.51 | 0 / 0 | **PASS** |
| `offline-ccu-30` | 30 | 45 | **100.0%** | 1.625 | 546.36 / 927.42 / 933.29 | 522.75 / 811.32 | 921.31 / 933.49 | **27.70** | **1,661.81** | 209.83 → 216.34 | 0 / 0 | **PASS** |

- **Sức chứa hạ tầng ứng dụng (không giới hạn LLM Free Tier):** Ở `30 CCU`, tầng FastAPI + Session + DB/SQLAlchemy đạt `27.70 Pure RPS` (~`1,661.8 RPM`), tương đương suy rộng `5,583,693 turns/tháng` (`~1,861,231 phiên chat/tháng`) với `0` lỗi DB pool hay Redis lock.

---

### 4.2. Tầng 2 — Live Docker Container dùng `.env` thật (`PostgreSQL + Redis + Qdrant + Gemini`)

- **Cấu hình container:** `--memory=2g --cpus=1 --env-file .env`, port `18080:10000`.
- **Readiness (`/api/v1/ready`):** `{"status":"ready","components":{"postgres":true,"redis":true,"qdrant":true}}`
- **Idle container trước tải (`docker stats`):** `187.4 MiB / 2 GiB` (`9.15%` RAM, `1.04%` CPU).

| Thông số đo (`live-paced-ccu-3`, `12` requests, `target-rpm = 8`, `cooldown = 65s`, `max_retries = 3`) | Kết quả thực tế |
| --- | --- |
| **Tổng thời gian đợt chạy (`duration_wall_s`)** | `231.422 s` |
| **Thành công / Fallback / Lỗi** | **12 / 12 (`100.0%`)** · Fallback: `0` · Error: `0` |
| **RateLimit Hits / Phục hồi sau chờ** | `1` hit → **`1 / 1` phục hồi (`100.0%`)** · Cooldown events: `1` · Tổng chờ: **`116.48 s`** |
| **Độ trễ thuần tổng (`p50 / p95 / p99`)** | `15,711.00 ms` / `53,778.95 ms` / `57,030.99 ms` |
| **Độ trễ thuần Chat (`chat_p50 / chat_p95`)** | **`14,062.50 ms` (`14.1s`)** / **`21,679.70 ms` (`21.7s`)** |
| **Độ trễ thuần Visual Search (`visual_p50 / visual_p95`)** | **`54,148.50 ms` (`54.1s`)** / **`57,474.45 ms` (`57.5s`)** |
| **Độ trễ đầu-cuối (`e2e_p95_ms`, gồm cooldown)** | `97,558.55 ms` |
| **Thông lượng (`pure_rps / effective_rpm`)** | `0.10 RPS` / **`3.11 RPM`** |
| **Suy rộng sức chứa Free Tier (120p cao điểm/ngày × 28 ngày)** | `10,453` turns/tháng ≈ **`3,484` phiên chat/tháng** |
| **DB Pool Errors / Redis Lock Errors** | `0` / `0` |
| **RAM Container (`idle_rss_mb → peak_rss_mb`)** | **`187.9 MiB → 338.6 MiB`** (resting sau chạy: `330.2 MiB / 2 GiB`, **`16.12%` RAM**) |
| **CPU Đỉnh (`cpu_peak_pct`)** | **`99.44%`** (trên giới hạn `1 CPU`, xảy ra lúc khởi tạo & visual search) |
| **Verdict** | **`WARN`** (do `Chat p95` & `Visual p95` vượt SLO 5s/25s khi chạy Gemini Free Tier + 1 lần `429`) |

---

### 4.3. Kiểm thử thực tế 2 ảnh sản phẩm thật (`POST /api/v1/products/visual-search`)

Đo trực tiếp trên Docker (`--memory=2g --cpus=1 --env-file .env`, port `18080:10000`) với 2 ảnh thật trong thư mục `benchmark/`, đánh giá cả chất lượng khớp mẫu, luồng thực thi nội bộ và hành vi cold-start vs warm (`0` lần chạm `429`):

| Phép đo | Ảnh | Kích thước | HTTP / Rate Limit | Tổng thời gian | Breakdown xử lý | Kết quả khớp & sản phẩm | RAM container (`docker stats`) |
| --- | --- | ---: | :---: | ---: | --- | --- | ---: |
| **Idle trước tải** | — | — | — | — | Startup nền (`41,985` ảnh / `6,924` SP) | — | `262.4 MiB` (`1.3%` CPU) |
| **Ảnh 1 — Cold-start** | [`2aOboREoaN1i7CPFHmEbephLxLR6RrU98itAgXw0.jpg`](2aOboREoaN1i7CPFHmEbephLxLR6RrU98itAgXw0.jpg) (screenshot Story có chữ phủ) | `338,654` B | `200` / `0` hits | **`90,809.63 ms`** (`90.81 s`) | Chờ/trùng khởi tạo fingerprint tới giới hạn `450MiB` (~`65s`) → `CatalogRetrieval` `3,722.5 ms` → `Reranker` `16,968.7 ms` → `WRITER` `1,247.62 ms` | `exact_match` (`score=1.0`, `cosine=0.8006`, `vlm_rerank`) → **`DAISY17 - Đầm ngắn cúp ngực Solei đen`** (`ID 11402`, `coming_soon`, `420,000đ`, size `S+`) | **`426.7 MiB`** |
| **Ảnh 1 — Warm** | [`2aOboREoaN1i7CPFHmEbephLxLR6RrU98itAgXw0.jpg`](2aOboREoaN1i7CPFHmEbephLxLR6RrU98itAgXw0.jpg) | `338,654` B | `200` / `0` hits | **`21,728.02 ms`** (`21.73 s`) | `CatalogRetrieval` `2,889.0 ms` → `VisualSearch:Reranker` `12,376.1 ms` → `WRITER` `1,724.77 ms` | `exact_match` (`score=1.0`, `vlm_rerank`) → **`DAISY17 - Đầm ngắn cúp ngực Solei đen`** (`ID 11402`) | `425.0 MiB` (`5.45%` CPU) |
| **Ảnh 2 — Warm** | [`a86f84bf-b162-4439-b501-c14da374ba80.jpg`](a86f84bf-b162-4439-b501-c14da374ba80.jpg) (lookbook rõ nét) | `230,966` B | `200` / `0` hits | **`8,771.92 ms`** (`8.77 s`) | `CatalogRetrieval` `2,437.1 ms` → **Bỏ qua VLM Reranker (`0 ms`)** → `WRITER` `2,578.86 ms` | `similar_match` (`score=0.913103`, `catalog_embedding_top1`) → **`GIANA33 - Đầm midi đỏ đính hoa vai`** (`ID 7273`, `available`, `290,000đ`, size `M`) | `426.4 MiB` |

- **Quan sát kỹ thuật từ log thực tế:**
  - **Chi phí khởi tạo ma trận visual:** `CatalogRetrieval:Matrix` nạp `6,924/6,924` sản phẩm (`100.0%` coverage) trong `15.00 s` đẩy RSS từ `371.3 MiB` lên `424.6 MiB`; trong lúc đó `CatalogFingerprint` chạm ngưỡng bảo vệ `450.0 MiB` ở `39,600` ảnh và chủ động kích hoạt `embedding fallback active`.
  - **Độ nhạy cold-start vs warm:** Ảnh 1 mất `90.81 s` ở lượt đầu vì `/api/v1/ready` trả `200` khi nền vẫn đang nạp `CatalogFingerprint` (`82.24 s`), khiến request đầu kích hoạt thêm một lượt đọc cache song song; khi hệ thống đã warm, đúng ảnh chụp màn hình khó đó chỉ mất **`21.73 s`**.
  - **Fast-path embedding (`8.77 s`):** Ảnh sản phẩm rõ nét đạt `cosine >= ngưỡng` (`0.9131`) đi thẳng qua `catalog_embedding_top1`, bỏ qua hoàn toàn bước gọi Gemini VLM Reranker (tiết kiệm `12–17 s` và 1 lượt quota VLM).

---

## 5. Đánh giá tổng hợp & Cấu hình khuyến nghị cho Production

1. **Hạ tầng server & RAM:**
   - **Không dùng gói `512 MiB RAM`** cho Production thật vì khi nạp full fingerprint/visual matrix cho `6,924` sản phẩm (`41,985` ảnh), RSS thực tế đã đạt **`424.6 – 450.0 MiB`** (`docker stats` đo được `426.7 MiB` khi chạy visual search 2 ảnh thật), gần như không còn headroom và rất dễ OOM nếu nhiều user gửi ảnh cùng lúc.
   - **Dùng gói `≥ 2 GiB RAM` (`1–2 CPU`, `1` worker):** Peak RAM chỉ chiếm `~16.1% – 21.3%` (`338.6 – 426.7 MiB`), xử lý ổn định ít nhất tới `30 CCU` ở tầng backend.
2. **Gemini API Tier & Độ trễ:**
   - Nếu giữ **Free Tier**: chỉ chịu được mức chuyển đổi chat nhẹ (`~3.1 RPM` thực tế ở test 3 CCU có cơ chế chờ), giờ cao điểm sẽ gặp chậm (`14–57s`) hoặc chạm `429`.
   - **Khuyến nghị lên Production cho `~44K web sessions/28 ngày`:** Nâng `GEMINI_API_KEY` sang **Paid Tier** để loại bỏ trần RPM/RPD thấp và giảm failover delay.
3. **Cấu hình an toàn đã thêm vào hệ thống (không làm giảm hiệu suất runtime):**
   - `LLM_RATE_LIMIT_COOLDOWN_SECONDS=30.0`: né model vừa gặp `429` trong `30s` (nhanh hơn so với thử lại rồi failover).
   - `LLM_RATE_LIMIT_WAIT_SECONDS=0.0`: mặc định tắt `sleep` ở runtime phục vụ khách thật để không giữ thread trong pool `40` workers của FastAPI/AnyIO.
   - `DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=10`: giữ nguyên mặc định SQLAlchemy, cho phép tăng nhanh qua `.env` nếu sau này nâng giới hạn connection trên Neon/PostgreSQL.

---

## 6. Cách chạy lại Benchmark

- **Tầng 1 — Offline Concurrency (không tốn quota Gemini):**
  ```powershell
  .\.venv\Scripts\python.exe -m app.tasks.run_capacity_benchmark `
    --mode offline `
    --ccu 5,15,30 `
    --requests-per-stage 45 `
    --mock-llm-delay-ms 120
  ```

- **Tầng 2 — Live Paced Benchmark (tự nhịp `--target-rpm` & chờ `65s` khi gặp `429`):**
  ```powershell
  .\.venv\Scripts\python.exe -m app.tasks.run_capacity_benchmark `
    --mode live `
    --base-url http://127.0.0.1:18080 `
    --ccu 3 `
    --total-requests 12 `
    --target-rpm 8 `
    --cooldown-seconds 65 `
    --max-retries 3 `
    --docker-container rentzy-bench-live
  ```
