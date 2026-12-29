# -*- coding: utf-8 -*-
"""检测报告流水线路由 Pydantic 请求模型定义。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class DetectionReportConfigRequest(BaseModel):
    org_header: Optional[str] = None
    footer_copyright: Optional[str] = None
    default_method: Optional[str] = None
    default_database: Optional[str] = None
    ai_channel: Optional[str] = None
    llm_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    custom_ai_platforms: Optional[List[Dict[str, str]]] = None


class DetectionReportSaveRequest(BaseModel):
    project: Dict[str, Any]
    apply_host_memory: bool = True


class DetectionReportLoadRequest(BaseModel):
    project_id: str


class DetectionReportDeleteRequest(BaseModel):
    project_id: str
    confirm_suffix: str


class DetectionReportGroupPlanRequest(BaseModel):
    project_id: Optional[str] = None
    assignments: Dict[str, str]
    scopes: Dict[str, str] = Field(default_factory=dict)


class DetectionReportAddNoGrowthGroupsRequest(BaseModel):
    project_id: Optional[str] = None
    group_ids: List[str]
    category: str = ""
    pond: str = ""
    phase: str = "待确认"
    scope: str = "include"
    note: str = ""


class DetectionReportRemoveGroupRequest(BaseModel):
    project_id: Optional[str] = None
    group_id: str


class DetectionReportPhotoMetaUpdateRequest(BaseModel):
    project_id: Optional[str] = None
    photo_id: str
    caption: Optional[str] = None
    kind: Optional[str] = None
    included: Optional[bool] = None
    sample_ids: Optional[List[str]] = None
    crop: Optional[Dict[str, float]] = None
    width_cm: Optional[float] = None
    height_cm: Optional[float] = None


class DetectionReportPhotoRotateRequest(BaseModel):
    project_id: Optional[str] = None
    photo_id: str
    angle: int


class DetectionReportEditsRequest(BaseModel):
    project_id: Optional[str] = None
    edits: Dict[str, Dict[str, str]] = Field(default_factory=dict)
    summary_manual: Dict[str, Any] = Field(default_factory=dict)


class DetectionReportApproveKnowledgeRequest(BaseModel):
    project_id: Optional[str] = None
    knowledge: Dict[str, Any]
    approve: bool = True


class DetectionReportAiParseRequest(BaseModel):
    project_id: Optional[str] = None
    raw_text: str
    task_id: Optional[str] = None


class DetectionReportAiTaskRequest(BaseModel):
    project_id: Optional[str] = None
    provider_id: str = "deepseek"


class DetectionReportAiLlmRequest(BaseModel):
    project_id: Optional[str] = None
    model: Optional[str] = None
    base_url: Optional[str] = None


class DetectionReportAiUseReplyRequest(BaseModel):
    project_id: Optional[str] = None
    item_id: str
    allow_unlinked: bool = False


class DetectionReportAiProbeRequest(BaseModel):
    provider_id: str


class DetectionReportAiCustomProviderRequest(BaseModel):
    name: str
    url: str


class DetectionReportAnimalKnowledgeSaveRequest(BaseModel):
    record: Dict[str, Any]


class DetectionReportAnimalKnowledgeArchiveRequest(BaseModel):
    record_id: str


class DetectionReportAnimalMemoryUpdateRequest(BaseModel):
    memory_id: str
    tag: str
    active: bool = True


class DetectionReportFromSangonRequest(BaseModel):
    order_dir: Optional[str] = None
    order_name: Optional[str] = None
    sangon_root: Optional[str] = None
    species: str = ""


class DetectionReportGatewayGenerateRequest(BaseModel):
    project_id: Optional[str] = None
    provider: str = "http_default"
    model: Optional[str] = None
    timeout_seconds: float = 120.0


class DetectionReportCollabRequest(BaseModel):
    project_id: Optional[str] = None
    draft_provider: str = "http_default"
    review_provider: str = "http_default"
    draft_model: Optional[str] = None
    review_model: Optional[str] = None
    timeout_seconds: float = 240.0


class DetectionReportCollabResumeRequest(BaseModel):
    acknowledge_uncertain: bool = False
    idempotency_key: Optional[str] = None
