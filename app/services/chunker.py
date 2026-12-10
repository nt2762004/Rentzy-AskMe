import re
import uuid
from typing import List, Dict, Any, Optional, Tuple
from app.schemas.knowledge import DocumentCreate, ChunkMetadata


class HierarchicalChunker:
    """
    Bộ phân đoạn tri thức theo cấu trúc phân cấp hiện đại (Production-Grade RAG):
    1. Nhận diện tiêu đề phân cấp Markdown (#, ##, ###, ####) và định vị Section.
    2. Duy trì Header Stack để sinh Breadcrumb, Section Title, Parent Section và Heading Level.
    3. Tự động nhận diện content_type (summary, policy_rule, faq, table, contact).
    4. Trích xuất key_terms (các số liệu, mốc thời gian, điều kiện trọng yếu).
    5. Thiết lập liên kết chuỗi (chunk_id, total_chunks, prev_chunk_id, next_chunk_id).
    6. Tiêm Breadcrumb Context vào văn bản phục vụ Embedding, giữ nguyên trường content sạch.
    """

    def __init__(self, chunk_size: int = 650, chunk_overlap: int = 80, min_chunk_size: int = 100):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.min_chunk_size = min_chunk_size

    @staticmethod
    def _parse_heading(line: str) -> Optional[Tuple[int, str]]:
        """Xác định xem một dòng có phải là tiêu đề hay không và trả về (level, heading_text)."""
        clean = line.strip()
        m_md = re.match(r"^(#{1,4})\s+(.+)$", clean)
        if m_md:
            level = len(m_md.group(1))
            heading_text = m_md.group(2).strip()
            return level, heading_text
        return None

    @staticmethod
    def _extract_key_terms(text: str) -> List[str]:
        """Trích xuất tự động các từ khóa số liệu, mốc thời gian, điều kiện quan trọng."""
        terms = set()
        # Tìm số liệu kèm đơn vị (VD: 30 phút, 10%/ngày, 500.000đ, 3 ngày, 2 năm)
        num_matches = re.findall(
            r"\b\d+(?:[\.,]\d+)?\s*(?:phút|ngày|giờ|%|đ|vnđ|triệu|k|năm|lần)(?=\s|$|[.,;:+)/])",
            text,
            re.IGNORECASE,
        )
        for nm in num_matches:
            terms.add(nm.lower().strip())

        # Tìm các thuật ngữ nghiệp vụ trọng điểm
        keywords = [
            "bồi thường", "quay video", "chụp hình", "chụp ảnh", "hư hỏng",
            "thiếu đồ", "hàng nhập mới", "quá hạn", "khiếu nại", "shipper",
            "nhận hàng", "hoàn cọc", "đặt cọc", "đổi trả", "giặt hấp",
            "phí ship", "nhà xe", "hỏa tốc", "hoả tốc", "giao nhận tận nơi",
            "gói ưu đãi", "voucher", "sinh nhật", "cccd", "chính chủ",
            "trừ cọc", "thời hạn",
        ]
        text_lower = text.lower()
        for kw in keywords:
            if kw in text_lower:
                terms.add(kw)

        return sorted(list(terms))[:7]

    @staticmethod
    def _detect_content_type(breadcrumb: str, heading: str, content: str) -> str:
        """Tự động phân loại khối nội dung."""
        combined = (breadcrumb + " " + heading).lower()
        if "tóm tắt" in combined:
            return "summary"
        if "faq" in combined or re.match(r"^q\d+:", heading.strip(), re.IGNORECASE) or "câu hỏi thường gặp" in combined:
            return "faq"
        if "| :---" in content or "|:---" in content:
            return "table"
        if "hotline" in content.lower() or "liên hệ" in combined:
            return "contact"
        return "policy_rule"

    @staticmethod
    def _split_table_and_prose_blocks(lines: List[str]) -> List[Tuple[bool, List[str]]]:
        """Separate consecutive Markdown table rows from prose lines so tables stay intact."""
        blocks: List[Tuple[bool, List[str]]] = []
        idx = 0
        while idx < len(lines):
            if (
                idx + 2 < len(lines)
                and lines[idx].startswith("|")
                and ("| :---" in lines[idx + 1] or "|:---" in lines[idx + 1])
            ):
                table_lines = [lines[idx], lines[idx + 1]]
                idx += 2
                while idx < len(lines) and lines[idx].startswith("|"):
                    table_lines.append(lines[idx])
                    idx += 1
                blocks.append((True, table_lines))
                continue

            if not blocks or blocks[-1][0]:
                blocks.append((False, [lines[idx]]))
            else:
                blocks[-1][1].append(lines[idx])
            idx += 1
        return blocks

    def _split_markdown_table(self, table_lines: List[str], max_size: int) -> List[str]:
        table_text = "\n".join(table_lines)
        if len(table_text) <= 1100:
            return [table_text]

        header_lines = [table_lines[0], table_lines[1]]
        sub_chunks: List[str] = []
        cur_rows: List[str] = []
        cur_len = sum(len(l) for l in header_lines)

        for row in table_lines[2:]:
            if cur_len + len(row) + 1 <= max_size and cur_rows:
                cur_rows.append(row)
                cur_len += len(row) + 1
            else:
                if cur_rows:
                    sub_chunks.append("\n".join(header_lines + cur_rows))
                cur_rows = [row]
                cur_len = sum(len(l) for l in header_lines) + len(row)
        if cur_rows:
            sub_chunks.append("\n".join(header_lines + cur_rows))
        return sub_chunks or [table_text]

    def _split_long_text(self, text: str, max_size: int) -> List[str]:
        """Chia nhỏ một đoạn văn dài hoặc bảng biểu mà không làm rách câu / vỡ bảng."""
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        blocks = self._split_table_and_prose_blocks(lines)

        if any(is_table for is_table, _ in blocks):
            sub_chunks: List[str] = []
            for is_table, block_lines in blocks:
                if is_table:
                    sub_chunks.extend(self._split_markdown_table(block_lines, max_size))
                else:
                    block_text = "\n".join(block_lines)
                    if len(block_text) <= max_size:
                        sub_chunks.append(block_text)
                    else:
                        sub_chunks.extend(self._split_prose_lines(block_lines, max_size))
            return sub_chunks or [text]

        return self._split_prose_lines(lines, max_size) or [text]

    def _split_prose_lines(self, paragraphs: List[str], max_size: int) -> List[str]:
        sub_chunks: List[str] = []
        current = ""

        for para in paragraphs:
            if len(current) + len(para) + 1 <= max_size:
                current = (current + "\n" + para) if current else para
            else:
                if current:
                    sub_chunks.append(current.strip())
                if len(para) > max_size:
                    sentences = re.split(r"(?<=[.!?])\s+", para)
                    cur_sent = ""
                    for s in sentences:
                        if len(cur_sent) + len(s) + 1 <= max_size:
                            cur_sent = (cur_sent + " " + s) if cur_sent else s
                        else:
                            if cur_sent:
                                sub_chunks.append(cur_sent.strip())
                            cur_sent = s
                    if cur_sent:
                        sub_chunks.append(cur_sent.strip())
                    current = ""
                else:
                    current = para

        if current:
            sub_chunks.append(current.strip())

        return sub_chunks

    def chunk_document(self, doc_id: str, doc: DocumentCreate) -> List[Dict[str, Any]]:
        """
        Chia một Document thành danh sách các Chunks kèm theo ChunkMetadata.
        Tự động áp dụng Hierarchical Chunking nếu có tiêu đề, hoặc Paragraph Chunking nếu không có.
        """
        if doc.metadata.content_type == "image_asset":
            return self._chunk_image_asset(doc_id, doc)

        text = doc.content.strip()
        lines = text.split("\n")

        has_headings = any(self._parse_heading(l) is not None for l in lines)

        if not has_headings:
            return self._chunk_flat(doc_id, doc)

        return self._chunk_hierarchical(doc_id, doc, lines)

    def _chunk_image_asset(self, doc_id: str, doc: DocumentCreate) -> List[Dict[str, Any]]:
        """Build one index chunk for an image-only document so RAG retrieves the image without detailed prose."""
        doc_title = (doc.title or "Hình ảnh Rentzy").strip()
        raw_lines = [line.strip() for line in (doc.content or "").splitlines() if line.strip() and not line.strip().startswith("#")]
        clean_retrieval = "\n".join(raw_lines).strip() or doc_title
        injected = f"[Bối cảnh: {doc_title}]\n{clean_retrieval}"
        clean_doc_uuid = doc_id.replace("-", "")[:8]
        chunk_id = f"chk_{clean_doc_uuid}_000"
        chunk_meta = ChunkMetadata(
            document_id=doc_id,
            document_title=doc_title,
            chunk_id=chunk_id,
            chunk_index=0,
            total_chunks=1,
            prev_chunk_id=None,
            next_chunk_id=None,
            section_title=doc_title,
            parent_section=None,
            heading_level=1,
            breadcrumb=doc_title,
            content_type="image_asset",
            key_terms=self._extract_key_terms(f"{doc_title} {clean_retrieval}"),
            topic=doc.metadata.topic,
            sub_topic=doc.metadata.sub_topic,
            target_audience=doc.metadata.target_audience,
            status=doc.metadata.status,
            version=doc.metadata.version,
            effective_date=doc.metadata.effective_date,
            updated_at=doc.metadata.updated_at,
            approver=doc.metadata.approver,
            source_url=doc.metadata.source_url,
            record_id=doc.metadata.record_id,
            question=doc.metadata.question,
            answer=doc.metadata.answer,
        )
        return [{
            "point_id": str(uuid.uuid4()),
            "chunk_id": chunk_id,
            "chunk_index": 0,
            "content": injected,
            "clean_content": clean_retrieval,
            "metadata": chunk_meta,
        }]

    def _chunk_hierarchical(self, doc_id: str, doc: DocumentCreate, lines: List[str]) -> List[Dict[str, Any]]:
        """Phân đoạn phân cấp theo Header Stack."""
        doc_title = doc.title or "Tài liệu Rentzy"
        # Lưu các tuple (level, heading_text)
        header_stack: List[Tuple[int, str]] = [(1, doc_title)]

        sections: List[Dict[str, Any]] = []
        current_section_lines: List[str] = []
        current_heading = doc_title
        current_level = 1
        current_parent: Optional[str] = None
        current_breadcrumb = doc_title

        for raw_line in lines:
            parsed = self._parse_heading(raw_line)
            if parsed:
                if current_section_lines:
                    content_str = "\n".join(current_section_lines).strip()
                    if content_str:
                        sections.append({
                            "heading": current_heading,
                            "level": current_level,
                            "parent": current_parent,
                            "breadcrumb": current_breadcrumb,
                            "content": content_str,
                        })
                    current_section_lines = []

                lvl, heading_txt = parsed
                current_level = lvl
                current_heading = heading_txt

                # Cập nhật Header Stack theo level
                if lvl == 1:
                    header_stack = [(1, heading_txt)]
                    current_parent = None
                else:
                    # Cắt các mục cùng cấp hoặc cấp sâu hơn
                    header_stack = [h for h in header_stack if h[0] < lvl]
                    current_parent = header_stack[-1][1] if header_stack else None
                    header_stack.append((lvl, heading_txt))

                current_breadcrumb = " > ".join(h[1] for h in header_stack)
            else:
                if raw_line.strip():
                    current_section_lines.append(raw_line.strip())

        # Đóng section cuối cùng
        if current_section_lines:
            content_str = "\n".join(current_section_lines).strip()
            if content_str:
                sections.append({
                    "heading": current_heading,
                    "level": current_level,
                    "parent": current_parent,
                    "breadcrumb": current_breadcrumb,
                    "content": content_str,
                })

        # Bước 1: Tạo danh sách các phần thô
        raw_chunks: List[Dict[str, Any]] = []

        for sec in sections:
            sec_breadcrumb = sec["breadcrumb"]
            sec_heading = sec["heading"]
            sec_parent = sec["parent"]
            sec_level = sec["level"]
            sec_content = sec["content"]

            if len(sec_content) > self.chunk_size:
                sub_parts = self._split_long_text(sec_content, max_size=self.chunk_size)
            else:
                sub_parts = [sec_content]

            c_type = self._detect_content_type(sec_breadcrumb, sec_heading, sec_content)

            for part in sub_parts:
                if not part.strip():
                    continue

                raw_chunks.append({
                    "content": part.strip(),
                    "breadcrumb": sec_breadcrumb,
                    "section_title": sec_heading,
                    "parent_section": sec_parent,
                    "heading_level": sec_level,
                    "content_type": c_type,
                    "key_terms": self._extract_key_terms(part),
                })

        total_chunks = len(raw_chunks)
        chunks: List[Dict[str, Any]] = []

        # Bước 2: Đánh ID chuỗi liên kết liền kề và tạo ChunkMetadata hoàn chỉnh
        clean_doc_uuid = doc_id.replace("-", "")[:8]

        for idx, rc in enumerate(raw_chunks):
            chunk_id = f"chk_{clean_doc_uuid}_{idx:03d}"
            prev_chunk_id = f"chk_{clean_doc_uuid}_{idx-1:03d}" if idx > 0 else None
            next_chunk_id = f"chk_{clean_doc_uuid}_{idx+1:03d}" if idx < total_chunks - 1 else None

            # Nội dung đưa vào vector search có tiêm context bối cảnh
            injected_content = f"[Bối cảnh: {rc['breadcrumb']}]\n{rc['content']}"

            chunk_meta = ChunkMetadata(
                document_id=doc_id,
                document_title=doc.title,
                chunk_id=chunk_id,
                chunk_index=idx,
                total_chunks=total_chunks,
                prev_chunk_id=prev_chunk_id,
                next_chunk_id=next_chunk_id,
                section_title=rc["section_title"],
                parent_section=rc["parent_section"],
                heading_level=rc["heading_level"],
                breadcrumb=rc["breadcrumb"],
                content_type=rc["content_type"],
                key_terms=rc["key_terms"],
                topic=doc.metadata.topic,
                sub_topic=doc.metadata.sub_topic,
                target_audience=doc.metadata.target_audience,
                status=doc.metadata.status,
                version=doc.metadata.version,
                effective_date=doc.metadata.effective_date,
                updated_at=doc.metadata.updated_at,
                approver=doc.metadata.approver,
                source_url=doc.metadata.source_url,
                record_id=doc.metadata.record_id,
                question=doc.metadata.question,
                answer=doc.metadata.answer,
            )

            chunks.append({
                "point_id": str(uuid.uuid4()),
                "chunk_id": chunk_id,
                "chunk_index": idx,
                "content": injected_content,
                "clean_content": rc["content"],
                "metadata": chunk_meta,
            })

        return chunks

    def _chunk_flat(self, doc_id: str, doc: DocumentCreate) -> List[Dict[str, Any]]:
        """Paragraph Chunking truyền thống cho tài liệu phẳng."""
        text = doc.content
        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]

        raw_parts = []
        current_chunk = ""

        for para in paragraphs:
            if len(current_chunk) + len(para) <= self.chunk_size:
                current_chunk += ("\n\n" if current_chunk else "") + para
            else:
                if current_chunk:
                    raw_parts.append(current_chunk)
                current_chunk = para
        if current_chunk:
            raw_parts.append(current_chunk)

        total_chunks = len(raw_parts)
        chunks = []
        clean_doc_uuid = doc_id.replace("-", "")[:8]

        for idx, part in enumerate(raw_parts):
            chunk_id = f"chk_{clean_doc_uuid}_{idx:03d}"
            prev_chunk_id = f"chk_{clean_doc_uuid}_{idx-1:03d}" if idx > 0 else None
            next_chunk_id = f"chk_{clean_doc_uuid}_{idx+1:03d}" if idx < total_chunks - 1 else None

            chunk_meta = ChunkMetadata(
                document_id=doc_id,
                document_title=doc.title,
                chunk_id=chunk_id,
                chunk_index=idx,
                total_chunks=total_chunks,
                prev_chunk_id=prev_chunk_id,
                next_chunk_id=next_chunk_id,
                section_title=doc.title,
                parent_section=None,
                heading_level=1,
                breadcrumb=doc.metadata.breadcrumb or f"[{doc.title}]",
                content_type="policy_rule",
                key_terms=self._extract_key_terms(part),
                topic=doc.metadata.topic,
                sub_topic=doc.metadata.sub_topic,
                target_audience=doc.metadata.target_audience,
                status=doc.metadata.status,
                version=doc.metadata.version,
                effective_date=doc.metadata.effective_date,
                updated_at=doc.metadata.updated_at,
                approver=doc.metadata.approver,
                source_url=doc.metadata.source_url,
                record_id=doc.metadata.record_id,
                question=doc.metadata.question,
                answer=doc.metadata.answer,
            )

            chunks.append({
                "point_id": str(uuid.uuid4()),
                "chunk_id": chunk_id,
                "chunk_index": idx,
                "content": part,
                "clean_content": part,
                "metadata": chunk_meta,
            })

        return chunks


# Alias TextChunker sang HierarchicalChunker để đảm bảo tương thích ngược 100%
TextChunker = HierarchicalChunker
text_chunker = HierarchicalChunker()
hierarchical_chunker = text_chunker


def infer_stored_chunk_metadata(content: str) -> Dict[str, str]:
    """Recover section metadata from the context line saved with older chunks.

    Flat chunks have no context line, so their type cannot be determined here.
    """
    first_line, _, body = content.partition("\n")
    match = re.fullmatch(r"\[Bối cảnh:\s*(.+?)\]", first_line.strip(), re.IGNORECASE)
    if not match:
        return {}
    breadcrumb = match.group(1).strip()
    section_title = breadcrumb.split(" > ")[-1]
    return {
        "breadcrumb": breadcrumb,
        "section_title": section_title,
        "content_type": text_chunker._detect_content_type(breadcrumb, section_title, body),
    }
