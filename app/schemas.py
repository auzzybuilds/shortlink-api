from datetime import date, datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, field_validator

from app.security import RESERVED_SLUGS, SLUG_PATTERN


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterRequest(StrictRequest):
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("password")
    @classmethod
    def password_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Password must not be blank.")
        return value


class LoginRequest(StrictRequest):
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)


class LinkCreate(StrictRequest):
    long_url: HttpUrl
    slug: str | None = Field(default=None, min_length=2, max_length=32)
    expires_at: datetime | None = None

    @field_validator("long_url")
    @classmethod
    def validate_long_url(cls, value: HttpUrl) -> HttpUrl:
        if len(str(value)) > 2048:
            raise ValueError("long_url must be at most 2048 characters.")
        return value

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not SLUG_PATTERN.fullmatch(normalized):
            raise ValueError(
                "Slug must be 2-32 characters: lowercase letters, numbers or hyphens, "
                "starting and ending with a letter or number."
            )
        if normalized in RESERVED_SLUGS:
            raise ValueError("Slug is reserved by the service.")
        return normalized

    @field_validator("expires_at")
    @classmethod
    def validate_expires_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at must include a timezone offset, for example 2030-01-01T00:00:00Z.")
        if value <= datetime.now(timezone.utc):
            raise ValueError("expires_at must be in the future.")
        return value.astimezone(timezone.utc)


class LinkUpdate(StrictRequest):
    long_url: HttpUrl | None = None
    is_active: bool | None = None
    expires_at: datetime | None = None

    @field_validator("long_url")
    @classmethod
    def validate_long_url(cls, value: HttpUrl | None) -> HttpUrl | None:
        if value is not None and len(str(value)) > 2048:
            raise ValueError("long_url must be at most 2048 characters.")
        return value

    @field_validator("expires_at")
    @classmethod
    def validate_expires_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at must include a timezone offset, for example 2030-01-01T00:00:00Z.")
        if value <= datetime.now(timezone.utc):
            raise ValueError("expires_at must be in the future.")
        return value.astimezone(timezone.utc)


class UserOut(BaseModel):
    id: str
    email: str
    created_at: datetime


class AuthResponse(BaseModel):
    user: UserOut
    token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_at: datetime


class LinkOut(BaseModel):
    id: str
    slug: str
    long_url: str
    short_url: str
    is_active: bool
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    click_count: int


class LinkListOut(BaseModel):
    items: list[LinkOut]
    next_cursor: str | None
    has_more: bool


class DailyClicks(BaseModel):
    day: date
    clicks: int


class RecentClick(BaseModel):
    clicked_at: datetime
    referrer: str | None
    user_agent: str | None


class LinkStatsOut(BaseModel):
    link_id: str
    click_count: int
    last_clicked_at: datetime | None
    clicks_by_day: list[DailyClicks]
    recent_clicks: list[RecentClick]


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
    request_id: str


class HealthOut(BaseModel):
    status: str
    service: str
    version: str
