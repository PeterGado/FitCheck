from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Reads .env if present (gitignored), so scripts and uvicorn agree on where
    # the key comes from; real environment variables still win.
    model_config = SettingsConfigDict(env_prefix="FITCHECK_", env_file=".env")

    # LLM configuration
    LLM_PROVIDER: str = Field(default="google", description="LLM provider name")
    LLM_MODEL: str = Field(
        default="gemini-flash-lite-latest",
        description="LLM model name; see EVALUATION.md for the measured trade-off",
    )
    LLM_API_KEY: str | None = Field(default=None, description="LLM API key")

    # Input limits
    MAX_CV_BYTES: int = Field(default=2_000_000, description="Max CV upload size in bytes")
    MAX_PAGE_BYTES: int = Field(default=2_000_000, description="Max page fetch size in bytes")
    MAX_JOB_TEXT_CHARS: int = Field(default=50_000, description="Max job text characters")

    # Rate limiting
    RATE_LIMIT: str = Field(default="5/minute", description="Rate limit per client")

    # LLM concurrency
    MAX_CONCURRENT_LLM_CALLS: int = Field(
        default=4,
        ge=1,
        description="Provider calls allowed in flight at once; caps spend and memory",
    )

    # CORS
    ALLOWED_ORIGINS: str = Field(
        default="", description="Comma-separated allowed origins for CORS"
    )

    # Logging
    LOG_LEVEL: str = Field(default="INFO", description="Log level")

    @property
    def max_request_bytes(self) -> int:
        """Upper bound for one whole upload, enforced before parsing.

        The CV cap plus the (up to 4 bytes per character) job text plus room for
        multipart headers and boundaries. Derived rather than configured so it
        cannot drift below MAX_CV_BYTES.
        """
        return self.MAX_CV_BYTES + self.MAX_JOB_TEXT_CHARS * 4 + 64_000


# Singleton instance
settings = Settings()