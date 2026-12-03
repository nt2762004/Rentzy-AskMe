# Chức năng Rentzy chatbot

Chatbot phục vụ khách tìm hiểu dịch vụ Rentzy, tìm trang phục và yêu cầu nhân viên tư vấn. Nội dung bên dưới mô tả mã runtime trên nhánh `release` ngày 03/12/2026. Các cải tiến phiên và readiness trong working tree `main` được tách riêng ở mục 8 vì chưa được áp dụng vào release.

Các giá trị cấu hình được ghi là mặc định trong `app/core/config.py`. Giá trị trong môi trường triển khai có thể khác. [API_REFERENCE.md](API_REFERENCE.md) mô tả giao tiếp giữa website, Admin và backend.

## 1. Danh mục chức năng

| Chức năng | Khách hoặc Admin thực hiện | Kết quả và giới hạn |
| --- | --- | --- |
| Chat tự nhiên | Hỏi thông tin, tìm đồ, hỏi giá/size, yêu cầu hỗ trợ | Backend phân loại và phối hợp các agent; trả một phản hồi cho lượt hỏi |
| Giới thiệu và chính sách | Hỏi Rentzy, cọc, hoàn cọc, giao nhận, giá dịch vụ, hội viên | Câu hỏi chính sách dùng knowledge được nạp; dữ kiện sản phẩm cụ thể lấy từ catalog |
| Tìm đồ bằng chữ | Nêu mẫu, thương hiệu hoặc tiêu chí trang phục | Tra catalog Rentzy và trả các sản phẩm có dữ liệu đối chiếu |
| Tìm đồ bằng ảnh | Gửi ảnh kèm yêu cầu nếu có | Đối chiếu ảnh với catalog; phân biệt kết quả nhận diện và sản phẩm tham khảo |
| Hỏi tiếp về sản phẩm | “Mẫu thứ hai giá bao nhiêu?”, “size mẫu đó?” | Dựa vào nhóm sản phẩm đã hiển thị và sự kiện hỏi trước; hỏi lại khi tham chiếu chưa rõ |
| Hotline và showroom | Chọn nút nhanh hoặc hỏi trong chat | Trả thông tin chính thức và thao tác gọi/mở địa chỉ khi có |
| Yêu cầu tư vấn | Đồng ý để nhân viên hỗ trợ, cung cấp liên hệ | Ghi nhận nhu cầu cùng thông tin liên hệ và nội dung trao đổi |
| Đổi thông tin liên hệ | Yêu cầu đổi số trong chat và xác nhận | Backend cập nhật hồ sơ và chỉ mục số điện thoại trong phiên |
| Đặt thuê và đăng ký gói | Hỏi cách đặt, muốn giữ đồ hoặc mua membership | Ghi nhận để nhân viên tư vấn; chưa tạo booking, giữ tồn kho hoặc kích hoạt gói tự động |
| Hỗ trợ đơn hàng | Nêu yêu cầu hỗ trợ hoặc sự cố | Hướng dẫn và chuyển nhu cầu sang nhân viên; chưa có API tra trạng thái đơn hàng trong chatbot |
| Lưu và mở lại hội thoại | Khách quay lại bằng cùng session/token trên trình duyệt | Tải lịch sử tin nhắn còn trong kho phiên; không khôi phục bằng cách chỉ nhập số điện thoại |
| Quản trị knowledge | Admin tải Word, nạp JSON, sửa, tìm kiếm, bật/tắt hoặc xóa tài liệu | Đồng bộ dữ liệu PostgreSQL và Qdrant; có trạng thái dọn vector chờ xử lý |
| Đồng bộ catalog và thương hiệu | Admin khởi chạy tác vụ sync | Cập nhật brand registry, fingerprint hoặc embedding phục vụ tìm ảnh |
| Đánh giá tìm ảnh | Admin tạo bộ case và chạy benchmark | Xem tiến độ, kết quả và metrics của từng lần chạy |
| Xuất tư vấn Drive | Admin liên kết Google Drive | Worker tạo/cập nhật file văn bản khi đã có yêu cầu tư vấn đủ điều kiện |
| Meta | Cấu hình và bật kênh tùy chọn | Nhận webhook text/quick reply/postback có chữ ký; không phải toàn bộ luồng upload ảnh của website |
| Theo dõi vận hành | Kiểm tra health, readiness, metrics và log | Phân biệt tiến trình còn sống với các dịch vụ đã sẵn sàng |

