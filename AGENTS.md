# Quy tắc làm việc với coding agent trong dự án Rentzy

Các quy tắc này áp dụng cho mọi công việc trong repository này và các thư mục con.

## Git

- Không tự ý tạo commit, amend commit, push hoặc force-push bất kỳ thay đổi nào.
- Chỉ thực hiện từng thao tác Git nêu trên khi người dùng đã cho phép rõ ràng cho thao tác đó. Yêu cầu sửa code, chạy test hoặc hoàn thành một tính năng không đồng nghĩa với cho phép commit hay push.

## Phát triển tính năng và sửa lỗi tính năng

- Trước khi viết hoặc sửa code để phát triển tính năng mới hay sửa lỗi tính năng, phải phân tích yêu cầu và mã nguồn liên quan, rồi trình bày kế hoạch thực hiện, phạm vi thay đổi và cách kiểm tra cho người dùng.
- Chờ người dùng chấp nhận kế hoạch rõ ràng rồi mới thực hiện thay đổi code. Nếu phạm vi hoặc hướng giải quyết thay đổi đáng kể, trình bày kế hoạch cập nhật và chờ chấp nhận lại.
- Trong khi chờ chấp nhận, chỉ thực hiện các bước đọc, kiểm tra và phân tích không làm thay đổi code.

Quy tắc về kế hoạch không cản trở các yêu cầu chỉ đọc hoặc các thao tác cấu hình, môi trường và tài liệu không thuộc phát triển tính năng hay sửa lỗi tính năng. Quy tắc Git vẫn áp dụng cho mọi thay đổi.

<!-- CODEGRAPH_START -->
## CodeGraph

In repositories indexed by CodeGraph (a `.codegraph/` directory exists at the repo root), reach for it BEFORE grep/find or reading files when you need to understand or locate code:

- **MCP tool** (when available): `codegraph_explore` answers most code questions in one call — the relevant symbols' verbatim source plus the call paths between them, including dynamic-dispatch hops grep can't follow. Name a file or symbol in the query to read its current line-numbered source. If it's listed but deferred, load it by name via tool search.
- **Shell** (always works): `codegraph explore "<symbol names or question>"` prints the same output.

If there is no `.codegraph/` directory, skip CodeGraph entirely — indexing is the user's decision.
<!-- CODEGRAPH_END -->

<!-- CODEBASE_MEMORY_START -->
## Codebase Memory kết hợp CodeGraph

- CodeGraph vẫn là bước đầu tiên khi cần tìm hoặc hiểu mã nguồn. Dùng Codebase Memory bổ sung khi cần kiến trúc tổng thể, truy vấn quan hệ bằng Cypher, kiểm tra phạm vi chỉ mục hoặc đọc/lưu quyết định kiến trúc; không truy vấn lặp lại cùng dữ liệu nếu CodeGraph đã đủ.
- MCP server `codebase_memory` được cấu hình trong `.codex/config.toml`; project trong chỉ mục là `Rentzy`. Khi bắt đầu tác vụ cần bối cảnh kiến trúc, đọc `manage_adr` với `project="Rentzy", mode="get"` và kiểm tra `index_status` trước khi dựa vào dữ liệu đã lưu.
- Trước thay đổi lớn, dùng `get_architecture`, `search_graph`, `trace_path` hoặc `query_graph` theo nhu cầu. Kiểm tra `check_index_coverage` nếu kết quả thiếu; cạnh không xuất hiện trong đồ thị chưa đủ để kết luận không có phụ thuộc. Đọc trực tiếp phần mã chưa được chỉ mục hoặc đang lỗi thời khi cần.
- Sau thay đổi mã nguồn đã được người dùng chấp nhận, kiểm tra độ mới của chỉ mục. `auto_watch` đang bật nhưng chỉ hoạt động khi có phiên MCP sở hữu watcher; CLI một lần không duy trì watcher. Khi cần, chạy lại `index_repository` cho đúng đường dẫn repository, `name="Rentzy", mode="full"`. Chế độ `fast` đã bỏ qua thư mục giao diện `static/` trong lần kiểm tra ban đầu, nên không dùng nó để kết luận về toàn bộ dự án.
- Chỉ lưu quyết định đã xác nhận vào ADR, kèm lý do, đường dẫn bằng chứng và cách kiểm tra. Không lưu suy đoán như sự thật, thông tin bí mật hoặc dữ liệu cá nhân. ADR và đồ thị không thay thế kiểm thử hay quy tắc chờ duyệt kế hoạch ở trên.
- Bản cài cục bộ: `tools/codebase-memory-mcp/bin/codebase-memory-mcp.exe` (v0.12.1). Cache: `C:/Users/nguye/AppData/Local/codebase-memory-mcp/cache`. Hai công cụ dùng chỉ mục riêng; đây là quy trình phối hợp, không đồng bộ hoặc hợp nhất hai cơ sở dữ liệu.
- Nếu MCP chưa xuất hiện, mở lại phiên Codex. Có thể dùng CLI PowerShell trong lúc chờ:

  ```powershell
  $env:CBM_CACHE_DIR = 'C:\Users\nguye\AppData\Local\codebase-memory-mcp\cache'
  & .\tools\codebase-memory-mcp\bin\codebase-memory-mcp.exe cli index_status --project Rentzy
  & .\tools\codebase-memory-mcp\bin\codebase-memory-mcp.exe cli index_repository --repo-path (Get-Location).Path --name Rentzy --mode full
  ```

- Trên Windows, công cụ yêu cầu cache riêng có quyền phù hợp. Nếu sandbox từ chối truy cập cache hoặc daemon, xin quyền chạy lệnh cần thiết; không nới quyền cache để vượt kiểm tra của công cụ. Nếu di chuyển repository hoặc đổi tài khoản, cập nhật đường dẫn executable/cache trong cấu hình MCP.

Nguồn và bản phát hành: https://github.com/DeusData/codebase-memory-mcp/releases/tag/v0.12.1
<!-- CODEBASE_MEMORY_END -->
