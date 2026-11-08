import io
import logging
from typing import List, Optional, Tuple, Union
from PIL import Image
from google import genai
from google.genai import types

from app.core.config import settings
from app.services.embedding_errors import raise_for_embedding_quota
from app.services.embedding_rate_limiter import embedding_rate_limiter

logger = logging.getLogger(__name__)


def validate_and_process_image(
    image_bytes: bytes,
    max_dimension: int = 4096,
    max_mb: int = 10,
) -> Tuple[bytes, str]:
    """
    Xác thực và chuẩn hóa hình ảnh đầu vào:
    - Kiểm tra cấu trúc file (chặn file rác/corrupted bytes).
    - Hỗ trợ đa dạng định dạng hình ảnh (JPEG, PNG, WEBP, BMP, GIF, TIFF, MPO, JFIF...).
    - Giữ nguyên kích thước và chất lượng mặc định (default) của ảnh gốc để đảm bảo độ chính xác tối đa.
    - Xử lý an toàn các kênh màu Alpha (RGBA) tránh lỗi 'cannot write mode RGBA as JPEG'.
    - Chỉ chuẩn hóa hoặc thu nhỏ nếu kích thước ảnh quá lớn vượt ngưỡng trần hệ thống (> 4096px hoặc > 10MB).
    """
    if not image_bytes:
        raise ValueError("Dữ liệu ảnh trống (0 bytes).")

    # 1. Mở và xác thực tính toàn vẹn (integrity) của file ảnh
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img.load()
    except Exception as exc:
        raise ValueError(f"Dữ liệu ảnh không hợp lệ hoặc bị hỏng: {exc}")

    raw_format = (img.format or "").upper()
    mime_map = {
        "JPEG": "image/jpeg",
        "JPG": "image/jpeg",
        "JFIF": "image/jpeg",
        "MPO": "image/jpeg",
        "PNG": "image/png",
        "WEBP": "image/webp",
        "BMP": "image/bmp",
        "GIF": "image/gif",
        "TIFF": "image/tiff",
    }

    # Định dạng chuẩn MIME
    detected_mime = mime_map.get(raw_format, "image/jpeg")
    w, h = img.size

    # 2. Giữ nguyên 100% dữ liệu gốc mặc định nếu ảnh chuẩn (JPEG, PNG, WEBP) và nằm trong giới hạn
    is_standard_format = raw_format in ["JPEG", "JPG", "PNG", "WEBP"]
    if is_standard_format and max(w, h) <= max_dimension and len(image_bytes) <= max_mb * 1024 * 1024:
        return image_bytes, detected_mime

    # 3. Chuẩn hóa an toàn khi ảnh vượt kích thước trần hoặc định dạng cần convert (BMP, GIF, TIFF, MPO...)
    scale = max_dimension / max(w, h) if max(w, h) > max_dimension else 1.0
    new_size = (max(1, int(w * scale)), max(1, int(h * scale)))

    proc_img = img
    if scale < 1.0:
        proc_img = proc_img.resize(new_size, Image.Resampling.LANCZOS)

    out_buf = io.BytesIO()

    # Xử lý an toàn kênh Alpha: nếu ảnh có độ trong suốt (RGBA, LA, P)
    has_alpha = proc_img.mode in ("RGBA", "LA") or (proc_img.mode == "P" and "transparency" in proc_img.info)

    if has_alpha:
        if raw_format == "WEBP":
            proc_img.save(out_buf, format="WEBP", quality=95)
            return out_buf.getvalue(), "image/webp"
        else:
            if proc_img.mode != "RGBA":
                proc_img = proc_img.convert("RGBA")
            proc_img.save(out_buf, format="PNG", optimize=True)
            return out_buf.getvalue(), "image/png"
    else:
        if raw_format == "PNG":
            proc_img.save(out_buf, format="PNG", optimize=True)
            return out_buf.getvalue(), "image/png"
        elif raw_format == "WEBP":
            proc_img.save(out_buf, format="WEBP", quality=95)
            return out_buf.getvalue(), "image/webp"
        else:
            if proc_img.mode != "RGB":
                proc_img = proc_img.convert("RGB")
            proc_img.save(out_buf, format="JPEG", quality=95, optimize=True)
            return out_buf.getvalue(), "image/jpeg"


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

    def _embed_content(self, *, contents, config, priority: str):
        """Call Gemini once and normalize quota errors for every embedding caller."""
        embedding_rate_limiter.acquire(priority=priority)
        try:
            return self.client.models.embed_content(
                model=self.model_name,
                contents=contents,
                config=config,
            )
        except Exception as exc:
            raise_for_embedding_quota(exc)
            raise

    def generate_embedding(self, text: str, *, priority: str = "online") -> List[float]:
        """Tạo vector embedding cho 1 đoạn văn bản bằng Google GenAI SDK."""
        if not text or not text.strip():
            raise ValueError("Đoạn văn bản cần tạo embedding không được để trống.")

        response = self._embed_content(
            contents=text,
            config=types.EmbedContentConfig(output_dimensionality=settings.EMBEDDING_DIMENSION),
            priority=priority,
        )
        return response.embeddings[0].values

    def generate_embeddings_batch(
        self,
        texts: List[str],
        *,
        priority: str = "background",
    ) -> List[List[float]]:
        """Tạo vector embedding cho danh sách các đoạn văn bản theo batch."""
        if not texts:
            return []

        # Google GenAI yêu cầu truyền list các Content để nhận về N embeddings riêng biệt
        contents = [types.Content(parts=[types.Part.from_text(text=t)]) for t in texts]
        response = self._embed_content(
            contents=contents,
            config=types.EmbedContentConfig(output_dimensionality=settings.EMBEDDING_DIMENSION),
            priority=priority,
        )
        return [emb.values for emb in response.embeddings]

    def generate_image_embedding(
        self,
        image_bytes: bytes,
        mime_type: Optional[str] = None,
        max_dimension: int = 4096,
        output_dimensionality: Optional[int] = None,
        priority: str = "online",
    ) -> List[float]:
        """
        Tạo vector embedding cho 1 bức ảnh bằng Google GenAI Multimodal Embedding (gemini-embedding-2).
        Tự động xác thực MIME type và kích thước an toàn qua Pillow.
        """
        clean_bytes, detected_mime = validate_and_process_image(image_bytes, max_dimension=max_dimension)
        final_mime = mime_type or detected_mime
        if final_mime not in {"image/jpeg", "image/png"}:
            with Image.open(io.BytesIO(clean_bytes)) as image:
                image.load()
                output = io.BytesIO()
                if image.mode in ("RGBA", "LA") or (
                    image.mode == "P" and "transparency" in image.info
                ):
                    image.convert("RGBA").save(output, format="PNG", optimize=True)
                    final_mime = "image/png"
                else:
                    image.convert("RGB").save(output, format="JPEG", quality=95, optimize=True)
                    final_mime = "image/jpeg"
                clean_bytes = output.getvalue()

        dimension = int(output_dimensionality or settings.EMBEDDING_DIMENSION)
        if dimension < 128 or dimension > 3072:
            raise ValueError("output_dimensionality must be between 128 and 3072")

        image_part = types.Part.from_bytes(
            data=clean_bytes,
            mime_type=final_mime,
        )

        response = self._embed_content(
            contents=[image_part],
            config=types.EmbedContentConfig(output_dimensionality=dimension),
            priority=priority,
        )

        if not response.embeddings or not response.embeddings[0].values:
            raise RuntimeError("Google GenAI không trả về vector embedding cho hình ảnh.")

        return response.embeddings[0].values


embedding_service = EmbeddingService()

