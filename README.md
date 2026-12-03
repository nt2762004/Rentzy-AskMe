# Rentzy chatbot

Core chatbot FastAPI, đóng gói bằng Docker trên nhánh `release`.

Xem [dịch vụ và cấu hình triển khai](docs/DOCKER_RELEASE.md) để chuẩn bị server, PostgreSQL, Redis, Qdrant, Gemini và các tích hợp tùy chọn.

Rentzy cấp tài khoản/gói production, secret và dữ liệu. Source bao gồm Docker/Compose cùng `.env.example`; môi trường demo hiện dùng Free Tier.

## Tài liệu bàn giao

| Tài liệu | Nội dung |
| --- | --- |
| [Chức năng chatbot](docs/CHATBOT_FEATURES.md) | Từng chức năng, luồng hội thoại, nguồn dữ liệu, điều kiện và giới hạn |
| [Chi tiết API](docs/API_REFERENCE.md) | Xác thực, request/response, mã lỗi, ví dụ gọi và API ngoài |
| [OpenAPI](docs/openapi.json) | Snapshot schema xuất từ mã nguồn nhánh `release`, có chú thích xác thực runtime |
| [Triển khai Docker](docs/DOCKER_RELEASE.md) | Dịch vụ, cấu hình, dữ liệu và cách khởi chạy bản đóng gói |

Các tài liệu chức năng/API mô tả mã runtime hiện có trên `release`. Các sửa lỗi khóa phiên, chống ghi đè, giữ bản nháp khi gián đoạn và readiness định kỳ đang ở working tree `main`, chưa có trong bản release này; xem mục khác biệt trong hai tài liệu trước khi tích hợp. Bộ tài liệu nằm trong source bàn giao, không được Dockerfile hiện tại đưa vào image runtime.
