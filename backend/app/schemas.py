"""Pydantic 请求/响应模型（带边界校验，防止超长/超大请求打穿服务）。"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator


class TextIngest(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)


class GradeIn(BaseModel):
    grade: int = Field(..., ge=0, le=5)


class QuestionPatch(BaseModel):
    stem: Optional[str] = Field(None, max_length=20000)
    answer: Optional[str] = Field(None, max_length=8000)
    analysis: Optional[str] = Field(None, max_length=20000)
    difficulty: Optional[int] = Field(None, ge=1, le=5)
    status: Optional[str] = Field(None, pattern="^(draft|confirmed)$")
    title: Optional[str] = Field(None, max_length=200)
    qtype: Optional[str] = Field(None, pattern="^(choice|fill|essay)$")
    starred: Optional[int] = Field(None, ge=0, le=1)
    knowledge_points: Optional[list[str]] = Field(None, max_length=20)


class BulkAction(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=200)
    action: str = Field(..., pattern="^(confirm|delete|star|unstar)$")


class ExamGenerate(BaseModel):
    kp_ids: Optional[list[int]] = None
    n: int = Field(10, ge=1, le=100)
    mode: str = Field("weak", pattern="^(weak|all|wrong|starred)$")
    time_limit_sec: Optional[int] = Field(None, ge=0, le=7200)
    qtypes: Optional[list[str]] = None
    subject: Optional[str] = Field(None, max_length=64)


class ExamSubmit(BaseModel):
    session_id: int
    answers: dict = Field(default_factory=dict)
    duration_sec: int = Field(0, ge=0, le=86400)
    ai_grade: bool = False


class SelfGradeIn(BaseModel):
    grades: dict = Field(default_factory=dict)


class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=8, max_length=72)
    invite_code: str = Field("", max_length=64)


class UserLogin(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=72)


class PasswordChange(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=72)
    new_password: str = Field(..., min_length=8, max_length=72)


class VariantSave(BaseModel):
    """把"举一反三"生成的变式题直接存入错题本（无需再调 AI）。"""
    stem: str = Field(..., min_length=1, max_length=20000)
    qtype: str = Field("essay", pattern="^(choice|fill|essay)$")
    options: list = Field(default_factory=list)
    answer: str = Field("", max_length=8000)
    analysis: str = Field("", max_length=20000)
    difficulty: int = Field(3, ge=1, le=5)
    knowledge_points: list = Field(default_factory=list, max_length=20)
    subject: str = Field("未分类", max_length=64)


class VariantSaveBatch(BaseModel):
    items: list[VariantSave] = Field(..., min_length=1, max_length=20)


class KpPatch(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)


class KpMerge(BaseModel):
    source_ids: list[int] = Field(..., min_length=1, max_length=100)
    target_id: int


class ProfilePatch(BaseModel):
    nickname: Optional[str] = Field(None, max_length=32)
    settings: Optional[dict] = None


class AdminUserPatch(BaseModel):
    is_admin: Optional[int] = Field(None, ge=0, le=1)
    is_active: Optional[int] = Field(None, ge=0, le=1)
    plan: Optional[str] = Field(None, pattern="^(free|pro|max)$")
    daily_limit: Optional[int] = Field(None, ge=0, le=100000)


class AdminResetPassword(BaseModel):
    new_password: str = Field(..., min_length=8, max_length=72)


class AdminSettingsIn(BaseModel):
    values: dict = Field(default_factory=dict)


class AdminAnnouncement(BaseModel):
    announcement: str = Field("", max_length=2000)


class DeleteAccountIn(BaseModel):
    password: str = Field(..., min_length=1, max_length=72)


class QuestionCreate(BaseModel):
    """手动建题（无 AI 时也能录入）。"""
    stem: str = Field(..., min_length=1, max_length=20000)
    qtype: str = Field("essay", pattern="^(choice|fill|essay)$")
    options: list = Field(default_factory=list, max_length=10)
    answer: str = Field("", max_length=8000)
    analysis: str = Field("", max_length=20000)
    difficulty: int = Field(3, ge=1, le=5)
    subject: str = Field("未分类", max_length=64)
    knowledge_points: list[str] = Field(default_factory=list, max_length=20)
    status: str = Field("draft", pattern="^(draft|confirmed)$")

    @field_validator("knowledge_points")
    @classmethod
    def _trim_kps(cls, v):
        return [str(x).strip() for x in v if str(x).strip()][:20]
