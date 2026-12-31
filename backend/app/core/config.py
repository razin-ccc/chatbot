from functools import lru_cache
import os
from typing import Literal, Optional

from pydantic import Field, PostgresDsn, computed_field, field_validator, model_validator
from pydantic_core import MultiHostUrl
from pydantic_settings import BaseSettings, SettingsConfigDict

_MIN_JWT_SECRET_LENGTH = 32
_DEFAULT_LOCAL_CORS_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        case_sensitive=True,
    )

    CORS_ORIGINS: list[str] = Field(default_factory=list)
    GEMINI_API: str = ""
    COHERE_API_KEY: str = ""
    REDIS_URL: str = "redis://localhost:6379/0"
    DOMAIN: str = "localhost"
    ENVIRONMENT: Literal["local", "staging", "production"] = "local"
    COOKIE_SAMESITE: Optional[Literal["lax", "strict", "none"]] = None
    JWT_SECRET_KEY: str = ""
    TRUST_PROXY_HEADERS: bool = False

    JIRA_DOMAIN: str = ""
    JIRA_EMAIL: str = ""
    JIRA_API_TOKEN: str = ""
    JIRA_PROJECT_KEY: str = ""
    JIRA_ISSUE_TYPE: str = "Bug"

    BUG_REPORT_RATE_LIMIT_SECONDS: int = 300
    ALLOW_PUBLIC_REGISTRATION: bool = True
    REGISTRATION_RATE_LIMIT_SECONDS: int = 3600
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS: int = 5
    LOGIN_IP_RATE_LIMIT_MAX_ATTEMPTS: int = 20
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = 300
    CHAT_RATE_LIMIT_MAX_REQUESTS: int = 30
    CHAT_RATE_LIMIT_WINDOW_SECONDS: int = 60
    MAX_CHAT_MESSAGE_CHARS: int = 10_000
    MAX_REFRESH_SESSIONS_PER_USER: int = 5

    SMTP_SERVER: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""

    PINECONE_API: str = ""
    PINECONE_INDEX_NAME: str = "documents"
    PINECONE_AUTO_CREATE_INDEX: bool = False
    PINECONE_CLOUD: str = "aws"
    PINECONE_REGION: str = "us-east-1"
    VECTOR_STORE_PROVIDER: Literal["pinecone"] = "pinecone"

    ADMIN_PASSWORD: str = ""
    ADMIN_EMAIL: str = ""

    DATABASE_URL: Optional[str] = None
    POSTGRESQL_USERNAME: str = "postgres"
    POSTGRESQL_PASSWORD: str = ""
    POSTGRESQL_SERVER: str = "localhost"
    POSTGRESQL_PORT: int = 5432
    POSTGRESQL_DATABASE: str = "chatbot"

    # gemini-3.1-flash-lite limits (https://ai.google.dev/gemini-api/docs/models)
    MODEL_INPUT_TOKEN_LIMIT: int = 1_048_576
    MODEL_OUTPUT_TOKEN_LIMIT: int = 65_536
    INPUT_TOKEN_BUFFER: int = 4096
    MAX_REDIS_MESSAGES: int = 100
    MIN_RECENT_TURNS: int = 4
    SUMMARIZE_THRESHOLD: float = 0.8

    RAG_INITIAL_TOP_K: int = 20
    RAG_TOP_K: int = 5
    RAG_RELEVANCE_THRESHOLD: float = 0.4
    MAX_UPLOAD_BYTES: int = 10_485_760
    PARENT_CHUNK_SIZE_TOKENS: int = 2000
    PARENT_CHUNK_OVERLAP_TOKENS: int = 100
    DOCUMENT_STAGING_DIR: str = ""
    DOCUMENT_MAX_RETRIES: int = 3
    DOCUMENT_STALE_TIMEOUT_SECONDS: int = 300
    ALLOW_RUNTIME_MODEL_DOWNLOAD: bool = False

    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        stripped = value.strip()
        if stripped and len(stripped) < _MIN_JWT_SECRET_LENGTH:
            raise ValueError(
                f"JWT_SECRET_KEY must be at least {_MIN_JWT_SECRET_LENGTH} characters long."
            )
        return stripped

    @field_validator("CORS_ORIGINS")
    @classmethod
    def validate_cors_origins(cls, value: list[str]) -> list[str]:
        cleaned = [origin.strip().rstrip("/") for origin in value if origin.strip()]
        if "*" in cleaned:
            raise ValueError(
                "CORS_ORIGINS cannot include '*' when allow_credentials=True."
            )
        return cleaned

    @model_validator(mode="after")
    def apply_environment_defaults(self) -> "Settings":
        if self.ENVIRONMENT == "local" and not self.CORS_ORIGINS:
            self.CORS_ORIGINS = list(_DEFAULT_LOCAL_CORS_ORIGINS)
        if self.COOKIE_SAMESITE is None:
            self.COOKIE_SAMESITE = "lax" if self.ENVIRONMENT == "local" else "none"
        if not self.DOCUMENT_STAGING_DIR:
            base_dir = os.path.dirname(os.path.dirname(__file__))
            self.DOCUMENT_STAGING_DIR = os.path.join(base_dir, "uploads_staging")
        return self

    @computed_field
    @property
    def server_host(self) -> str:
        if self.ENVIRONMENT == "local":
            return f"http://{self.DOMAIN}"
        return f"https://{self.DOMAIN}"

    @computed_field  # type: ignore[misc]
    @property
    def SQLALCHEMY_DATABASE_URI(self) -> PostgresDsn:
        if self.DATABASE_URL:
            url = self.DATABASE_URL.strip()
            if url.startswith("postgres://"):
                url = "postgresql+asyncpg://" + url[len("postgres://") :]
            elif url.startswith("postgresql://"):
                url = "postgresql+asyncpg://" + url[len("postgresql://") :]
            return MultiHostUrl(url)
        return MultiHostUrl.build(
            scheme="postgresql+asyncpg",
            username=self.POSTGRESQL_USERNAME,
            password=self.POSTGRESQL_PASSWORD or None,
            host=self.POSTGRESQL_SERVER,
            port=self.POSTGRESQL_PORT,
            path=self.POSTGRESQL_DATABASE,
        )


def validate_runtime_settings(settings: Settings) -> None:
    """Validate secrets and deployment settings required to serve API traffic."""
    missing: list[str] = []
    if len(settings.JWT_SECRET_KEY.strip()) < _MIN_JWT_SECRET_LENGTH:
        missing.append(f"JWT_SECRET_KEY (min {_MIN_JWT_SECRET_LENGTH} chars)")
    if not settings.GEMINI_API.strip():
        missing.append("GEMINI_API")
    if not settings.COHERE_API_KEY.strip():
        missing.append("COHERE_API_KEY")
    if not settings.PINECONE_API.strip():
        missing.append("PINECONE_API")
    if settings.ENVIRONMENT != "local" and not settings.CORS_ORIGINS:
        missing.append("CORS_ORIGINS (must be configured in staging/production)")

    if missing:
        raise RuntimeError(
            "Missing or invalid runtime configuration: " + ", ".join(missing)
        )


@lru_cache()
def getSettings() -> Settings:
    """Return cached settings loaded from environment variables."""
    return Settings()
