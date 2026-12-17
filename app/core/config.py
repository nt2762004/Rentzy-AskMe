from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

class Settings(BaseSettings):
    ENVIRONMENT: str = "development"
    PROJECT_NAME: str = "Rentzy Knowledge Base API"
    DEBUG: bool = False
    LOG_FORMAT: Literal["auto", "pretty", "json"] = "auto"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    API_V1_STR: str = "/api/v1"
    CORS_ALLOWED_ORIGINS: str = "http://localhost:8000,http://127.0.0.1:8000"

    # PostgreSQL Config
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "rentzy_kb"
    DATABASE_URL: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/rentzy_kb"
    DB_POOL_SIZE: int = Field(default=5, ge=1)
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0)
    DB_POOL_RECYCLE_SECONDS: int = 300
    SQLITE_FALLBACK_PATH: str = "./db/rentzy_kb.db"

    # Qdrant Config
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333
    QDRANT_API_KEY: Optional[str] = None
    QDRANT_COLLECTION_NAME: str = "rentzy_knowledge"
    QDRANT_URL: str = "http://localhost:6333"

    # Redis Config
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_PASSWORD: Optional[str] = None
    REDIS_DB: int = 0
    REDIS_TTL: int = 86400
    ADMIN_TOKEN_TTL_SECONDS: int = 7 * 86400
    # Secure by default. Tests or local troubleshooting may opt out explicitly,
    # but production validation below never permits that bypass.
    SESSION_AUTH_ENFORCED: bool = True

    # Gemini & Embedding Config
    GEMINI_API_KEY: Optional[str] = None
    GENERAL_LLM_MODEL_NAME: str = "gemini-3.1-flash-lite"
    GENERAL_LLM_FALLBACK_MODELS: list[str] = [
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-3.6-flash",
    ]
    VISUAL_LLM_MODEL_NAME: str = "gemini-3.5-flash"
    VISUAL_LLM_FALLBACK_MODELS: list[str] = [
        "gemini-3.6-flash",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-3.5-flash-lite",
    ]
    VISUAL_LLM_EMERGENCY_FALLBACK_MODEL: str = "gemini-3.5-flash-lite"
    LLM_FALLBACK_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0)
    LLM_RATE_LIMIT_COOLDOWN_SECONDS: float = Field(default=30.0, ge=0.0)
    LLM_RATE_LIMIT_WAIT_SECONDS: float = Field(default=0.0, ge=0.0)
    EMBEDDING_MODEL_NAME: str = "gemini-embedding-2"
    EMBEDDING_DIMENSION: int = 3072
    GEMINI_EMBEDDING_RPM_LIMIT: int = 100
    GEMINI_EMBEDDING_EFFECTIVE_RPM: int = 90
    GEMINI_EMBEDDING_BACKGROUND_RPM: int = 60
    GEMINI_EMBEDDING_RATE_MAX_WAIT_SECONDS: float = 90.0

    # Website consultation export. Credentials are supplied by the runtime only.
    GOOGLE_OAUTH_CLIENT_ID: Optional[str] = None
    GOOGLE_OAUTH_CLIENT_SECRET: Optional[str] = None
    GOOGLE_OAUTH_REDIRECT_URI: Optional[str] = None
    GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY: Optional[str] = None
    CONSULTATION_EXPORT_RETENTION_DAYS: int = 90
    CONSULTATION_RESPONSE_SLA_HOURS: int = Field(default=8, ge=1)
    CONSULTATION_WORKDAY_START_HOUR: int = Field(default=9, ge=0, le=23)
    CONSULTATION_WORKDAY_END_HOUR: int = Field(default=21, ge=1, le=24)
    CONSULTATION_WORKING_DAYS: str = "0,1,2,3,4"
    CONSULTATION_TIMEZONE: str = "Asia/Ho_Chi_Minh"

    # Catalog-first visual retrieval (production NumPy matrix)
    CATALOG_RETRIEVAL_ENABLED: bool = True
    CATALOG_RETRIEVAL_DIMENSION: int = 768
    CATALOG_RETRIEVAL_PREPROCESSING_VERSION: str = "full-v1"
    CATALOG_RETRIEVAL_IMAGES_PER_PRODUCT: int = 1
    CATALOG_RETRIEVAL_TOP_K: int = 10
    CATALOG_RETRIEVAL_MIN_COVERAGE: float = 0.95
    CATALOG_RETRIEVAL_MIN_SCORE: float = 0.60
    CATALOG_RETRIEVAL_EXACT_SCORE: float = 0.92
    CATALOG_RETRIEVAL_EXACT_MARGIN: float = 0.06
    CATALOG_RETRIEVAL_AMBIGUOUS_MARGIN: float = 0.03
    CATALOG_RETRIEVAL_VLM_EXACT_MIN_SCORE: float = 0.90
    CATALOG_RETRIEVAL_MAX_IMAGE_DIMENSION: int = 1600
    CATALOG_RETRIEVAL_DOWNLOAD_TIMEOUT: float = 12.0
    CATALOG_RETRIEVAL_DB_BATCH_SIZE: int = 25
    CATALOG_RETRIEVAL_CACHE_LOAD_LOG_INTERVAL: int = 1000
    CATALOG_RETRIEVAL_SYNC_ON_STARTUP: bool = False
    CATALOG_RETRIEVAL_VLM_AMBIGUOUS_ONLY: bool = True
    GOOGLE_LENS_FALLBACK_ONLY: bool = True

    # Feature Flags
    ENABLE_PRODUCT_RECOMMENDATIONS: bool = False
    ENABLE_BRAND_REGISTRY: bool = True
    BRAND_SYNC_ON_STARTUP: bool = True
    BRAND_CACHE_VERSION_CHECK_SECONDS: int = 60
    BRAND_SYNC_STALE_SECONDS: int = 300
    ENABLE_CATALOG_FINGERPRINT: bool = True
    ENABLE_UNIFIED_PRODUCT_TOOL_GRAPH: bool = True
    ENABLE_UNIFIED_VISUAL_TOOL: bool = True
    CATALOG_SYNC_ON_STARTUP: bool = False
    CATALOG_SYNC_MAX_WORKERS: int = 2
    CATALOG_SYNC_MAX_IMAGE_BYTES: int = 8 * 1024 * 1024
    CATALOG_SYNC_MAX_IMAGE_PIXELS: int = 8_000_000
    CATALOG_DB_BATCH_SIZE: int = 500
    CATALOG_DB_RETRY_ATTEMPTS: int = 4
    CATALOG_SYNC_LOG_INTERVAL: int = 250
    CATALOG_SYNC_DB_LOG_INTERVAL: int = 5
    CATALOG_SYNC_ERROR_LOG_LIMIT: int = 20
    CATALOG_FINGERPRINT_MAX_DISTANCE: int = 12
    CATALOG_FINGERPRINT_STRONG_DISTANCE: int = 4
    CATALOG_FINGERPRINT_EXACT_DISTANCE: int = 4
    CATALOG_FINGERPRINT_EXACT_MIN_REGIONS: int = 2
    CATALOG_FINGERPRINT_MIN_MARGIN: int = 6
    CATALOG_FINGERPRINT_RECALL_DISTANCE: int = 24
    CATALOG_FINGERPRINT_RECALL_TOP_K: int = 12
    CATALOG_FINGERPRINT_LOAD_BATCH_SIZE: int = 1000
    CATALOG_FINGERPRINT_MAX_RSS_MB: int = 450
    CATALOG_FINGERPRINT_LOAD_LOG_INTERVAL: int = 5000
    CATALOG_FINGERPRINT_RANK_CACHE_SIZE: int = 2
    CATALOG_MODEL_MATCH_MIN_SCORE: float = 0.72
    CATALOG_MODEL_MATCH_MIN_TOKENS: int = 2
    CATALOG_UNVERIFIED_RERANK_MAX_SCORE: float = 0.84
    CATALOG_VISUAL_IDENTITY_MIN_SCORE: float = 0.88

    # SerpApi (Google Lens Reverse Search) Config
    SERPAPI_KEY: Optional[str] = None
    LENS_COUNTRY: str = "vn"
    LENS_LANGUAGE: str = "vi"
    LENS_RENTZY_QUERY: str = "site:rentzy.vn"
    LENS_MIN_BRAND_CONFIDENCE: float = 0.72
    LENS_MIN_BRAND_MARGIN: float = 0.12
    LENS_MIN_INDEPENDENT_SOURCES: int = 2
    LENS_CACHE_VERSION: str = "rentzy-first-v1"

    # Meta is an optional scaffold. Its secrets are required only when enabled.
    META_CHANNEL_ENABLED: bool = False
    META_VERIFY_TOKEN: Optional[str] = None
    META_APP_SECRET: Optional[str] = None
    META_PAGE_ACCESS_TOKEN: Optional[str] = None
    META_API_VERSION: str = "v19.0"

    # Admin Dashboard Security
    ADMIN_PASSWORD: Optional[str] = None
    ADMIN_SESSION_IDLE_SECONDS: int = 1800

    @property
    def cors_allowed_origins(self) -> list[str]:
        return [
            origin.strip().rstrip("/")
            for origin in self.CORS_ALLOWED_ORIGINS.split(",")
            if origin.strip()
        ]

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() == "production"

    @field_validator("DEBUG", mode="before")
    @classmethod
    def normalize_debug(cls, value):
        if isinstance(value, str) and value.strip().lower() in {"release", "production", "prod"}:
            return False
        return value

    @model_validator(mode="after")
    def validate_runtime_contract(self):
        if self.CONSULTATION_WORKDAY_START_HOUR >= self.CONSULTATION_WORKDAY_END_HOUR:
            raise ValueError("Consultation workday start must be earlier than workday end")
        working_days = {
            value.strip() for value in self.CONSULTATION_WORKING_DAYS.split(",") if value.strip()
        }
        if not working_days or any(not value.isdigit() or not 0 <= int(value) <= 6 for value in working_days):
            raise ValueError("CONSULTATION_WORKING_DAYS must contain weekday numbers from 0 to 6")
        try:
            ZoneInfo(self.CONSULTATION_TIMEZONE)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("CONSULTATION_TIMEZONE must be a valid IANA timezone") from exc
        if self.META_CHANNEL_ENABLED:
            missing_meta = [
                name
                for name in (
                    "META_VERIFY_TOKEN",
                    "META_APP_SECRET",
                    "META_PAGE_ACCESS_TOKEN",
                )
                if not str(getattr(self, name) or "").strip()
            ]
            if missing_meta:
                raise ValueError(
                    "Meta channel is enabled but required settings are missing: "
                    + ", ".join(missing_meta)
                )

        if self.is_production:
            # New graph paths are local/test opt-in by default. Production must
            # explicitly set a flag before rollout; code defaults never enable it.
            if "ENABLE_UNIFIED_PRODUCT_TOOL_GRAPH" not in self.model_fields_set:
                self.ENABLE_UNIFIED_PRODUCT_TOOL_GRAPH = False
            if "ENABLE_UNIFIED_VISUAL_TOOL" not in self.model_fields_set:
                self.ENABLE_UNIFIED_VISUAL_TOOL = False
            if not self.SESSION_AUTH_ENFORCED:
                raise ValueError("SESSION_AUTH_ENFORCED must be true in production")
            gate_password = str(self.ADMIN_PASSWORD or "").strip()
            if len(gate_password) < 16 or gate_password.lower() in {
                "use_a_strong_local_password", "a-strong-production-password", "rentzy@admin2026",
            }:
                raise ValueError("ADMIN_PASSWORD must be a strong secret of at least 16 characters")
            if self.ADMIN_SESSION_IDLE_SECONDS < 60:
                raise ValueError("Admin idle timeout must be at least 60 seconds")
            if self.DEBUG:
                raise ValueError("DEBUG must be false in production")
            if not self.cors_allowed_origins or "*" in self.cors_allowed_origins:
                raise ValueError("CORS_ALLOWED_ORIGINS must be an explicit production allowlist")
            if not self.SESSION_AUTH_ENFORCED:
                raise ValueError("SESSION_AUTH_ENFORCED must be true in production")
        return self

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()
