<!-- CODEGRAPH_START -->
## CodeGraph

In repositories indexed by CodeGraph (a `.codegraph/` directory exists at the repo root), reach for it BEFORE grep/find or reading files when you need to understand or locate code:

- **MCP tool** (when available): `codegraph_explore` answers most code questions in one call — the relevant symbols' verbatim source plus the call paths between them, including dynamic-dispatch hops grep can't follow. Name a file or symbol in the query to read its current line-numbered source. If it's listed but deferred, load it by name via tool search.
- **Shell** (always works): `codegraph explore "<symbol names or question>"` prints the same output.

If there is no `.codegraph/` directory, skip CodeGraph entirely — indexing is the user's decision.
<!-- CODEGRAPH_END -->

## Git Commit & Push

- Tuyệt đối KHÔNG tự ý thực hiện `git commit` hoặc `git push`.
- Chỉ được commit và push khi người dùng (USER) trực tiếp yêu cầu hoặc cho phép.

## Quy trình phát triển tính năng mới (New Feature Workflow)

- Trước khi bắt tay vào code bất kỳ tính năng mới nào, BẮT BUỘC phải lập kế hoạch chi tiết (Implementation Plan), trình bày rõ:
  - Mục tiêu tính năng.
  - Các file dự kiến tạo mới hoặc chỉnh sửa.
  - Các bước thực hiện cụ thể.
  - Phương án kiểm thử.
- Phải CHỜ người dùng xem xét, chỉnh sửa hoặc bổ sung (nếu có), và chỉ được tiến hành thực hiện sau khi người dùng XÁC NHẬN chấp thuận kế hoạch.

## Nguyên tắc giải quyết vấn đề tổng quát (Generalized Solution Rule)

- Khi phát triển tính năng hoặc sửa lỗi, BẮT BUỘC phải giải quyết ở mức TỔNG QUÁT (General Case), mang tính hệ thống lâu dài.
- Tuyệt đối KHÔNG làm đối phó, KHÔNG hard-code hoặc ép logic cố định cho một trường hợp, thương hiệu hay dữ liệu cụ thể (No Ad-hoc / No Hardcoding).
