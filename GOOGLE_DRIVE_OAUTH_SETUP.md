# Kết nối Google Drive cá nhân cho xuất tư vấn

## Chuẩn bị Google Cloud

1. Bật Google Drive API trong cùng project OAuth.
2. Cấu hình OAuth consent screen cho ứng dụng web với các scope `openid`, `email` và `https://www.googleapis.com/auth/drive.file`.
3. Tạo OAuth client loại **Web application**. Redirect URI production phải khớp chính xác: `https://rentzy-askme.onrender.com/api/v1/admin/drive/oauth/callback` (đổi domain nếu Render dùng domain khác).
4. Khi ứng dụng ở chế độ Testing, thêm Gmail A vào danh sách test users. Để kết nối dài hạn, hoàn tất các bước phát hành OAuth theo yêu cầu Google; không dùng Testing làm cấu hình production lâu dài.

## Biến môi trường trên Render

- `ADMIN_PASSWORD`: mật khẩu chung mở khu vực Admin (ít nhất 16 ký tự). Đây không phải mật khẩu tài khoản cá nhân. Cần giữ biến này trên Render.
- `ADMIN_GATE_TTL_SECONDS=600`: thời hạn của bước mở Admin; có thể giữ mặc định.
- `ADMIN_SESSION_IDLE_SECONDS=1800`: phiên Admin độc quyền hết hạn sau 30 phút không có yêu cầu; có thể giữ mặc định.
- `GOOGLE_OAUTH_CLIENT_ID` và `GOOGLE_OAUTH_CLIENT_SECRET`: lấy từ OAuth web client.
- `GOOGLE_OAUTH_REDIRECT_URI`: URI chính xác ở bước 3.
- `GOOGLE_DRIVE_ALLOWED_EMAIL`: Gmail cá nhân A được phép kết nối (có thể khác email đăng nhập Admin A).
- `GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY`: khóa Fernet cố định. Tạo một lần bằng `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`; không đưa vào repo và không thay khi vẫn còn kết nối.
- `CONSULTATION_EXPORT_RETENTION_DAYS=90`: có thể giữ mặc định.

`GOOGLE_DRIVE_FOLDER_ID`, `GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON`, `ADMIN_BOOTSTRAP_EMAIL` và `ADMIN_BOOTSTRAP_PASSWORD` không còn được code mới sử dụng. Xóa khỏi Render sau khi đã kiểm chứng xuất TXT bằng OAuth. Giữ `ADMIN_PASSWORD` cho lớp truy cập đầu tiên. Khóa service account từng lộ cần được xoay vòng/thu hồi trong Google Cloud.

## Chuyển đổi và kiểm tra

1. Triển khai code và các biến mới. Token Admin cũ mất hiệu lực. Người đầu tiên nhập đúng `ADMIN_PASSWORD` sẽ được mở màn tạo tài khoản cá nhân; tài khoản đầu tiên trở thành owner A. Mật khẩu tài khoản cá nhân cần ít nhất 16 ký tự và khác mật khẩu chung.
2. Mỗi lần vào Admin khi chưa có phiên, nhập mật khẩu chung rồi đăng nhập tài khoản cá nhân. Chỉ một phiên Admin có thể hoạt động; người khác phải đợi đăng xuất hoặc phiên hết hạn do không hoạt động. Không dùng nút đăng xuất trình duyệt để ngắt kết nối Gmail.
3. A mở Admin, chọn **Kết nối Google Drive**, đăng nhập đúng Gmail được cho phép và cấp quyền. Backend tạo thư mục `Rentzy - Tu van chatbot` trong My Drive của A. A có thể tạo tài khoản Admin B; B xem được trạng thái Drive nhưng không thể thay đổi kết nối.
4. Gửi thử một phiên chatbot có ảnh trang phục và số điện thoại. Xác nhận TXT xuất hiện trong thư mục của A; hỏi tiếp và xác nhận cùng file được cập nhật.
5. Nếu trước đó có bản ghi `consultation_exports.drive_file_id` do service account tạo, kết nối OAuth lần đầu sẽ bị chặn. Kiểm kê và xử lý/chuyển các file cũ trước; không tự xóa ID hoặc đổi tài khoản để lách chặn vì có thể làm mất dấu file và tạo bản sao.

Khi A đăng xuất khỏi trang Admin, worker vẫn dùng refresh token mã hóa trong PostgreSQL để ghi file vào Gmail A. Khi A ngắt kết nối hoặc Google thu hồi quyền, dữ liệu chờ xuất không bị chuyển sang Gmail B. Dữ liệu liên hệ quá 90 ngày được xóa khỏi PostgreSQL; nếu Drive đang ngắt kết nối, hệ thống chỉ giữ file ID để xóa file sau khi A kết nối lại. Trong khoảng ngắt kết nối, A cần tự quản lý những file đã có trên Drive nếu phải xóa đúng hạn 90 ngày.
