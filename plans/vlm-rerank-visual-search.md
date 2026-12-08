# Kế hoạch cải thiện logic VLM Rerank và quyết định kết quả tìm kiếm bằng hình ảnh

## 1. Bối cảnh và vấn đề hiện tại

Qua rà soát luồng xử lý tìm kiếm trang phục bằng hình ảnh hiện tại ([products.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/api/v1/products.py), [nodes.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/nodes.py), [visual_catalog_pipeline.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/visual_catalog_pipeline.py), [vision.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/vision.py), [reranker.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/reranker.py), [catalog_visual_retrieval.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/catalog_visual_retrieval.py), [catalog_fingerprint.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/catalog_fingerprint.py)), hệ thống đang có các điểm nghẽn sau làm kết quả trả về thiếu chính xác hoặc thiếu lựa chọn:

1. **VLM Reranker bị bỏ qua ở phần lớn truy vấn:**
   - Trong [vision.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/vision.py#L194-L286) và [config.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/core/config.py#L86-L96), khi `CATALOG_RETRIEVAL_VLM_AMBIGUOUS_ONLY = True`, `visual_product_reranker.rerank_products` chỉ được gọi khi `top_score >= 0.60` **và** `margin = top_score - runner_up <= 0.03` (`CATALOG_RETRIEVAL_AMBIGUOUS_MARGIN`).
   - Mọi trường hợp có `top_score >= 0.60` và `margin > 0.03` (ví dụ `0.65` vs `0.61`) đều bỏ qua VLM, tự động chốt top-1 embedding làm `similar_match` (hoặc `exact_match` nếu `top_score >= 0.92` và `margin >= 0.06`).
   - Việc bỏ qua VLM cũng làm mất bước kiểm tra `is_clothing_image` trên các ảnh không phải trang phục nếu embedding tình cờ đạt `>= 0.60`.

2. **Chỉ trả 1 thẻ sản phẩm cho `similar_match`:**
   - Trong [vision.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/vision.py#L294-L300), dù `exact = False` (`visual_result_type = "similar_match"`), kết quả trả về luôn là `products = [product]` (1 thẻ duy nhất) và không có thêm thẻ tương tự để khách đối chiếu.
   - `vision.py` chỉ gửi `candidates[:5]` vào reranker trong khi `CATALOG_RETRIEVAL_TOP_K = 10` và `reranker.py` hỗ trợ nạp tối đa 6 ảnh ứng viên.

3. **Rơi ngưỡng sau VLM vẫn quay về điểm embedding thô & không có ngưỡng sàn cho gợi ý:**
   - Nếu VLM chạy và chấm `top1.rerank_score < 0.60` (tức VLM đánh giá ứng viên không khớp), `vision.py` rơi xuống nhánh `no_confident_match` và đẩy lại `candidates[:4]` theo thứ tự/điểm embedding ban đầu vào `recommendation_products`, không loại bỏ các ứng viên vừa bị VLM chấm thấp hoặc `major_mismatch`.
   - Khi `candidates` dưới `0.60`, `vision.py` cũng đẩy thẳng `candidates[:4]` vào `recommendation_products` không có ngưỡng sàn tối thiểu (điểm rất thấp vẫn hiển thị).

4. **Fingerprint perceptual match yếu vẫn gán `confidence = 1.0`:**
   - Trong [vision.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/vision.py#L131-L147) và [catalog_fingerprint.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/catalog_fingerprint.py#L510-L523), các match không trùng byte gốc (`exact_bytes = False`, `distance <= 12`) vẫn nhận `confidence = 1.0` (hiển thị `100% tương đồng` trên widget) mà không cần VLM xác minh lại.

5. **Thiếu đồng bộ tín hiệu ở API / Pipeline:**
   - [products.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/api/v1/products.py#L239-L244) chưa truyền `is_fashion_image` vào `initial_evidence` cho `reply_writer`.
   - `constraints` (`size`, `min_price`, `max_price`, `color`, `category`) trích từ tin nhắn kèm ảnh chưa được áp dụng khi đã có kết quả visual/embedding.
   - `CatalogVisualRetrievalService.search(..., allow_partial=False)` trả `[]` im lặng khi `coverage < 0.95` mà không gắn `visual_search_issue = "retrieval_unavailable"`.
   - Ngưỡng trong `config.py` (`0.60 / 0.92 / 0.06 / 0.03 / 0.90`) chưa được hiệu chuẩn trên tập benchmark có nhãn end-to-end.

---

## 2. Mục tiêu và nguyên tắc

- **Chính xác có kiểm chứng:** Không kết luận `exact_match` hoặc `similar_match` chỉ từ một khoảng cách cosine trung bình/thấp mà thiếu xác minh trực quan từ VLM (trừ trường hợp fingerprint trùng byte hoặc perceptual match rất chặt).
- **Trải nghiệm hữu ích khi tương đồng một phần:** Khi chưa chắc chắn `exact_match`, trả danh sách top `3–4` mẫu tương tự đã được VLM xếp hạng để khách dễ chọn, thay vì chỉ 1 thẻ có nguy cơ lệch.
- **Giữ nguyên cơ chế hạ cấp an toàn (graceful degradation):** Khi VLM lỗi, timeout hoặc không tải được ảnh ứng viên (`visual_evidence_loaded = False`), không được phép thăng hạng thành `exact_match` hay `similar_match` — giữ đúng contract `verification_unavailable` + `recommendation_products` đã có.
- **Tổng quát và cấu hình được:** Không hard-code theo sản phẩm/thương hiệu; mọi ngưỡng và chế độ VLM phải điều khiển được qua `Settings` (`.env`) để bật/tắt hoặc roll back nhanh.

---

## 3. Thiết kế logic VLM Rerank đề xuất

### 3.1. Tầng 1 — Catalog Fingerprint Gate (`vision.py` & `catalog_fingerprint.py`)

- **Giữ fast-path không gọi VLM** chỉ khi:
  - `fingerprint_match.exact_bytes == True` (trùng SHA-256 ảnh catalog), **hoặc**
  - `fingerprint_strong_match == True` (`distance <= CATALOG_FINGERPRINT_EXACT_DISTANCE` và `matched_regions >= CATALOG_FINGERPRINT_EXACT_MIN_REGIONS` với margin rõ rệt).
- **Perceptual match mức trung bình** (`not exact_bytes` và `not fingerprint_strong_match`, ví dụ `distance` trong `(4, 12]`):
  - Không gán `confidence = 1.0` và không chốt thẳng kết quả.
  - Chuyển thành **ứng viên ưu tiên** (gắn `fingerprint_image_url` và `catalog_recall_distance`) để đưa cùng các ứng viên embedding vào VLM Reranker xác minh trực quan.

### 3.2. Tầng 2 — Điều kiện kích hoạt VLM Reranker (`vision.py` & `config.py`)

Thay cho rule chỉ kích hoạt khi `margin <= 0.03`:

1. **Chế độ VLM Rerank cấu hình được (`CATALOG_RETRIEVAL_VLM_MODE`):**
   - `ambiguous_only`: giữ hành vi cũ để fallback khi cần tiết kiệm quota.
   - `verify_all_above_min` (khuyến nghị mặc định mới): mọi truy vấn có ứng viên đạt ngưỡng gọi rerank (`top_score >= CATALOG_RETRIEVAL_RERANK_MIN_SCORE`, ví dụ `0.55`–`0.60`, hoặc có ứng viên fingerprint trung bình) đều gọi VLM để kiểm tra `is_clothing_image` và xếp hạng lại.
   - Cho phép tuỳ chọn `auto_exact` không cần VLM **chỉ khi** đã hiệu chuẩn ngưỡng cao (`top_score >= CATALOG_RETRIEVAL_EXACT_SCORE` và `margin >= CATALOG_RETRIEVAL_EXACT_MARGIN`, ví dụ `>= 0.94` sau khi benchmark xác nhận precision).
2. **Số lượng ứng viên gửi vào VLM:**
   - Tăng từ `5` lên `6` ứng viên (`CATALOG_RETRIEVAL_VLM_CANDIDATES = 6`, khớp với pool tải ảnh song song trong `reranker.py`).
   - Gộp deduplicate giữa ứng viên fingerprint trung bình (nếu có) và top ứng viên từ `catalog_visual_retrieval_service.search(..., top_k=10)`.

### 3.3. Tầng 3 — Phân loại kết quả sau khi VLM trả `status == "verified"` (`vision.py` & `reranker.py`)

1. **Kiểm tra ảnh thời trang:**
   - Nếu `is_clothing_image is False`: trả `visual_result_type = "no_confident_match"`, `is_fashion_image = False`, `products = []`, `recommendation_products = []`.

2. **Nhánh `exact_match`:**
   - Điều kiện bắt buộc đồng thời:
     - `top1["is_exact_design_match"] is True`
     - `top1["match_level"] == "exact"`
     - `top1["major_mismatch"] is False`
     - `top1["visual_evidence_loaded"] is True`
     - `top1["rerank_score"] >= settings.CATALOG_RETRIEVAL_VLM_EXACT_MIN_SCORE` (ví dụ `0.90`)
   - Kết quả: `visual_result_type = "exact_match"`, `products = [top1]` (và có thể kèm `recommendation_products` trống hoặc giữ sạch giao diện chỉ 1 mẫu đúng).

3. **Nhánh `similar_match` (trả nhiều thẻ để lựa chọn):**
   - Áp dụng khi chưa đạt `exact_match` nhưng `top1["rerank_score"] >= settings.CATALOG_RETRIEVAL_MIN_SCORE` (ví dụ `0.60`).
   - Lọc tập ứng viên đã rerank:
     - Giữ các item có `rerank_score >= settings.CATALOG_RETRIEVAL_SIMILAR_CARD_MIN_SCORE` (ví dụ `0.55`–`0.60`).
     - Không đưa item có `rerank_score < 0.45` vào danh sách `products`.
     - Sắp xếp giảm dần theo `rerank_score` (ưu tiên `major_mismatch == False` lên trước nếu điểm sát nhau).
   - Giới hạn trả tối đa `limit` (tối đa `4` thẻ) trong `products` với `match_type = "catalog_visual_match"`.
   - Giao diện widget (`rentzy-widget.js`) đã hỗ trợ carousel cho `data.products` với badge `% tương đồng` nên tương thích sẵn khi trả nhiều thẻ.

4. **Nhánh `no_confident_match` (sau VLM):**
   - Xảy ra khi `top1["rerank_score"] < settings.CATALOG_RETRIEVAL_MIN_SCORE` (ví dụ `< 0.60`).
   - Xây dựng `recommendation_products` từ **kết quả đã qua VLM** (thay vì rơi ngược lại danh sách embedding thô như hiện tại):
     - Chỉ giữ các item có `rerank_score >= settings.CATALOG_RETRIEVAL_RECOMMENDATION_MIN_SCORE` (ví dụ `0.40`) hoặc `original_cosine_score >= settings.CATALOG_RETRIEVAL_RECOMMENDATION_EMBEDDING_MIN_SCORE` nếu chưa được VLM chấm, đồng thời loại bỏ item bị VLM chấm rất thấp (`rerank_score < 0.30`).
     - Gắn `recommendation_reason` phản ánh đúng tính chất tham khảo (tránh lộ chuỗi prompt nội bộ).

5. **Nhánh VLM lỗi / không khả dụng (`rerank_status != "verified"` hoặc exception):**
   - Giữ nguyên cơ chế hiện tại ở `_build_scored_recommendations`: trả `visual_result_type = "no_confident_match"`, `visual_search_issue = "verification_unavailable"`, và chỉ giữ `candidates` đạt `CATALOG_RETRIEVAL_MIN_SCORE` trong `recommendation_products`.

### 3.4. Tầng 4 — Các đồng bộ cần thiết xung quanh VLM Rerank

1. **Truyền `is_fashion_image` vào `reply_writer`:**
   - Trong [app/api/v1/products.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/api/v1/products.py#L239-L244), thêm `"is_fashion_image": agent_output.get("is_fashion_image")` vào `initial_evidence` để `reply_writer` phản hồi đúng khi người dùng gửi ảnh không phải trang phục.
2. **Xử lý `constraints` từ tin nhắn đi kèm (`size`, `min_price`, `max_price`):**
   - Sau khi hydrate `available_sizes` và thông tin catalog ở [visual_catalog_pipeline.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/visual_catalog_pipeline.py), áp dụng lọc/sắp xếp ưu tiên theo `constraints` cho nhóm `similar_match` và `recommendation_products`.
   - Với `exact_match`, không ẩn mẫu đúng ảnh nếu khách hỏi kèm size/giá, nhưng chuyển thông tin mismatch (nếu có) vào evidence để `reply_writer` trả lời trung thực.
3. **Đồng bộ trạng thái `catalog_visual_retrieval` & số ảnh/sản phẩm:**
   - Phân biệt rõ khi ma trận chưa `ready` (`coverage < CATALOG_RETRIEVAL_MIN_COVERAGE`): báo `retrieval_unavailable` hoặc cho phép cấu hình `CATALOG_RETRIEVAL_ALLOW_PARTIAL` có log cảnh báo thay vì trả `[]` im lặng.
   - Đánh giá nâng `CATALOG_RETRIEVAL_IMAGES_PER_PRODUCT` từ `1` lên `2–3` ảnh/sản phẩm (kiểm tra giới hạn RAM trước khi áp dụng production).
4. **Thống nhất luồng unified vs legacy:**
   - Đảm bảo hành vi trong [nodes.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/nodes.py#L763-L928) (fallback khi `ENABLE_UNIFIED_VISUAL_TOOL=False`) dùng cùng helper phân loại `exact_match` / `similar_match` / `no_confident_match` từ `vision.py` và `visual_catalog_pipeline.py`.

---

## 4. Phạm vi file dự kiến thay đổi (xác nhận lại trước khi code)

- [app/core/config.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/core/config.py) & [.env.example](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/.env.example): thêm cấu hình chế độ VLM, số ứng viên rerank, ngưỡng `similar_match` nhiều thẻ và ngưỡng sàn `recommendation_products`.
- [app/agents/product/vision.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/vision.py): điều kiện kích hoạt VLM, xử lý perceptual match yếu, trả đa thẻ cho `similar_match`, lọc kết quả sau VLM cho `no_confident_match`.
- [app/services/reranker.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/reranker.py): chuẩn hóa ràng buộc đầu ra, log lý do bị loại/hạ hạng và đảm bảo đồng nhất với cấu hình ngưỡng mới.
- [app/services/visual_catalog_pipeline.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/visual_catalog_pipeline.py) & [app/agents/product/nodes.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/agents/product/nodes.py): giữ tối đa `limit` thẻ `similar_match`, áp dụng `constraints`, thống nhất evidence `is_fashion_image`.
- [app/api/v1/products.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/api/v1/products.py): truyền `is_fashion_image` (và trạng thái ràng buộc nếu có) vào `initial_evidence`.
- [app/services/catalog_visual_retrieval.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/services/catalog_visual_retrieval.py): xử lý tường minh khi ma trận chưa sẵn sàng (`ready=False`).
- Các file test: [tests/test_visual_reranker.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/tests/test_visual_reranker.py), [app/test_visual_search_degradation.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/app/test_visual_search_degradation.py), [tests/test_visual_output_format.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/tests/test_visual_output_format.py), [tests/test_catalog_fingerprint.py](file:///C:/Users/nguye/OneDrive/Desktop/Rentzy/tests/test_catalog_fingerprint.py).

---

## 5. Lộ trình triển khai đề xuất

- **Bước 1 — Hoàn thiện Gate & Multi-card VLM Rerank (`vision.py`, `reranker.py`, `config.py`):**
  - Mở rộng điều kiện gọi VLM từ `ambiguous_only` sang `verify_all_above_min`.
  - Hạ perceptual fingerprint yếu xuống ứng viên ưu tiên cho VLM thay vì tự gán `1.0`.
  - Hỗ trợ trả 1–4 thẻ cho `similar_match` và dùng điểm VLM để lọc `recommendation_products` khi `no_confident_match`.
- **Bước 2 — Đồng bộ Pipeline, Constraints & Reply Evidence (`visual_catalog_pipeline.py`, `nodes.py`, `products.py`):**
  - Truyền `is_fashion_image` vào `initial_evidence`.
  - Áp dụng `constraints` (`size`, `min_price`, `max_price`) lên thẻ kết quả/gợi ý và xử lý tường minh khi ma trận chưa sẵn sàng.
- **Bước 3 — Hiệu chuẩn ngưỡng bằng Benchmark (`visual_benchmark.py`, `gemini_benchmark_retriever.py`):**
  - Bổ sung bộ test/eval end-to-end có nhãn (ảnh catalog gốc, ảnh chụp thực tế/crop/selfie, ảnh ngoài catalog và ảnh phi thời trang).
  - Đo Top-1 accuracy, Top-4 recall, Exact precision, tỷ lệ từ chối ảnh phi thời trang và latency p50/p95 để chốt ngưỡng tối ưu.

---

## 6. Kiểm thử và tiêu chí nghiệm thu

### 6.1. Unit & Integration Tests (mock LLM/network)
- Trường hợp embedding `top_score = 0.68`, `runner_up = 0.62` (`margin = 0.06 > 0.03`): **vẫn gọi VLM**; nếu VLM xác nhận 3 mẫu tương đồng `>= 0.60` thì trả cả 3 thẻ trong `products` (`visual_result_type = "similar_match"`).
- Trường hợp ảnh phi thời trang có embedding `>= 0.60`: VLM trả `is_clothing_image = false` → kết quả bắt buộc là `no_confident_match`, `is_fashion_image = False`, không trả thẻ sản phẩm, `initial_evidence` ở API có `is_fashion_image = False`.
- Trường hợp VLM chấm tất cả ứng viên `< 0.60` (hoặc `major_mismatch` điểm `< 0.30`): không trả mẫu bị đánh rớt trong `products`, và `recommendation_products` không chứa mẫu điểm rác.
- Trường hợp perceptual match yếu (`distance = 8..12`): không được gán `confidence = 1.0` hay `exact_match` khi chưa qua VLM.
- Trường hợp VLM timeout/lỗi (`unavailable` / `unusable`): giữ nguyên cơ chế `verification_unavailable` + `recommendation_products` từ điểm embedding hợp lệ (các test trong `app/test_visual_search_degradation.py` tiếp tục pass 100%).

### 6.2. Tiêu chí nghiệm thu & Rollback
- Toàn bộ unit test visual search đạt 100%.
- Trên tập benchmark thực tế: giảm rõ rệt false-positive `exact_match` / `similar_match` sai mẫu, tăng Top-4 recall cho ảnh ngoài đời thực mà latency p95 vẫn nằm trong ngưỡng chấp nhận được.
- Có thể rollback tức thời qua biến môi trường (`CATALOG_RETRIEVAL_VLM_MODE=ambiguous_only`) mà không cần sửa code.
