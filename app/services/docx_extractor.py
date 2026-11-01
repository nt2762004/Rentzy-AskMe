import os
import re
import io
import unicodedata
import hashlib
import uuid
from typing import List, Dict, Any, Optional, Union
import docx
from docx.text.paragraph import Paragraph
from docx.table import Table

from app.schemas.knowledge import DocumentCreate, DocumentMetadata

W_NAMESPACE = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_MAP = {"w": W_NAMESPACE}


class DocxDataExtractor:
    """
    Bộ trích xuất tài liệu Word (.docx) chuyên sâu cho RAG:
    - Nhận diện phân cấp tiêu đề (Title, Heading 1, Heading 2, Heading 3...).
    - Bóc tách toàn vẹn nội dung bảng biểu (Table) và chuyển thành Markdown Table.
    - Xử lý các thẻ chọn Dropdown Chip / Content Control (<w:sdt>) để không bao giờ bị mất dữ liệu.
    - Chuẩn hóa Unicode NFC và trích xuất Metadata bài viết từ văn bản hoặc tên file.
    """

    def __init__(self):
        pass

    @staticmethod
    def extract_element_text(element) -> str:
        """
        Trích xuất toàn bộ text trong một XML element (kể cả trong <w:sdtContent> của Dropdown).
        """
        if element is None:
            return ""
        # Thu thập toàn bộ thẻ <w:t> bên dưới element (python-docx đã đăng ký sẵn namespace 'w:')
        try:
            t_nodes = element.xpath(".//w:t")
            raw_text = "".join(node.text or "" for node in t_nodes)
        except Exception:
            raw_text = getattr(element, "text", "") or ""
        return unicodedata.normalize("NFC", raw_text.strip())

    @classmethod
    def table_to_markdown(cls, table: Table) -> str:
        """
        Chuyển đổi một docx Table thành Markdown Table chuẩn.
        Bảo toàn text trong các ô có chứa Dropdown / Selection Controls.
        """
        if not table.rows:
            return ""

        grid: List[List[str]] = []
        num_cols = len(table.columns)

        for row in table.rows:
            row_data: List[str] = []
            for cell in row.cells:
                # Trích xuất text an toàn từ XML element của ô
                cell_text = cls.extract_element_text(cell._tc)
                # Thay thế dấu gạch đứng '|' bằng '\|' và xuống dòng thành '<br>'
                clean_cell = cell_text.replace("|", "\\|").replace("\r\n", " ").replace("\n", "<br>")
                clean_cell = re.sub(r"\s+", " ", clean_cell).strip()
                row_data.append(clean_cell)
            
            # Khử ô trùng do merge trong python-docx (nếu số lượng ô vượt quá num_cols)
            if len(row_data) > num_cols:
                row_data = row_data[:num_cols]
            grid.append(row_data)

        if not grid:
            return ""

        # Dòng tiêu đề
        header_row = grid[0]
        col_count = len(header_row)
        if col_count == 0:
            return ""

        lines = [
            "| " + " | ".join(header_row) + " |",
            "| " + " | ".join([":---"] * col_count) + " |",
        ]

        # Các dòng dữ liệu
        for row in grid[1:]:
            # Đảm bảo số cột khớp nhau
            padded_row = row + [""] * (col_count - len(row))
            lines.append("| " + " | ".join(padded_row[:col_count]) + " |")

        return "\n".join(lines)

    @classmethod
    def parse_metadata_line(cls, text: str) -> Dict[str, Any]:
        """
        Bóc tách dòng thông tin danh mục nếu có:
        VD: 'Thông tin danh mục: Chủ đề chính: Cho thuê / Hàng nhập mới; Đối tượng áp dụng: Khách hàng thuê đồ nhập mới; Ngày cập nhật / Phiên bản: V.1 - 15.05.2026'
        """
        meta: Dict[str, Any] = {}
        if not text:
            return meta

        # 1. Chủ đề chính (dùng lookahead tránh nuốt sang các trường tiếp theo nếu thiếu dấu chấm phẩy)
        m_topic = re.search(r"Chủ đề chính:\s*(.*?)(?=\s*(?:Đối tượng áp dụng|Ngày cập nhật|Phiên bản|;|$))", text, re.IGNORECASE)
        if m_topic:
            topic_val = m_topic.group(1).strip()
            if topic_val:
                meta["topic"] = topic_val[:100]

        # 2. Đối tượng áp dụng / Sub-topic
        m_sub = re.search(r"Đối tượng áp dụng:\s*(.*?)(?=\s*(?:Ngày cập nhật|Phiên bản|Chủ đề chính|;|$))", text, re.IGNORECASE)
        if m_sub:
            sub_val = m_sub.group(1).strip()
            if sub_val:
                meta["sub_topic"] = sub_val[:100]

        # 3. Ngày cập nhật & Phiên bản
        m_ver = re.search(r"(?:Ngày cập nhật\s*/\s*Phiên bản|Phiên bản|Ngày cập nhật):\s*([^;\n]+)", text, re.IGNORECASE)
        if m_ver:
            ver_text = m_ver.group(1).strip()
            # Tìm ngày dạng DD.MM.YYYY hoặc DD/MM/YYYY
            date_match = re.search(r"(\d{1,2})[./\-](\d{1,2})[./\-](\d{4})", ver_text)
            if date_match:
                day, month, year = date_match.groups()
                meta["updated_at"] = f"{year}-{int(month):02d}-{int(day):02d}"
            # Tìm version V.1, 1.0, etc.
            ver_match = re.search(r"(?:V\.?|v\.?)?\s*(\d+(?:\.\d+)?)", ver_text)
            if ver_match:
                meta["version"] = ver_match.group(1)

        return meta

    @classmethod
    def extract_from_file(
        cls,
        file_path_or_bytes: Union[str, bytes],
        filename: Optional[str] = None,
        default_topic: str = "Chính sách",
        default_approver: str = "Rentzy Business Team",
        default_url: str = "https://rentzy.vn",
    ) -> DocumentCreate:
        """
        Đọc và phân tích file .docx thành đối tượng DocumentCreate sạch kèm cấu trúc Markdown chuẩn.
        """
        if isinstance(file_path_or_bytes, bytes):
            file_stream = io.BytesIO(file_path_or_bytes)
            doc = docx.Document(file_stream)
            doc_name = filename or "Tài liệu Rentzy"
        else:
            if not os.path.exists(file_path_or_bytes):
                raise FileNotFoundError(f"Không tìm thấy file: {file_path_or_bytes}")
            doc = docx.Document(file_path_or_bytes)
            doc_name = filename or os.path.basename(file_path_or_bytes)

        body_elements = doc._body._element

        title: Optional[str] = None
        extracted_metadata: Dict[str, Any] = {}
        content_lines: List[str] = []

        for child in body_elements:
            tag_name = child.tag.split("}")[-1] if "}" in child.tag else child.tag

            if tag_name == "p":
                p = Paragraph(child, doc)
                p_text = cls.extract_element_text(child)
                if not p_text:
                    continue

                style_name = (p.style.name or "").lower()

                # 1. Nhận diện Tiêu đề chính của tài liệu (Title)
                if style_name == "title" or (not title and (style_name.startswith("heading 1") or len(p_text) < 120 and p_text.isupper())):
                    if not title:
                        title = p_text
                        content_lines.append(f"# {p_text}\n")
                        continue

                # 2. Nhận diện dòng 'Thông tin danh mục'
                if "thông tin danh mục:" in p_text.lower():
                    parsed_meta = cls.parse_metadata_line(p_text)
                    extracted_metadata.update(parsed_meta)
                    continue

                # 3. Phân cấp Heading
                if "heading 1" in style_name:
                    content_lines.append(f"\n## {p_text}\n")
                elif "heading 2" in style_name:
                    content_lines.append(f"\n### {p_text}\n")
                elif "heading 3" in style_name:
                    content_lines.append(f"\n#### {p_text}\n")
                elif re.match(r"^(?:Q\d+|Câu\s*hỏi\s*\d+)[\s:]", p_text, re.IGNORECASE):
                    # Dạng câu hỏi FAQ
                    content_lines.append(f"\n### {p_text}\n")
                elif re.match(r"^\d+\.\s+[A-ZÀ-Ỹ]", p_text):
                    # Dạng số đánh mục lớn nếu style là Normal
                    content_lines.append(f"\n## {p_text}\n")
                elif re.match(r"^\d+\.\d+\.\s+", p_text):
                    # Dạng số đánh tiểu mục 2.1, 2.2
                    content_lines.append(f"\n### {p_text}\n")
                else:
                    content_lines.append(p_text)

            elif tag_name == "tbl":
                table = Table(child, doc)
                md_table = cls.table_to_markdown(table)
                if md_table:
                    content_lines.append(f"\n{md_table}\n")

            elif tag_name == "sdt":
                # Block level structured document tag
                sdt_text = cls.extract_element_text(child)
                if sdt_text:
                    content_lines.append(sdt_text)

        # Fallback tiêu đề nếu không có
        if not title:
            # Lấy tên file loại bỏ phần mở rộng và số thứ tự đầu
            clean_name = os.path.splitext(doc_name)[0]
            clean_name = re.sub(r"^\d+[\s\-_.]*", "", clean_name).strip()
            title = clean_name or "Tài liệu quy chế Rentzy"

        full_content = "\n".join(content_lines).strip()

        # Tạo metadata hoàn chỉnh
        topic = extracted_metadata.get("topic") or default_topic
        sub_topic = extracted_metadata.get("sub_topic")
        updated_at = extracted_metadata.get("updated_at") or "2026-10-01"
        version = extracted_metadata.get("version") or "1.0"
        target_audience = extracted_metadata.get("sub_topic") or "Khách hàng Rentzy"

        # Sinh mã Record ID sạch, chuẩn hóa và chống trùng lặp
        # Ưu tiên lấy định danh từ tên file gốc (doc_name) để giữ mã ổn định khi cập nhật nội dung
        base_name = os.path.splitext(doc_name)[0]
        clean_file_name = re.sub(r"^\d+[\s\-_.]*", "", base_name).strip()
        slug_source = clean_file_name if clean_file_name else title

        clean_slug = re.sub(
            r"[^a-zA-Z0-9]+",
            "-",
            unicodedata.normalize("NFKD", slug_source).encode("ascii", "ignore").decode("ascii")
        ).strip("-").upper()

        file_hash = hashlib.md5(doc_name.strip().lower().encode("utf-8")).hexdigest()[:6].upper()

        if clean_slug:
            record_id = f"DOC-{clean_slug[:45]}-{file_hash}"
        else:
            record_id = f"DOC-FILE-{file_hash}"

        metadata = DocumentMetadata(
            record_id=record_id,
            document_title=title,
            topic=topic,
            sub_topic=sub_topic,
            target_audience=target_audience,
            question=None,
            answer=None,
            status="active",
            source_url=default_url,
            effective_date=updated_at,
            updated_at=updated_at,
            approver=default_approver,
            version=version,
            breadcrumb=f"[{title}]",
            content_type="policy_rule",
        )

        return DocumentCreate(
            title=title,
            content=full_content,
            metadata=metadata,
        )


docx_extractor = DocxDataExtractor()