## 2. Cách xử lý một lượt hội thoại

1. Website tạo phiên bằng API và giữ cả `session_id` lẫn token. Backend kiểm tra token trước khi xử lý yêu cầu của phiên.
2. Backend đọc phiên để xử lý hội thoại và lưu các cập nhật. Release hiện chưa có khóa bao trùm lượt xử lý và kiểm tra revision/generation để bảo vệ các yêu cầu ghi đồng thời.
3. Với tin nhắn chữ, backend xử lý trạng thái liên hệ/hành động đang chờ trước, sau đó phân loại và chia các yêu cầu có thể tách rõ trong cùng câu.
4. Các agent cung cấp bằng chứng về catalog, chính sách hoặc hành động đã thực hiện. Bộ viết phản hồi tổng hợp thành một câu trả lời cho lượt hỏi.
5. Backend lưu lịch sử và ngữ cảnh sản phẩm. Nếu phiên đã yêu cầu tư vấn và có liên hệ, nội dung được đưa vào outbox xuất tư vấn.

Các nhóm ý định cấp cao là `overview`, `product`, `booking`, `support` và `fallback`. Không dùng mô tả cũ “14 intent” trong một số chú thích schema để suy ra 14 API hoặc 14 chức năng độc lập.

Ví dụ “Mẫu thứ hai giá bao nhiêu và có size gì?” được xử lý như các yêu cầu dữ kiện liên quan cùng sản phẩm. Bộ lập kế hoạch giới hạn tối đa bốn tác vụ trong một lượt. Khi một phần không có dữ liệu hoặc dịch vụ lỗi, phản hồi cần phân biệt phần đã xác nhận và phần chưa xác nhận.

Nguồn triển khai: `app/graph/dialogue_graph.py`, `app/services/turn_orchestrator.py`, `app/services/reply_writer.py`, `app/core/intents.py`.

## 3. Giới thiệu và trả lời chính sách

Knowledge phục vụ các câu hỏi như đặt cọc, hoàn cọc, giá dịch vụ, nhận/trả đồ, hàng nhập mới từ hãng và quyền lợi hội viên. Admin nạp tài liệu, backend tách chunk theo cấu trúc và tìm kiếm bằng embedding trong Qdrant.

Thông tin chính sách phụ thuộc tài liệu đã được phê duyệt và nạp vào hệ thống. Câu hỏi giá hoặc size của một mẫu cụ thể dùng dữ liệu catalog; không lấy giá sản phẩm từ một đoạn chính sách chung. Nếu chưa có bằng chứng phù hợp, chatbot không được coi câu trả lời suy đoán là dữ kiện đã xác nhận và có thể đề nghị tư vấn.

Hotline, showroom và các thao tác UI có handler backend riêng. Cấu hình chúng nằm trong các module contact/action, không phải một API để khách tự đặt lại hotline hay địa chỉ.

Nguồn triển khai: `app/core/intents.py`, `app/services/search.py`, `app/services/ingestion.py`, `app/agents/overview/`, `app/agents/support/`.

## 4. Tìm và hỏi về sản phẩm

### Tìm bằng chữ

Khách có thể nêu thương hiệu, tên/mã mẫu hoặc tiêu chí như màu, size và khoảng giá. Backend truy vấn catalog Rentzy và chuẩn hóa kết quả để hiển thị, gồm tên, ảnh, giá, size và liên kết chi tiết khi có.

Khi hỏi giá/size của sản phẩm đã được xác định, backend có thể đọc lại API chi tiết để trả dữ kiện hiện tại. Danh sách size trong catalog không phải cam kết giữ hàng hoặc bảo đảm còn hàng theo một ngày thuê cụ thể.

### Tìm bằng ảnh

Ảnh upload tối đa 5 MiB, định dạng website nhận là JPEG, PNG hoặc WebP. Backend kiểm tra nội dung ảnh bằng Pillow; ảnh rỗng, vượt kích thước byte hoặc không xử lý được bị từ chối. Ảnh được xử lý trong bộ nhớ ở endpoint tìm ảnh, không được lưu thành file upload gốc trong luồng này. Tích hợp Lens dự phòng có thể gửi ảnh ra dịch vụ ngoài.

Các thành phần phục vụ tìm ảnh gồm fingerprint, embedding catalog, ma trận NumPy, kiểm tra thị giác và Google Lens dự phòng tùy cờ cấu hình, cache và trạng thái dịch vụ. Không mặc định mọi request đều gọi tất cả các thành phần này.

