from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "ShortLink API"
    app_version: str = "1.0.0"
    environment: str = "development"
    database_url: str = "postgresql://shortlink:shortlink@localhost:5432/shortlink"
    public_base_url: str = "http://localhost:8000"
    log_level: str = "INFO"
    token_ttl_days: int = Field(default=30, ge=1, le=365)
    rate_limit_requests: int = Field(default=120, ge=1)
    api_ip_rate_limit_requests: int = Field(default=600, ge=1)
    auth_rate_limit_requests: int = Field(default=10, ge=1)
    redirect_rate_limit_requests: int = Field(default=600, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    max_body_bytes: int = Field(default=64 * 1024, ge=1024)
    trust_proxy_headers: bool = False
    db_pool_min_size: int = Field(default=1, ge=1)
    db_pool_max_size: int = Field(default=10, ge=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
