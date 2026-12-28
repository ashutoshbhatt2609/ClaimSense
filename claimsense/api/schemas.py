"""Request bodies (validated at the edge)."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class LoginIn(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(..., max_length=256)
    new_password: str = Field(..., min_length=1, max_length=256)


class ActivateIn(BaseModel):
    token: str = Field(..., min_length=10, max_length=200)
    password: str = Field(..., min_length=1, max_length=256)


class ChatIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)
    conversation_id: str | None = Field(None, max_length=32)


class ProfileIn(BaseModel):
    grade: str | None = Field(None, max_length=16)
    city: str | None = Field(None, max_length=80)


class ConsoleChatIn(ChatIn):
    profile: ProfileIn | None = None
    levers: dict[str, bool] | None = None


class FeedbackIn(BaseModel):
    helpful: bool


def _email(v: str) -> str:
    v = v.strip().lower()
    if "@" not in v or "." not in v.split("@")[-1] or " " in v or len(v) > 254:
        raise ValueError("enter a valid email address")
    return v


class UserIn(BaseModel):
    email: str
    name: str = Field(..., min_length=1, max_length=120)
    role: str = Field("employee", pattern="^(admin|employee)$")
    grade: str | None = Field(None, max_length=16)
    city: str | None = Field(None, max_length=80)
    department: str | None = Field(None, max_length=80)
    employee_code: str | None = Field(None, max_length=40)
    manager_id: int | None = None
    heads_department: bool = False

    _v_email = field_validator("email")(_email)


class UserPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    role: str | None = Field(None, pattern="^(admin|employee)$")
    grade: str | None = Field(None, max_length=16)
    city: str | None = Field(None, max_length=80)
    department: str | None = Field(None, max_length=80)
    employee_code: str | None = Field(None, max_length=40)
    manager_id: int | None = None
    heads_department: bool | None = None
    is_active: bool | None = None


class DocumentPatch(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)


class ClausePatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=255)
    category: str | None = Field(None, min_length=1, max_length=64)
    grades: list[str] | None = None         # [] or null = every grade
    tiers: list[str] | None = None          # [] or null = every tier
    supersedes: list[str] | None = None
    included: bool | None = None


class PublishIn(BaseModel):
    note: str | None = Field(None, max_length=255)


class ParametersIn(BaseModel):
    grades: list[str] | None = None
    tiers: list[str] | None = None
    cities: dict[str, str | None] | None = None
    default_tier: str | None = None
    categories: dict[str, dict] | None = None


class SettingsIn(BaseModel):
    levers: dict[str, bool]


# ------------------------------------------------------------------ community
class AudienceIn(BaseModel):
    grades: list[str] | None = Field(None, max_length=50)
    tiers: list[str] | None = Field(None, max_length=20)
    departments: list[str] | None = Field(None, max_length=100)


class AnnouncementIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    body: str = Field(..., min_length=1, max_length=5000)
    category: str = Field("general", pattern="^(general|policy|payroll|event)$")
    important: bool = False
    requires_ack: bool = False
    pinned: bool = False
    audience: AudienceIn | None = None


class AnnouncementPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=160)
    body: str | None = Field(None, min_length=1, max_length=5000)
    category: str | None = Field(None, pattern="^(general|policy|payroll|event)$")
    important: bool | None = None
    pinned: bool | None = None
    archived: bool | None = None


class ChannelIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    description: str | None = Field(None, max_length=255)


class ChannelPatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=60)
    description: str | None = Field(None, max_length=255)
    archived: bool | None = None
    status: str | None = Field(None, pattern="^(open|resolved)$")


class PostIn(BaseModel):
    body: str = Field(..., min_length=1, max_length=2000)


class HelpdeskIn(BaseModel):
    body: str = Field("", max_length=2000)
    assistant_message_id: int | None = None


class ReadIn(BaseModel):
    last_id: int = Field(..., ge=0)
