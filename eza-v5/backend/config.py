# -*- coding: utf-8 -*-
"""
EZA V6 - Centralized Configuration
.env yükleme burada tek kez yapılır, tüm modüller buradan config alır.
"""

import os
from dotenv import load_dotenv
from pydantic import field_validator
from pydantic_settings import BaseSettings
from typing import Optional, Dict, Any
from functools import lru_cache

# Load .env file ONCE at module import time
# This ensures all os.getenv() calls throughout the application can access .env variables
load_dotenv()

# Debug: Log .env loading status - hangi key'ler yüklendi
_loaded_keys = []
if os.getenv("OPENAI_API_KEY"):
    _loaded_keys.append("OPENAI_API_KEY")
if os.getenv("GROQ_API_KEY"):
    _loaded_keys.append("GROQ_API_KEY")
if os.getenv("MISTRAL_API_KEY"):
    _loaded_keys.append("MISTRAL_API_KEY")
if os.getenv("ANTHROPIC_API_KEY"):
    _loaded_keys.append("ANTHROPIC_API_KEY")

print("[ENV] LOADED:", ", ".join(_loaded_keys) if _loaded_keys else "No API keys loaded")

# Fail-safe env bool: unknown strings must never coerce to True.
_STRICT_ENV_TRUE = frozenset({"true", "1"})
_STRICT_ENV_FALSE = frozenset({"false", "0", ""})