| Trạng thái | Cách hiểu trên giao diện |
| --- | --- |
| `exact_match` | Backend có bằng chứng đối chiếu để xác định kết quả khớp |
| `similar_match` | Có mẫu tương tự được đối chiếu trong catalog |
| `no_confident_match` | Chưa xác định được mẫu đủ tin cậy; `products` phải rỗng |
| `visual_result_type=null` kèm `visual_search_issue` | Dịch vụ xử lý, truy hồi hoặc xác minh ảnh chưa khả dụng; không đồng nghĩa catalog không có mẫu |

`recommendation_products` là nhóm tham khảo riêng, không phải bằng chứng đã nhận diện đúng ảnh. Điểm tương đồng là tín hiệu xếp hạng, không phải xác suất chắc chắn hoặc cam kết tồn kho.

### Hỏi tiếp và mở lại hội thoại

Session giữ các nhóm đã hiển thị, thứ tự mẫu, sự kiện tham chiếu và thông tin đã hỏi. Những câu như “mẫu trước”, “mẫu thứ hai” hoặc “hai mẫu vừa xem” được giải theo ngữ cảnh này. Khi có nhiều khả năng, chatbot cần yêu cầu khách chọn rõ thay vì tự lấy mẫu đầu tiên.

API lịch sử hiện trả danh sách tin nhắn. Metadata nhóm sản phẩm vẫn phục vụ backend khi hỏi tiếp, nhưng response lịch sử không có trường thẻ sản phẩm riêng cho từng tin nhắn và không trả lại ảnh upload gốc. Không coi F5 là bảo đảm phục hồi đầy đủ các thẻ/ảnh đã hiển thị.

Nguồn triển khai: `app/services/rentzy_catalog.py`, `app/services/catalog_fingerprint.py`, `app/services/catalog_visual_retrieval.py`, `app/services/product_context.py`, `app/api/v1/products.py`.

## 5. Liên hệ và chuyển tư vấn

### Điều kiện ghi nhận

Chatbot không yêu cầu số điện thoại chỉ để hỏi chính sách hoặc tìm đồ. Backend quản lý lời mời tư vấn và hành động đang chờ; API gửi liên hệ chỉ chấp nhận khi phiên có yêu cầu tư vấn hoặc luồng quan tâm từ kết quả ảnh đủ điều kiện.

Khách có thể gửi số qua form hoặc cung cấp trong hội thoại ở bước thu thập phù hợp. Backend chuẩn hóa số điện thoại Việt Nam về 10 chữ số bắt đầu bằng `0`; tên và email là thông tin bổ sung. Nội dung hồ sơ gửi tùy ý trong request chat thông thường không thay thế hồ sơ backend đang quản lý.

Trạng thái “đã xác minh” trong các lớp identity/action thể hiện dữ liệu đã đi qua kiểm tra và bước xác nhận của hội thoại. Hệ thống hiện không có OTP chứng minh quyền sở hữu số điện thoại và không có đăng nhập tài khoản khách hàng.

### Thay đổi thông tin

Nếu phiên đã có liên hệ, gửi một số khác trực tiếp qua form bị từ chối bằng 409. Khách cần dùng luồng đổi số trong chat, cung cấp giá trị mới và đồng ý bước xác nhận. Backend cập nhật hồ sơ, phiên bản hồ sơ và chỉ mục điện thoại; không được lấy số đang liên kết với một phiên khác.

### Xuất nội dung tư vấn

Yêu cầu đủ điều kiện được ghi vào outbox PostgreSQL trước khi báo tiếp nhận liên hệ. Worker xuất tư vấn kiểm tra khoảng mỗi 10 giây; các cập nhật thông thường có khoảng chờ 20 giây trước lần xuất. Khi reset phiên có tư vấn, backend ghi snapshot cuối trước khi xóa phiên.

Nếu Drive đã liên kết, worker tạo hoặc cập nhật file `.txt` cho phiên trong thư mục `Rentzy - Tu van chatbot` của tài khoản đã kết nối. Drive chưa sẵn sàng thì yêu cầu có thể tiếp tục chờ trong outbox; việc tiếp nhận liên hệ không có nghĩa file Drive đã được tạo ngay.

