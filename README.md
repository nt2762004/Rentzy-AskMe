# Rentzy chatbot

Core chatbot FastAPI, đóng gói bằng Docker trên nhánh `release`.

Xem [dịch vụ và cấu hình triển khai](docs/DOCKER_RELEASE.md) để chuẩn bị server, PostgreSQL, Redis, Qdrant, Gemini và các tích hợp tùy chọn.

Rentzy cấp tài khoản/gói production, secret và dữ liệu. Source bao gồm Docker/Compose cùng `.env.example`; môi trường demo hiện dùng Free Tier.

## Tài liệu bàn giao

| Tài liệu | Nội dung |
| --- | --- |
| [Chức năng chatbot](docs/CHATBOT_FEATURES.md) | Danh sách ngắn gọn các chức năng chính |
| [Chi tiết API](docs/API_REFERENCE.md) | Xác thực, request/response, mã lỗi, ví dụ gọi và API ngoài |
| [OpenAPI](docs/openapi.json) | Snapshot schema xuất từ mã nguồn nhánh `release`, có chú thích xác thực runtime |
| [Triển khai Docker](docs/DOCKER_RELEASE.md) | Dịch vụ, cấu hình, dữ liệu và cách khởi chạy bản đóng gói |

Tài liệu chức năng/API đi kèm source bàn giao. Docker image chứa ứng dụng và giao diện; tra cứu bộ tài liệu trong repository khi tích hợp và vận hành.