def parse_strict_env_bool(value: Any, *, field_name: str = "flag") -> bool:
    """Strict env bool: unset/false/0 → False; true/1 → True; else configuration error."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
        raise ValueError(
            f"{field_name} must be true/false/1/0 (unset→false); got {value!r}"
        )
    if isinstance(value, float):
        if value == 1.0:
            return True
        if value == 0.0:
            return False
        raise ValueError(
            f"{field_name} must be true/false/1/0 (unset→false); got {value!r}"
        )
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _STRICT_ENV_FALSE:
            return False
        if normalized in _STRICT_ENV_TRUE:
            return True
        raise ValueError(
            f"{field_name} must be true/false/1/0 (unset→false); got {value!r}"
        )
    raise ValueError(
        f"{field_name} must be true/false/1/0 (unset→false); got {type(value).__name__}"
    )


class Settings(BaseSettings):
    """Centralized application settings"""
    
    # Core
    PROJECT_NAME: str = "EZA-Core V6"
    ENV: str = "dev"  # dev / staging / prod / ci
    EZA_ENV: Optional[str] = None  # Override ENV if set (takes precedence)
    DEBUG: bool = True
    
    # Database & Redis
    DATABASE_URL: str = "postgresql+asyncpg://user:password@localhost/eza_v6"
    REDIS_URL: Optional[str] = "redis://localhost:6379"
    
    # AI Gateway providers - Tüm LLM anahtarları expose ediliyor
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_ORG_ID: Optional[str] = None
    OPENAI_PROJECT_ID: Optional[str] = None
    EZA_DEBUG_SECRET: Optional[str] = None
    ANTHROPIC_API_KEY: Optional[str] = None
    LOCAL_LLM_URL: Optional[str] = None
    GROQ_API_KEY: Optional[str] = None
    MISTRAL_API_KEY: Optional[str] = None
    
    # Public Snapshot Publishing
    PUBLIC_SNAPSHOT_KEY: Optional[str] = None  # Required for publishing and reading snapshots
    
    # Security — signing secret precedence: EZA_JWT_SECRET, then JWT_SECRET.
    # Production rejects these defaults (see resolve_jwt_secret).
    JWT_SECRET: str = "supersecretkey"
    JWT_SECRET_KEY: str = "your-secret-key-change-in-production"
    EZA_JWT_SECRET: Optional[str] = None  # Production JWT secret (from env)
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    
    # API Keys
    EZA_ADMIN_API_KEY: Optional[str] = None  # Admin API key for internal endpoints (non-prod gated)
    # Phase 8.4.1 — production-safe trust/moderation for Yansı safety-remove only.
    # Prefer this over EZA_ADMIN_API_KEY when both are set.
    EZA_YANSI_TRUST_ADMIN_API_KEY: Optional[str] = None
    INTERNAL_SETUP_KEY: Optional[str] = None  # Internal setup key for test user creation (⚠️ CHANGE IN PRODUCTION)
    
    # Redis (for rate limiting)
    EZA_REDIS_URL: Optional[str] = None  # Redis URL for rate limiting (falls back to REDIS_URL)
    
    # Multi-tenant
    DEFAULT_INSTITUTION_ID: Optional[int] = None
    
    # Telemetry
    ENABLE_TELEMETRY: bool = True
    TELEMETRY_SAMPLE_RATE: float = 1.0
    
    # Learning & Vector DB (PASİF - Feature Flags)
    VECTOR_DB_ENABLED: bool = False  # Default: disabled, no-op
    VECTOR_DB_URL: Optional[str] = "http://localhost:6333"  # Qdrant default
    VECTOR_DB_API_KEY: Optional[str] = None
    ETHICAL_EMBEDDING_ENABLED: bool = False  # Default: disabled, no-op
    LEARNING_PIPELINE_ENABLED: bool = False  # Default: disabled, no-op
    AUTO_POLICY_UPDATE_ENABLED: bool = False  # Default: disabled, no-op
    
    # Gateway
    DEFAULT_LLM_PROVIDER: str = "openai"  # openai, anthropic, local
    FALLBACK_LLM_PROVIDER: str = "openai"
    LLM_MODEL: str = "gpt-4o-mini"  # Default model for LLM calls
    
    # LLM Timeout Settings
    LLM_TIMEOUT_SECONDS: float = 12.0  # Timeout for LLM API calls
    LLM_CONNECT_TIMEOUT_SECONDS: float = 4.0  # Connection timeout
    
    # Safe Mode — Behavioral Calibration (Faz 1)
    TEST_MODE: bool = False  # When true, case_snapshot may be stored on behavioral_logs
    BEHAVIORAL_CALIBRATION_ENABLED: bool = False  # Persist numeric behavioral logs when context available

    # Universal Event — pipeline hook (Stage 3)
    EZA_EVENT_LOGGING_ENABLED: bool = False  # Non-blocking eza_events write after pipeline

    # EZA Observation — product experience events (SAINA and future products)
    EXPERIENCE_EVENT_LOGGING_ENABLED: bool = False  # Non-blocking experience_events ingest
    EXPERIENCE_EVENT_RETENTION_DAYS: int = 30
    EXPERIENCE_EVENT_RATE_LIMIT_PER_MIN: int = 60
    EXPERIENCE_EVENT_MAX_BODY_BYTES: int = 4096
    EXPERIENCE_EVENT_MAX_STRING_LEN: int = 128
    EXPERIENCE_EVENT_MAX_CONTEXT_KEYS: int = 12
    EXPERIENCE_EVENT_MAX_METRICS_KEYS: int = 12
    EXPERIENCE_EVENT_MAX_NESTING_DEPTH: int = 2
    TRUSTED_PROXY_HEADERS_ENABLED: bool = False

    # Standalone — lightweight rule-based observation (no LLM; default off)
    STANDALONE_OBSERVATION_ENABLED: bool = False

    # EZA Mirror — scene image provider (mock | openai | replicate | stability)
    EZA_MIRROR_IMAGE_PROVIDER: str = "mock"
    EZA_MIRROR_MOCK_SCENE_URL: Optional[str] = None
    # gpt-image-1 shut down 2026-10-23; keep aligned with business Cover AI.
    EZA_MIRROR_OPENAI_IMAGE_MODEL: str = "gpt-image-2.5-sunburst"
    # Canonical master: square 1024x1024 (crop-safe across devices). Override via env.
    EZA_MIRROR_IMAGE_SIZE: str = "1024x1024"
    EZA_MIRROR_PUBLIC_BASE_URL: Optional[str] = None  # e.g. https://standalone.ezacore.ai — shareUrl /m/{slug}
    EZA_MIRROR_SCENE_ASSET_DIR: Optional[str] = None  # default: backend/data/mirror_scene_assets
    EZA_MIRROR_SCENE_ASSET_BASE_URL: Optional[str] = None  # e.g. https://api.ezacore.ai
    EZA_PROFILE_AVATAR_DIR: Optional[str] = None  # default: backend/data/profile_avatars
    EZA_PROFILE_AVATAR_BASE_URL: Optional[str] = None  # e.g. https://standalone.ezacore.ai
    """Server-side Mirror Director create-path (default off). Env: EZA_MIRROR_DIRECTOR_ENABLED.
    Boolean compat: true→FULL, false→LEGACY. Prefer EZA_MIRROR_DIRECTOR_MODE.
    Settings are process-cached — restart/redeploy API workers after env changes;
    do not assume hot-reload."""
    EZA_MIRROR_DIRECTOR_ENABLED: bool = False
    """Rollout mode: LEGACY | SHADOW | SOFT | FULL. When set, overrides boolean ENABLED.
    Requires process restart/redeploy for Settings-backed values to take effect."""
    EZA_MIRROR_DIRECTOR_MODE: str = ""
    EZA_MIRROR_MEANING_MODEL: str = "gpt-4o-mini"
    EZA_MIRROR_DRAFT_MODEL: str = "gpt-4o-mini"
    EZA_MIRROR_REVIEW_MODEL: str = "gpt-4o-mini"
    """Phase 1 Journey identity: publish by journeyId (default off). Env: EZA_MIRROR_JOURNEY_V1.
    When true, optional publish.journeyId uses slug identity; conversationId is provenance only.
    Strict parse: true/1 → on; false/0/unset → off; anything else → configuration error.
    Requires process restart for Settings-backed values."""
    EZA_MIRROR_JOURNEY_V1: bool = False

    @field_validator("EZA_MIRROR_JOURNEY_V1", mode="before")
    @classmethod
    def _strict_mirror_journey_v1(cls, value: Any) -> bool:
        return parse_strict_env_bool(value, field_name="EZA_MIRROR_JOURNEY_V1")

    # Phase 8.7.1 — social auth (fail closed when unset). Backend secrets only.
    GOOGLE_OAUTH_CLIENT_ID: str = ""
    APPLE_CLIENT_ID: str = ""  # Services ID
    APPLE_TEAM_ID: str = ""
    APPLE_KEY_ID: str = ""
    APPLE_PRIVATE_KEY: str = ""  # PEM; never expose to frontend
    APPLE_REDIRECT_URI: str = ""

    """Phase 7.5 Güçlü Merak live Discover ranking (default on). Env: STRONG_CURIOSITY_DISCOVER_ENABLED.
    When false, mode=strong_curiosity fail-closes (empty, not Rastlantısal/En Yeni).
    Strict parse: true/1/unset → on; false/0 → off; anything else → configuration error.
    Requires process restart for Settings-backed values."""
    STRONG_CURIOSITY_DISCOVER_ENABLED: bool = True

    @field_validator("STRONG_CURIOSITY_DISCOVER_ENABLED", mode="before")
    @classmethod
    def _strict_strong_curiosity_discover(cls, value: Any) -> bool:
        if value is None:
            return True
        return parse_strict_env_bool(value, field_name="STRONG_CURIOSITY_DISCOVER_ENABLED")

    # Pipeline Settings
    PIPELINE_TIMEOUT_SECONDS: float = 30.0  # Overall pipeline timeout
    STANDALONE_MAX_TOKENS: int = 2048  # Max tokens for standalone mode (increased for full responses)
    PROXY_MAX_TOKENS: int = 512  # Max tokens for proxy mode
    
    # Regulation
    DEFAULT_POLICY_PACK: str = "eu_ai"  # rtuk, btk, eu_ai, oecd
    
    # === Observability ===
    OTEL_ENABLED: bool = os.getenv("OTEL_ENABLED", "false").lower() == "true"
    OTEL_SERVICE_NAME: str = os.getenv("OTEL_SERVICE_NAME", "eza-proxy")
    OTEL_EXPORTER_PROMETHEUS_PORT: int = int(os.getenv("OTEL_EXPORTER_PROMETHEUS_PORT", "9464"))
    
    # === Rate Limiting ===
    ORG_RPM_LIMIT: int = int(os.getenv("ORG_RPM_LIMIT", "60"))  # Requests per minute per org
    ORG_TPM_LIMIT: int = int(os.getenv("ORG_TPM_LIMIT", "120000"))  # Tokens per minute per org
    RATE_LIMIT_BURST: int = int(os.getenv("RATE_LIMIT_BURST", "10"))  # Burst allowance
    
    # === Circuit Breaker ===
    CB_FAILURE_THRESHOLD: int = int(os.getenv("CB_FAILURE_THRESHOLD", "5"))  # Failures before opening
    CB_RECOVERY_TIMEOUT_SECONDS: int = int(os.getenv("CB_RECOVERY_TIMEOUT_SECONDS", "30"))  # Timeout before half-open
    
    # === Cache ===
    SEMANTIC_CACHE_TTL_SECONDS: int = int(os.getenv("SEMANTIC_CACHE_TTL_SECONDS", "900"))  # 15 minutes
    SEMANTIC_CACHE_MAX_ENTRIES: int = int(os.getenv("SEMANTIC_CACHE_MAX_ENTRIES", "10000"))
    POLICY_CACHE_TTL_SECONDS: int = int(os.getenv("POLICY_CACHE_TTL_SECONDS", "3600"))  # 1 hour
    PROMPT_CACHE_MAX_ENTRIES: int = int(os.getenv("PROMPT_CACHE_MAX_ENTRIES", "500"))
    
    # === Load Test ===
    LOADTEST_BASE_URL: str = os.getenv("LOADTEST_BASE_URL", "http://localhost:8000")
    
    # Supported Models Mapping
    # Model ID format: provider/model-name
    # Kullanım: openai/gpt-4o-mini, groq/llama3-8b-tool-use, mistral/mistral-7b-instruct
    SUPPORTED_MODELS: Dict[str, str] = {
        # OpenAI
        "openai/gpt-4o-mini": "gpt-4o-mini",
        "openai-gpt4o-mini": "gpt-4o-mini",  # Legacy support
        "openai-gpt4.1": "gpt-4.1",
        
        # Groq
        "groq/llama3-8b-tool-use": "llama3-8b-8192",
        "groq-llama3-70b": "llama3-70b-8192",
        "groq-mixtral-8x7b": "mixtral-8x7b-32768",
        "groq-qwen-32b": "qwen-2-72b",
        
        # Mistral
        "mistral/mistral-7b-instruct": "mistral-tiny",
        "mistral-medium": "mistral-medium-latest",
        "mistral-small": "mistral-small-latest",
        "mistral-7b": "mistral-tiny"
    }
    
    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "forbid"


# Dev-only pydantic defaults. Production must never sign tokens with these.
JWT_DEV_FALLBACK = "supersecretkey"
JWT_UNSAFE_PLACEHOLDERS = frozenset(
    {
        "supersecretkey",
        "your-secret-key-change-in-production",
    }
)
PRODUCTION_ENV_VALUES = frozenset({"prod", "production"})


def is_production_settings(settings: Settings) -> bool:
    """Match existing detector: ENV or EZA_ENV in prod / production."""
    env_lower = (settings.ENV or "").strip().lower()
    eza_lower = (settings.EZA_ENV or "").strip().lower() if settings.EZA_ENV else ""
    return env_lower in PRODUCTION_ENV_VALUES or eza_lower in PRODUCTION_ENV_VALUES


def resolve_jwt_secret(settings: Optional[Settings] = None) -> str:
    """
    Canonical JWT signing secret.

    Precedence: EZA_JWT_SECRET, then JWT_SECRET.
    Production: fail closed if missing or a known placeholder. Never log the value.
    """
    if settings is None:
        settings = get_settings()
    eza = (getattr(settings, "EZA_JWT_SECRET", None) or "").strip()
    jwt_secret = (getattr(settings, "JWT_SECRET", None) or "").strip()
    chosen = eza or jwt_secret
    if is_production_settings(settings):
        if not chosen or chosen.lower() in JWT_UNSAFE_PLACEHOLDERS:
            raise RuntimeError("JWT secret must be configured in production")
        return chosen
    return chosen or JWT_DEV_FALLBACK


@lru_cache()
def get_settings() -> Settings:
    """Get settings singleton"""
    settings = Settings()
    
    # EZA_ENV override ENV if set (takes precedence)
    if settings.EZA_ENV:
        settings.ENV = settings.EZA_ENV
    
    # Set DEBUG based on ENV
    is_production = is_production_settings(settings)

    if is_production:
        settings.DEBUG = False
        settings.TEST_MODE = False  # Never allow case_snapshot in production
        resolve_jwt_secret(settings)
    elif settings.ENV == "ci":
        settings.DEBUG = False  # CI mode: minimal logging
    else:
        settings.DEBUG = True  # dev/staging: detailed logging

    return settings
