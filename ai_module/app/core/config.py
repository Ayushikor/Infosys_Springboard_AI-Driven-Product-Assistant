
from typing import Optional
import logging

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    # Gemini configuration
    llm_provider: str = "gemini"
    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-3.5-flash-lite"

    # Groq configuration
    groq_api_key: Optional[str] = None
    groq_model: str = "openai/gpt-oss-20b"

    # Model request limits
    llm_request_timeout_seconds: int = 30
    llm_max_model_attempts: int = 3

    # MongoDB Atlas configuration
    mongodb_uri: Optional[str] = None
    mongodb_database: str = "ai_feedback_intelligence"
    mongodb_analysis_collection: str = "analysis_runs"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()

logger = logging.getLogger(__name__)
logger.info("Gemini model configured: %s", settings.gemini_model)
logger.info("Groq model configured: %s", settings.groq_model)
