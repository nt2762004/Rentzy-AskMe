# Rentzy chatbot

Rentzy chatbot gồm giao diện chat, API FastAPI và giao diện Admin. Chatbot hỗ trợ hỏi chính sách, tìm trang phục bằng ảnh, hỏi tiếp về sản phẩm và ghi nhận yêu cầu để nhân viên tư vấn.

## Tài liệu

| Tài liệu | Nội dung |
| --- | --- |
| [Chức năng chatbot](docs/CHATBOT_FEATURES.md) | Danh sách ngắn gọn các chức năng chính |
| [API và hướng dẫn tích hợp](docs/API_REFERENCE.md) | Xác thực, request/response, mã lỗi, API khách hàng, quản trị và dịch vụ ngoài |
| [OpenAPI](docs/openapi.json) | Snapshot schema để tra cứu bằng công cụ hỗ trợ OpenAPI |
| [Thiết lập Google Drive production](docs/GOOGLE_DRIVE_PRODUCTION_SETUP.txt) | Cấu hình OAuth và tài khoản nhận file tư vấn |

Tài liệu API mô tả các endpoint và cách tích hợp chatbot. Bản đóng gói Docker và hướng dẫn triển khai nằm trên nhánh `release`.

## Chạy phát triển

1. Tạo môi trường Python và cài `requirements.txt`.
2. Tạo `.env` từ `.env.example`; cấu hình database, Redis, Qdrant, Gemini và mật khẩu Admin. Không đưa secret vào Git.
3. Chuẩn bị tài liệu knowledge và dữ liệu catalog phù hợp với model/chiều embedding đã cấu hình.
4. Chạy `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`.

Các địa chỉ mặc định:

- Website: `http://127.0.0.1:8000/`.
- Admin: `http://127.0.0.1:8000/admin`.
- Swagger: `/docs`; ReDoc: `/redoc`; schema: `/api/v1/openapi.json`. Ba địa chỉ tài liệu này được tắt khi `ENVIRONMENT=production`.
- Kiểm tra tiến trình: `/api/v1/health`; trạng thái các dịch vụ: `/api/v1/ready`.

`docker-compose.yml` trên `main` hiện phục vụ PostgreSQL/Redis cho phát triển. Không dùng lẫn với Compose đóng gói app trên `release`.

## Kiểm tra

```sh
python -m pytest -q -p no:cacheprovider
```

Profile mặc định tách database test, chặn Redis thật trước khi import ứng dụng và chặn kết nối ngoài ở unit test. Test trình duyệt cần Chrome, Chromium hoặc Edge headless.

Test Redis thật dùng Docker đang chạy và image `redis:7-alpine` có sẵn. Mỗi test tạo container riêng và xóa sau khi chạy; không dùng Redis ứng dụng. Chạy trong PowerShell:

```powershell
docker pull redis:7-alpine
$env:RENTZY_TEST_LIVE_INFRA = '1'
try {
    python -m pytest -q tests/test_session_redis_integration.py -m integration -p no:cacheprovider
} finally {
    Remove-Item Env:RENTZY_TEST_LIVE_INFRA -ErrorAction SilentlyContinue
}
```

Chỉ bật profile live cho lần chạy integration đã chọn. Không đặt `RENTZY_TEST_LIVE_INFRA=1` thường trực trong `.env` hoặc môi trường phát triển.
