import io
import logging
from typing import List, Optional, Tuple, Union
from PIL import Image
from google import genai
from google.genai import types

from app.core.config import settings

logger = logging.getLogger(__name__)


def validate_and_process_image(
    image_bytes: bytes,
    max_dimension: int = 1024,
    max_kb: int = 350,
) -> Tuple[bytes, str]:
    """
    Xác thực và chuẩn hóa hình ảnh đầu vào:
    - Kiểm tra cấu trúc file (chặn file rác/corrupted bytes).
    - Tự động nén/thu nhỏ (max 1024px, JPEG quality 82) để tối ưu băng thông và giảm latency suy luận của Gemini Vision từ 100s xuống 3-6s.
    """
    if not image_bytes:
        raise ValueError("Dữ liệu ảnh trống (0 bytes).")

    # 1. Kiểm tra tính toàn vẹn (integrity) của file ảnh
    try:
        with Image.open(io.BytesIO(image_bytes)) as test_img:
            test_img.verify()
    except Exception as exc:
        raise ValueError(f"Dữ liệu ảnh không hợp lệ hoặc bị hỏng: {exc}")

    # 2. Mở lại ảnh để chuẩn hóa
    with Image.open(io.BytesIO(image_bytes)) as img:
        raw_format = (img.format or "").upper()
        if raw_format not in ["JPEG", "JPG", "PNG", "WEBP"]:
            raise ValueError(
                f"Định dạng ảnh '{raw_format}' không được hỗ trợ. "
                "Hệ thống chỉ hỗ trợ JPEG, PNG hoặc WEBP."
            )

        w, h = img.size
        # Nếu ảnh đã là JPEG, kích thước nhỏ và dung lượng nhẹ thì giữ nguyên
        if raw_format in ["JPEG", "JPG"] and max(w, h) <= max_dimension and len(image_bytes) <= max_kb * 1024:
            return image_bytes, "image/jpeg"

        # Nếu là PNG/WEBP hoặc ảnh quá lớn/nặng: Resize và convert sang JPEG tối ưu cho Vision LLM
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        elif img.mode != "RGB":
            img = img.convert("RGB")

        if max(w, h) > max_dimension:
            scale = max_dimension / max(w, h)
            new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
            img = img.resize(new_size, Image.Resampling.LANCZOS)

        out_buf = io.BytesIO()
        img.save(out_buf, format="JPEG", quality=82, optimize=True)
        compressed = out_buf.getvalue()
        return compressed, "image/jpeg"


class EmbeddingService:
    def __init__(self, model_name: str = None, api_key: str = None):
        self.model_name = model_name or settings.EMBEDDING_MODEL_NAME
        self.api_key = api_key or settings.GEMINI_API_KEY
        self._client = None

    @property
    def client(self) -> genai.Client:
        if self._client is None:
            key = (self.api_key or settings.GEMINI_API_KEY or "").strip()
            if not key:
                raise ValueError("Chưa cấu hình GEMINI_API_KEY trong file .env")
            self._client = genai.Client(api_key=key)
        return self._client

    def generate_embedding(self, text: str) -> List[float]:
        """Tạo vector embedding cho 1 đoạn văn bản bằng Google GenAI SDK."""
        if not text or not text.strip():
            raise ValueError("Đoạn văn bản cần tạo embedding không được để trống.")

        response = self.client.models.embed_content(
            model=self.model_name,
            contents=text,
        )
        return response.embeddings[0].values

    def generate_embeddings_batch(self, texts: List[str]) -> List[List[float]]:
        """Tạo vector embedding cho danh sách các đoạn văn bản theo batch."""
        if not texts:
            return []

        # Google GenAI yêu cầu truyền list các Content để nhận về N embeddings riêng biệt
        contents = [types.Content(parts=[types.Part.from_text(text=t)]) for t in texts]
        response = self.client.models.embed_content(
            model=self.model_name,
            contents=contents,
        )
        return [emb.values for emb in response.embeddings]

    def generate_image_embedding(
        self,
        image_bytes: bytes,
        mime_type: Optional[str] = None,
        max_dimension: int = 2048,
    ) -> List[float]:
        """
        Tạo vector embedding cho 1 bức ảnh bằng Google GenAI Multimodal Embedding (gemini-embedding-2).
        Tự động xác thực MIME type và kích thước an toàn qua Pillow.
        """
        clean_bytes, detected_mime = validate_and_process_image(image_bytes, max_dimension=max_dimension)
        final_mime = mime_type or detected_mime

        image_part = types.Part.from_bytes(
            data=clean_bytes,
            mime_type=final_mime,
        )

        response = self.client.models.embed_content(
            model=self.model_name,
            contents=[image_part],
        )

        if not response.embeddings or not response.embeddings[0].values:
            raise RuntimeError("Google GenAI không trả về vector embedding cho hình ảnh.")

        return response.embeddings[0].values


embedding_service = EmbeddingService()