Retention mặc định là 90 ngày, do `CONSULTATION_EXPORT_RETENTION_DAYS` điều khiển. Mốc liên hệ được tính theo lịch làm việc: mặc định 8 giờ làm việc, 09:00–21:00 từ thứ Hai đến thứ Sáu, múi giờ `Asia/Ho_Chi_Minh`. Đây là thông tin để phản hồi cho khách; chatbot không tự phân công hay bảo đảm nhân viên đã gọi.

Google Drive cần OAuth Web client, redirect URI, Fernet key và Admin liên kết tài khoản. Kết nối hiện theo mô hình một tài khoản chính; chưa có API công khai để ngắt liên kết hoặc tự đổi tài khoản đã liên kết.

Nguồn triển khai: `app/services/customer_identity.py`, `app/services/contact_capture.py`, `app/services/action_workflow.py`, `app/services/consultation_export.py`, `app/services/consultation_sla.py`, `app/services/drive_oauth.py`.

## 6. Các nghiệp vụ chưa tự thực hiện

- **Đặt thuê/giữ mẫu/đặt lịch thử:** chatbot ghi nhận mục đích và đề nghị nhân viên hỗ trợ; chưa tạo mã booking hoặc khóa tồn kho.
- **Đăng ký membership:** chatbot tư vấn hoặc ghi nhận yêu cầu; chưa thanh toán hoặc kích hoạt quyền lợi.
- **Tra đơn hàng, hoàn tiền, xử lý khiếu nại:** chatbot hướng dẫn và chuyển nhu cầu; chưa có tích hợp tra đơn/ghi thay đổi đơn/hoàn tiền.
- **Thanh toán và chuyển tiền:** chưa có API thanh toán trong dự án.

Tên agent hoặc intent `booking` không đồng nghĩa đã có API tạo giao dịch. Dấu hiệu triển khai là `chat_feature_status=not_available` ở bằng chứng booking và không có endpoint đặt đơn/thanh toán trong danh mục API.

## 7. Quản trị và dữ liệu

Admin đăng nhập bằng mật khẩu chung do môi trường cấp, nhận token riêng cho mỗi phiên đăng nhập. TTL tối đa mặc định là 7 ngày; thời gian không hoạt động mặc định 30 phút. Các endpoint knowledge, sync, benchmark và trạng thái/kết nối Drive yêu cầu token Admin.

Knowledge hỗ trợ upload một hoặc nhiều `.docx`, nạp JSON, tìm chunk theo metadata, xem tài liệu/chunk, cập nhật và xóa. Word được xử lý theo heading, bảng và metadata phân cấp. Nạp nhiều file có thể hoàn thành một phần; khi hết quota embedding, API trả danh sách đã thành công, lỗi và chưa xử lý để Admin tiếp tục sau.

Endpoint seed Excel phụ thuộc file `docs/Rentzy_AskMe_AI_Training_Data.xlsx` được cấp riêng. File này không mặc nhiên có trong source bàn giao.

Brand sync, fingerprint sync và visual embedding sync là những tác vụ khác nhau. Response `accepted=true` chỉ xác nhận nhận tác vụ nền; Admin phải theo dõi endpoint status và lỗi trước khi kết luận dữ liệu đã đồng bộ xong. Khóa sync và cache ở một số dịch vụ vẫn theo tiến trình; bảo vệ phiên mới không đồng nghĩa toàn bộ tác vụ Admin đã hỗ trợ scale nhiều instance.

Benchmark cho phép tạo/sửa case, seed ảnh catalog và chạy retriever `fingerprint` hoặc `gemini`. Gemini benchmark có thể phát sinh chi phí và sử dụng quota. Các case và metrics phục vụ đánh giá bộ ảnh đã chọn, không phải SLA độ chính xác cho mọi ảnh khách gửi.

## 8. Phiên và các cải tiến chưa áp dụng

Release hiện kiểm tra capability token, lưu session trong Redis và chặn fallback sang bộ nhớ riêng khi đọc/ghi Redis lỗi ở production. Cập nhật phiên vẫn theo cách đọc rồi ghi toàn bộ hash; chưa có khóa lượt xử lý và kiểm tra revision/generation. Hai request cùng phiên có thể ghi đè nhau.

Widget release khôi phục lịch sử bằng session/token lưu trong trình duyệt, nhưng hiện có nhánh tạo phiên mới khi tải lịch sử thất bại, kể cả lỗi tạm thời. Không dựa vào khả năng giữ nguyên phiên/bản nháp hoặc lựa chọn bắt đầu mới của bản sửa trên `main` khi tích hợp release hiện tại.

