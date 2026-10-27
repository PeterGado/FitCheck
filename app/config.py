from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FITCHECK_")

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

    # CORS
    ALLOWED_ORIGINS: str = Field(
        default="", description="Comma-separated allowed origins for CORS"
    )

    # Logging
    LOG_LEVEL: str = Field(default="INFO", description="Log level")


# Singleton instance
settings = Settings()