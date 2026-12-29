# -*- coding: utf-8 -*-
"""统一 AI 网关数据模型、约束常量与平台名称归一化。"""
from __future__ import annotations

from typing import Dict, List, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_PROMPT_CHARS = 200_000
MAX_RESULT_CHARS = 2_000_000
MAX_DAG_STEPS = 32
MAX_RESUMES = 100
DEFAULT_LEASE_SECONDS = 120
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
NAME_PATTERN = r"^[a-zA-Z0-9_-]{1,80}$"

WEB_PROVIDERS: Dict[str, str] = {
    "web_deepseek": "https://chat.deepseek.com/",
    "web_qianwen": "https://www.qianwen.com/",
    "web_kimi": "https://www.kimi.com/",
    "web_doubao": "https://www.doubao.com/",
    "web_yuanbao": "https://yuanbao.tencent.com/",
    "web_gemini": "https://gemini.google.com/",
    "web_chatgpt": "https://chatgpt.com/",
}
LEGACY_NAMES: Dict[str, str] = {
    **{k.removeprefix("web_"): k for k in WEB_PROVIDERS},
    "qwen": "web_qianwen",
    "web_qwen": "web_qianwen",
}


def normalize_provider(name: str) -> str:
    lowered = str(name or "").strip().lower()
    return LEGACY_NAMES.get(lowered, lowered)


class TaskCreate(BaseModel):
    provider: str = Field(min_length=1, max_length=80, pattern=NAME_PATTERN)
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS)
    model: str | None = Field(default=None, max_length=200)
    timeout_seconds: float = Field(default=900, ge=1, le=86_400)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)

    _normalize = field_validator("provider")(normalize_provider)


class RetrySpec(BaseModel):
    timeout_seconds: float = Field(default=900, ge=1, le=86_400)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)


class Claim(BaseModel):
    provider: str = Field(min_length=1, max_length=80)
    worker_id: str = Field(min_length=1, max_length=200)

    _normalize = field_validator("provider")(normalize_provider)


class Lease(BaseModel):
    worker_id: str = Field(min_length=1, max_length=200)
    claim_token: str = Field(min_length=1, max_length=200)


class Completion(Lease):
    result: str = Field(min_length=1, max_length=MAX_RESULT_CHARS)


class Failure(Lease):
    error: str = Field(min_length=1, max_length=10_000)


class AgentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    provider: str = Field(pattern=NAME_PATTERN)
    model: str | None = Field(default=None, max_length=200)
    instructions: str = Field(min_length=1, max_length=20_000)
    output_format: Literal["text", "json"] = "text"
    timeout_seconds: float = Field(default=900, ge=1, le=86_400)


class AgentCreate(AgentSpec):
    id: str = Field(pattern=NAME_PATTERN)


class StepSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=NAME_PATTERN)
    agent_id: str = Field(pattern=NAME_PATTERN)
    task: str = Field(min_length=1, max_length=20_000)
    depends_on: List[str] = Field(default_factory=list, max_length=31)


class RunSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    objective: str = Field(min_length=1, max_length=20_000)
    context: str = Field(default="", max_length=50_000)
    steps: List[StepSpec] = Field(min_length=1, max_length=MAX_DAG_STEPS)
    final_step: str = Field(pattern=NAME_PATTERN)
    timeout_seconds: float = Field(default=1800, ge=1, le=86_400)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def check_graph(self) -> "RunSpec":
        by_id = {step.id: step for step in self.steps}
        if len(by_id) != len(self.steps):
            raise ValueError("步骤 ID 不能重复")
        if self.final_step not in by_id:
            raise ValueError("final_step 必须引用一个步骤")
        for step in self.steps:
            if len(set(step.depends_on)) != len(step.depends_on):
                raise ValueError("依赖不能重复")
            if any(dep not in by_id for dep in step.depends_on):
                raise ValueError("依赖引用了不存在的步骤")

        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(step_id: str) -> None:
            if step_id in visiting:
                raise ValueError("步骤依赖不能有环")
            if step_id in visited:
                return
            visiting.add(step_id)
            for dep in by_id[step_id].depends_on:
                visit(dep)
            visiting.remove(step_id)
            visited.add(step_id)

        visit(self.final_step)
        if len(visited) != len(by_id):
            raise ValueError("所有步骤必须是 final_step 或其直接、间接依赖")
        return self


class Invocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(min_length=1, max_length=20_000)
    context: str = Field(default="", max_length=50_000)
    timeout_seconds: float = Field(default=1800, ge=1, le=86_400)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)


class ResumeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=120)
    timeout_seconds: float = Field(default=1800, ge=1, le=86_400)
    acknowledge_uncertain: bool = False