**Bảng sau mô tả hành vi của bộ sửa ở working tree `main`; không dùng làm hợp đồng của release hiện tại:**

| Tình huống | Backend và widget xử lý |
| --- | --- |
| Hai request ghi cùng phiên | Request sau nhận `409 session_busy` trước khi gọi LLM hoặc ghi outbox; nội dung nhập được giữ để gửi lại |
| Request xử lý lâu | Khóa Redis TTL 60 giây được gia hạn mỗi 15 giây |
| Tiến trình chết | Khóa không còn được gia hạn và tự hết hạn |
| Snapshot cũ hoặc mất quyền giữ khóa | Từ chối ghi bằng `session_conflict`; kiểm tra revision, generation và trạng thái tồn tại của phiên |
| Redis không truy cập được | Trả `503 session_store_unavailable`; production không chuyển sang bộ nhớ riêng của một worker |
| Tải lịch sử lỗi mạng/timeout/5xx/JSON lỗi | Giữ thông tin phiên, lịch sử đang hiển thị và bản nháp; cho thử tải lại |
| Token thiếu/sai/hết hạn | Trả `401 session_invalid`; widget giữ nội dung và hiện nút bắt đầu cuộc trò chuyện mới |
| Khách chọn bắt đầu mới nhưng API thất bại | Tiếp tục giữ thông tin và nội dung cũ; chỉ thay sau khi tạo phiên mới thành công |
| Mất kết nối sau khi đã gửi | Kết quả có thể chưa xác định; không tự phát lại request ghi |

Ở release, session data được đặt lại TTL khi lưu, mặc định 24 giờ. Token chat có TTL riêng từ lúc cấp, cũng mặc định 24 giờ; không suy ra token tự gia hạn theo mọi tin nhắn. Trình duyệt lưu session/token trong localStorage và không tra lại lịch sử bằng số điện thoại.

PII được chuẩn hóa/che trong các đường chuẩn bị nội dung cho LLM; tên, liên hệ và hội thoại vẫn có thể được lưu phục vụ tư vấn trong Redis/PostgreSQL/Drive theo chức năng. Đây không phải tuyên bố rằng hệ thống không lưu dữ liệu khách. Ảnh có thể được xử lý bởi Gemini hoặc Lens dự phòng; cần xét luồng dịch vụ ngoài khi triển khai thực tế.

Release có transaction ở một số thao tác như đổi số/reset, nhưng lưu session thông thường vẫn dùng `HSET` và `EXPIRE` riêng. Không có giao dịch nguyên tử chung cho Redis, PostgreSQL và Google Drive, cũng không có khóa idempotency công khai để đảm bảo một request chỉ tạo side effect đúng một lần khi kết nối HTTP bị mất.

## 9. Tích hợp tùy chọn và vận hành

Meta mặc định tắt. Khi bật cần đủ `META_VERIFY_TOKEN`, `META_APP_SECRET`, `META_PAGE_ACCESS_TOKEN`. Backend xác minh challenge và HMAC raw body; nhận text/quick reply/postback rồi xử lý nền theo sender. Không tự suy ra có upload ảnh, nhận mọi loại event hay chống trùng webhook đầy đủ từ scaffold này.

`/api/v1/health` kiểm tra ứng dụng đang trả lời. `/api/v1/ready` của release trả các cờ khởi tạo PostgreSQL, Redis và Qdrant; không probe định kỳ và không tự phản ánh các lần mất kết nối/phục hồi về sau. Release chưa có `checked_at` hoặc cơ chế snapshot hết hạn sau 30 giây. Health/readiness cũng không xác nhận Gemini, Drive, Lens hoặc cache catalog đã sẵn sàng.

Metrics có tại `/metrics` và `/api/v1/metrics`; gateway cần giới hạn truy cập vì các endpoint này không yêu cầu token trong code. Log/metrics giúp theo dõi lỗi phiên, công cụ, thời gian xử lý và readiness; không đưa token hoặc liên hệ thật vào nhãn metrics.

Khi chuyển các bản sửa từ `main` sang `release`, cập nhật đồng thời mô tả phiên/readiness trong bộ tài liệu và `docs/DOCKER_RELEASE.md`. Không chạy worker backend cũ và mới song song khi dựa vào cơ chế khóa/revision mới. Đánh giá scale toàn hệ thống riêng với việc kiểm thử khóa phiên giữa hai tiến trình; Docker release hiện giữ một worker.
