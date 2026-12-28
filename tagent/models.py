"""API 与持久化用的数据模型。"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
MCP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")


class StepModel(BaseModel):
    """SOP 里的一个步骤。tool 为空表示该步骤由回复模板/LLM 表达。"""

    id: str = ""
    title: str = ""
    tool: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    when: str | None = None
    save_as: str | None = None
    confirm: bool = False
    note: str = ""


class GraderConfig(BaseModel):
    """确定性评测配置。required_tools 为空时由 SOP 中有 tool 的步骤推导。"""

    required_tools: list[str] | None = None
    forbidden_tools: list[str] = Field(default_factory=list)
    max_tool_calls: int | None = None
    output_contains: list[str] = Field(default_factory=list)


class SkillBase(BaseModel):
    name: str
    description: str = ""
    category: str = "通用"
    icon: str = "🛍️"
    enabled: bool = True
    triggers: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    instructions: str = ""
    steps: list[StepModel] = Field(default_factory=list)
    reply_template: str = ""
    grader: GraderConfig = Field(default_factory=GraderConfig)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("技能名称不能为空")
        return v

    @field_validator("triggers", "allowed_tools")
    @classmethod
    def _clean_list(cls, v: list[str]) -> list[str]:
        return [x.strip() for x in v if x and x.strip()]


class SkillCreate(SkillBase):
    id: str | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        v = v.strip()
        if not SKILL_ID_RE.match(v):
            raise ValueError("技能 ID 只能包含小写字母、数字、- 和 _，长度 2-40")
        return v


class SkillUpdate(SkillBase):
    pass


class McpServerBase(BaseModel):
    name: str
    description: str = ""
    transport: Literal["stdio", "streamable_http", "sse"] = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("MCP 服务名称不能为空")
        return v


class McpServerCreate(McpServerBase):
    id: str | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        v = v.strip()
        if not MCP_ID_RE.match(v):
            raise ValueError("MCP ID 只能包含小写字母、数字、- 和 _，长度 2-40")
        return v


class McpServerUpdate(McpServerBase):
    pass


class ChatRequest(BaseModel):
    session_id: str | None = None
    message: str

    @field_validator("message")
    @classmethod
    def _msg_not_blank(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("消息不能为空")
        return v


class SessionCreate(BaseModel):
    title: str | None = None