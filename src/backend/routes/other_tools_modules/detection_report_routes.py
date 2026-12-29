# -*- coding: utf-8 -*-
"""检测报告流水线薄路由（/api/other_tools/detection_report/*）。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response

from src.analysis.detection_report import (
    ai_bridge as AB,
    ai_llm_client as ALC,
    animal_knowledge as AK,
    docx_renderer as DR,
    flags_and_summary as FS,
    grouping as GR,
    html_renderer as HR,
    importer as IMP,
    knowledge_contract as KC,
    legacy_migrator as LM,
    pathogen_kb as PK,
    photos as PH,
    project_store as PS,
    sangon_bridge as SB,
)
from src.analysis.detection_report.constants import PHOTO_KINDS, TAGS, now_iso
from src.analysis.detection_report.paths import (
    get_storage_root,
    load_report_config,
    save_report_config,
)
from src.backend.services.other_tools.detection_report_schemas import (
    DetectionReportAiCustomProviderRequest,
    DetectionReportAiLlmRequest,
    DetectionReportAiParseRequest,
    DetectionReportAiProbeRequest,
    DetectionReportAiTaskRequest,
    DetectionReportAiUseReplyRequest,
    DetectionReportAnimalKnowledgeArchiveRequest,
    DetectionReportAnimalKnowledgeSaveRequest,
    DetectionReportAnimalMemoryUpdateRequest,
    DetectionReportApproveKnowledgeRequest,
    DetectionReportConfigRequest,
    DetectionReportDeleteRequest,
    DetectionReportEditsRequest,
    DetectionReportFromSangonRequest,
    DetectionReportGroupPlanRequest,
    DetectionReportLegacyMigrateRequest,
    DetectionReportLoadRequest,
    DetectionReportPhotoMetaUpdateRequest,
    DetectionReportSaveRequest,
)
from src.backend.services.other_tools.sangon_settings import get_sangon_root

logger = logging.getLogger("api.detection_report")
detection_report_router = APIRouter(prefix="/detection_report", tags=["detection_report"])


def _store() -> PS.ProjectStore:
    return PS.ProjectStore(storage_root=get_storage_root())


def _bridge() -> AB.ReplyBridge:
    return AB.ReplyBridge(path=get_storage_root() / "config" / "ai_bridge.json")


def _kb_store() -> AK.Store:
    return AK.get_store(get_storage_root() / "knowledge" / "animal_library.json")


def _providers() -> List[Dict[str, str]]:
    cfg = load_report_config()
    return AB.list_providers(cfg.get("custom_ai_platforms"))


def _attachment_headers(filename: str) -> Dict[str, str]:
    encoded = quote(filename)
    return {
        "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


def _http_err(exc: Exception, status: int = 400) -> HTTPException:
    if status >= 500:
        logger.exception("检测报告接口异常: %s", exc)
    else:
        logger.warning("检测报告请求校验未通过: %s", exc)
    return HTTPException(status_code=status, detail=str(exc))


@detection_report_router.get("/overview")
async def get_overview(project_id: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    store = _store()
    bridge = _bridge()
    pid = project_id if isinstance(project_id, str) and project_id else None
    current = store.load_optional(pid)
    snapshot = store.build_snapshot(current, bridge=bridge)
    return {
        **snapshot,
        "projects": store.list_projects(),
        "config": load_report_config(),
        "tags": TAGS,
        "photo_kinds": PHOTO_KINDS,
        "categories": PK.CATEGORIES,
        "providers": _providers(),
        "bridge": bridge.state(),
        "storage_root": str(get_storage_root()),
    }


@detection_report_router.post("/config")
async def update_config(req: DetectionReportConfigRequest) -> Dict[str, Any]:
    try:
        patch = {k: v for k, v in req.model_dump().items() if v is not None}
        return {"ok": True, "config": save_report_config(patch)}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/demo")
async def load_demo_project() -> Dict[str, Any]:
    try:
        store = _store()
        project = store.load_demo()
        return {**store.build_snapshot(project, bridge=_bridge()), "projects": store.list_projects()}
    except Exception as exc:
        raise _http_err(exc, status=500) from exc


@detection_report_router.post("/projects/load")
async def load_project(req: DetectionReportLoadRequest) -> Dict[str, Any]:
    try:
        store = _store()
        project = store.set_current(req.project_id)
        return {**store.build_snapshot(project, bridge=_bridge()), "projects": store.list_projects()}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/projects/save")
async def save_project(req: DetectionReportSaveRequest) -> Dict[str, Any]:
    try:
        store = _store()
        project = PS.validate_project(req.project, storage_root=get_storage_root())
        old = store.load_optional(project["project_id"])
        host = PK.host_name(project, store=_kb_store())
        old_host = PK.host_name(old, store=_kb_store()) if old else ""
        if req.apply_host_memory and host:
            kb = _kb_store()
            kb.remember(project, host, old=old)
            kb.apply_memory(project, host, old_host=old_host, old=old)
        saved = store.save(project)
        return {**store.build_snapshot(saved, bridge=_bridge()), "projects": store.list_projects()}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/projects/delete")
async def delete_project(req: DetectionReportDeleteRequest) -> Dict[str, Any]:
    try:
        store = _store()
        store.delete_project(req.project_id, req.confirm_suffix)
        current = store.load_optional()
        return {**store.build_snapshot(current, bridge=_bridge()), "projects": store.list_projects()}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/import/table")
async def import_table(
    file: UploadFile = File(...),
    sheet: Optional[str] = Form(default=None),
) -> Any:
    try:
        blob = await file.read()
        filename = file.filename or "import.csv"
        project = IMP.build_project_from_table(blob, filename, sheet=sheet or None)
        store = _store()
        saved = store.save(project)
        return {**store.build_snapshot(saved, bridge=_bridge()), "projects": store.list_projects()}
    except IMP.SheetSelectionError as exc:
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc), "code": "sheet_selection_required", "sheets": exc.sheets},
        )
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/import/annotations")
async def import_annotations(
    file: UploadFile = File(...),
    project_id: Optional[str] = Form(default=None),
) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(project_id)
        blob = await file.read()
        updated = IMP.apply_annotations(current, blob)
        saved = store.save(updated)
        return store.build_snapshot(saved, bridge=_bridge())
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/import/from-sangon")
async def import_from_sangon(req: DetectionReportFromSangonRequest) -> Dict[str, Any]:
    try:
        if req.order_dir:
            target_dir = Path(req.order_dir)
        elif req.order_name:
            base = Path(req.sangon_root) if req.sangon_root else get_sangon_root()
            target_dir = base / req.order_name
        else:
            raise ValueError("请指定生工 16S 订单名称或目录")
        store = _store()
        saved = SB.import_from_sangon_order(target_dir, store=store, species=req.species)
        return {**store.build_snapshot(saved, bridge=_bridge()), "projects": store.list_projects()}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/groups/preview")
async def preview_groups(req: DetectionReportGroupPlanRequest) -> Dict[str, Any]:
    try:
        current = _store().load(req.project_id)
        return GR.plan_groups(current, req.assignments, req.scopes)
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/groups/apply")
async def apply_groups_route(req: DetectionReportGroupPlanRequest) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(req.project_id)
        updated, plan = GR.apply_groups(current, req.assignments, req.scopes)
        updated.setdefault("audit", []).append(
            {"time": now_iso(), "action": "样本命名与合并", "detail": f"调整 {plan['changed_records']} 条记录"}
        )
        saved = store.save(updated)
        return {**store.build_snapshot(saved, bridge=_bridge()), "plan": plan}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/photos/upload")
async def upload_photo(
    file: UploadFile = File(...),
    project_id: Optional[str] = Form(default=None),
    kind: str = Form(default="receipt"),
    caption: str = Form(default=""),
    sample_ids: str = Form(default=""),
) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(project_id)
        raw = await file.read()
        ids = [s.strip() for s in sample_ids.split(",") if s.strip()]
        photo = PH.add_photo_bytes(
            current,
            raw=raw,
            filename=file.filename or "photo.jpg",
            sample_ids=ids,
            kind=kind,
            caption=caption,
            storage_root=get_storage_root(),
        )
        saved = store.save(current)
        return {**store.build_snapshot(saved, bridge=_bridge()), "photo": photo}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.get("/photos/{project_id}/{photo_id}")
async def get_photo(project_id: str, photo_id: str) -> Response:
    try:
        project = _store().load(project_id)
        photo = next((p for p in project.get("photos", []) if p.get("id") == photo_id), None)
        if photo is None:
            raise HTTPException(status_code=404, detail="附图不存在")
        data = PH.read_photo_bytes(project_id, photo, storage_root=get_storage_root())
        return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})
    except HTTPException:
        raise
    except ValueError as exc:
        raise _http_err(exc, status=404) from exc


@detection_report_router.post("/photos/update")
async def update_photo_meta(req: DetectionReportPhotoMetaUpdateRequest) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(req.project_id)
        photo = next((p for p in current.get("photos", []) if p.get("id") == req.photo_id), None)
        if photo is None:
            raise ValueError("附图不存在")
        if req.caption is not None:
            photo["caption"] = req.caption.strip()[:300]
        if req.kind is not None:
            if req.kind not in PHOTO_KINDS:
                raise ValueError("无效的图片类型")
            photo["kind"] = req.kind
        if req.included is not None:
            photo["included"] = bool(req.included)
        if req.sample_ids is not None:
            if any(sid not in current["groups"] for sid in req.sample_ids):
                raise ValueError("关联样本不存在")
            photo["record_ids"] = [r["id"] for r in current["rows"] if r["group"] in req.sample_ids]
        saved = store.save(current)
        return store.build_snapshot(saved, bridge=_bridge())
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.delete("/photos/{project_id}/{photo_id}")
async def remove_photo(project_id: str, photo_id: str) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(project_id)
        if not PH.delete_photo(current, photo_id, storage_root=get_storage_root()):
            raise ValueError("附图不存在")
        saved = store.save(current)
        return store.build_snapshot(saved, bridge=_bridge())
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.get("/literature")
async def get_literature() -> Dict[str, Any]:
    return PK.bibliography()


@detection_report_router.get("/animal-knowledge")
async def get_animal_knowledge() -> Dict[str, Any]:
    data = _kb_store().snapshot()
    return {
        "records": sorted(data.get("records", {}).values(), key=lambda x: str(x.get("updated", "")), reverse=True),
        "memories": sorted(data.get("memories", {}).values(), key=lambda x: str(x.get("updated", "")), reverse=True),
        "revision": data.get("revision", ""),
        "categories": PK.CATEGORIES,
        "hosts": [h["name"] for h in __import__("src.analysis.detection_report.constants", fromlist=["HOSTS"]).HOSTS],
        "tags": TAGS,
    }


@detection_report_router.post("/animal-knowledge/save")
async def save_animal_knowledge(req: DetectionReportAnimalKnowledgeSaveRequest) -> Dict[str, Any]:
    try:
        cat = PK.category({"meta": {"species": req.record.get("host", "")}}, store=_kb_store())
        rec = _kb_store().upsert(req.record, PK.CATEGORIES, str(cat.get("host") or ""))
        return {"ok": True, "record": rec}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/animal-knowledge/archive")
async def archive_animal_knowledge(req: DetectionReportAnimalKnowledgeArchiveRequest) -> Dict[str, Any]:
    try:
        _kb_store().archive_record(req.record_id)
        return {"ok": True}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/animal-knowledge/memory")
async def update_animal_memory(req: DetectionReportAnimalMemoryUpdateRequest) -> Dict[str, Any]:
    try:
        _kb_store().update_memory(req.memory_id, req.tag, req.active, TAGS)
        return {"ok": True}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.get("/ai/prompt")
async def get_ai_prompt(project_id: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    try:
        pid = project_id if isinstance(project_id, str) and project_id else None
        current = _store().load(pid)
        return {
            "prompt": PS.build_ai_prompt(current),
            "template": KC.metadata(),
            "format_errors": KC.check_knowledge(current.get("knowledge", {}), include_references=False),
            "quality_warnings": KC.quality_warnings(current.get("knowledge", {})),
        }
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/ai/parse")
async def parse_ai_reply(req: DetectionReportAiParseRequest) -> Dict[str, Any]:
    try:
        return AB.recognize(req.raw_text, expected_contract=KC.contract(), task_id=req.task_id)
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/ai/llm-generate")
async def llm_generate(req: DetectionReportAiLlmRequest) -> Dict[str, Any]:
    try:
        store = _store()
        bridge = _bridge()
        current = store.load(req.project_id)
        prompt = PS.build_ai_prompt(current)
        task = bridge.create_task(
            project_id=current["project_id"],
            provider_id="llm_api",
            basis=PS.fingerprint(current),
            prompt=prompt,
            expected_contract=KC.contract(),
        )
        result = ALC.generate_knowledge_via_llm(
            prompt=prompt,
            task_id=task["task_id"],
            model=req.model,
            base_url=req.base_url,
        )
        return result
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/ai/task")
async def create_ai_task(req: DetectionReportAiTaskRequest) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(req.project_id)
        prompt = PS.build_ai_prompt(current)
        return _bridge().create_task(
            project_id=current["project_id"],
            provider_id=req.provider_id,
            basis=PS.fingerprint(current),
            prompt=prompt,
            expected_contract=KC.contract(),
        )
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/ai/approve-knowledge")
async def approve_knowledge(req: DetectionReportApproveKnowledgeRequest) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(req.project_id)
        k = dict(req.knowledge)
        if KC.reference_mode(k) == "none":
            KC.omit_references(k)
        else:
            refs = k.get("references")
            review = k.get("source_review")
            if (
                isinstance(refs, list)
                and isinstance(review, dict)
                and isinstance(review.get("items"), list)
                and len(review["items"]) == len(refs)
            ):
                k["source_review"] = {"basis": KC.review_basis(k), "items": review["items"]}
        if req.approve:
            issues = KC.check_knowledge(k, include_references=True)
            if issues:
                raise ValueError("知识段落校验未通过：" + "；".join(issues))
            if not KC.sources_reviewed(k):
                raise ValueError("请先完成参考资料出处与论述支持的双勾选核对")
            k["approved"] = True
            k["basis"] = PS.fingerprint(current)
        else:
            k["approved"] = False
            k["basis"] = ""
        current["knowledge"] = k
        saved = store.save(current)
        return store.build_snapshot(saved, bridge=_bridge())
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/ai/providers/add")
async def add_custom_provider(req: DetectionReportAiCustomProviderRequest) -> Dict[str, Any]:
    from src.core.http_guard import validate_http_url

    try:
        url = req.url.strip()
        if not url.startswith("https://"):
            raise ValueError("自定义 AI 平台必须使用 HTTPS 地址")
        validate_http_url(url)
        name = req.name.strip()
        if not name or len(name) > 40:
            raise ValueError("平台名称须为 1 至 40 字符")
        cfg = load_report_config()
        customs = list(cfg.get("custom_ai_platforms") or [])
        customs.append({"name": name, "url": url})
        save_report_config({"custom_ai_platforms": customs})
        return {"ok": True, "providers": _providers()}
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/ai/bridge/pair")
async def pair_bridge() -> Dict[str, Any]:
    pair = _bridge().pair()
    return {**pair, **_bridge().state()}


@detection_report_router.post("/ai/bridge/heartbeat")
async def bridge_heartbeat(
    x_report_token: Optional[str] = Header(default=None),
    x_qingchi_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    try:
        token = x_report_token or x_qingchi_token or ""
        return _bridge().heartbeat(token)
    except PermissionError as exc:
        raise _http_err(exc, status=401) from exc


@detection_report_router.post("/ai/bridge/capture")
async def bridge_capture(
    request: Request,
    x_report_token: Optional[str] = Header(default=None),
    x_qingchi_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    try:
        token = x_report_token or x_qingchi_token or ""
        payload = await request.json()
        return _bridge().receive(payload, token=token, providers=_providers())
    except PermissionError as exc:
        raise _http_err(exc, status=401) from exc
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.get("/ai/inbox")
async def get_ai_inbox(project_id: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    pid = project_id if isinstance(project_id, str) and project_id else None
    current = _store().load_optional(pid)
    if current is None:
        return {"items": [], "last_seen": ""}
    return _bridge().inbox(current["project_id"], PS.fingerprint(current), expected_contract=KC.contract())


@detection_report_router.post("/ai/use-reply")
async def use_ai_reply(req: DetectionReportAiUseReplyRequest) -> Dict[str, Any]:
    try:
        store = _store()
        bridge = _bridge()
        current = store.load(req.project_id)
        basis = PS.fingerprint(current)
        cfg = bridge.read()
        item = next((x for x in cfg.get("inbox", []) if x["id"] == req.item_id), None)
        if not item:
            raise ValueError("找不到该回复")
        if item.get("project_id") is None and not req.allow_unlinked:
            raise ValueError("该回复没有任务编号，请确认后关联")
        if item.get("project_id") not in (None, current["project_id"]) or (
            item.get("project_id") == current["project_id"] and item.get("basis") != basis
        ):
            raise ValueError("回复对应的数据已变化或属于其他项目，请重新生成")
        rec = AB.recognize(item["text"], expected_contract=KC.contract(), task_id=item.get("task_id") or None)
        if not rec["complete"]:
            raise ValueError("回复未通过固定分段检查：" + "；".join(rec["warnings"]))
        k = dict(current.get("knowledge", {}))
        for key, val in rec["content"].items():
            k[key] = val
        if KC.reference_mode(k) == "none":
            KC.omit_references(k)
        k.update(
            approved=False,
            basis="",
            origin=f"{item['provider']} 自动读回，待审校",
            source_item_id=item["id"],
            source_task_id=item.get("task_id", ""),
            source_mode="ai",
        )
        k.pop("source_review", None)
        current["knowledge"] = k
        saved = store.save(current)
        return store.build_snapshot(saved, bridge=bridge)
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/ai/probe")
async def start_ai_probe(req: DetectionReportAiProbeRequest) -> Dict[str, Any]:
    try:
        provider = next((p for p in _providers() if p["id"] == req.provider_id), None)
        if provider is None:
            raise ValueError("未找到指定 AI 平台")
        return _bridge().queue_probe(provider)
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.get("/ai/probe/{provider_id}")
async def get_ai_probe_state(provider_id: str) -> Dict[str, Any]:
    return _bridge().probe_state(provider_id)


@detection_report_router.get("/ai/extension.zip")
async def download_extension_zip(request: Request) -> Response:
    port = request.url.port or 8765
    pair = _bridge().pair()
    data = _bridge().build_extension_zip(api_port=port, pairing_code=pair["pairing_code"])
    return Response(content=data, media_type="application/zip", headers=_attachment_headers("biostation-ai-extension.zip"))


@detection_report_router.post("/report-edits")
async def save_report_edits(req: DetectionReportEditsRequest) -> Dict[str, Any]:
    try:
        store = _store()
        current = store.load(req.project_id)
        current["report_edits"] = req.edits
        current["summary_manual"] = req.summary_manual
        FS.validate_edits(current)
        saved = store.save(current)
        return store.build_snapshot(saved, bridge=_bridge())
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.get("/preview/html", response_class=HTMLResponse)
async def preview_report_html(
    project_id: Optional[str] = Query(default=None),
    final: bool = Query(default=False),
    edit: bool = Query(default=False),
) -> HTMLResponse:
    try:
        store = _store()
        pid = project_id if isinstance(project_id, str) and project_id else None
        current = store.load(pid)
        if final:
            errs = PS.release_errors(current, bridge=_bridge())
            if errs:
                raise ValueError("未通过审核确认稿发布门禁：" + "；".join(errs))
        html_doc = HR.render_report_html(
            current,
            final=final,
            editing=edit,
            config=load_report_config(),
            storage_root=get_storage_root(),
        )
        return HTMLResponse(content=html_doc, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.get("/export/{fmt}")
async def export_report(
    fmt: str,
    project_id: Optional[str] = Query(default=None),
    final: bool = Query(default=False),
) -> Response:
    try:
        store = _store()
        bridge = _bridge()
        pid = project_id if isinstance(project_id, str) and project_id else None
        current = store.load(pid)
        if final and fmt in ("docx", "html"):
            errs = PS.release_errors(current, bridge=bridge)
            if errs:
                raise ValueError("未通过审核确认稿发布门禁：" + "；".join(errs))
        suffix = "确认稿" if final else "草稿"
        base_name = str(current.get("meta", {}).get("title") or current["project_id"][-8:]).strip()
        if fmt == "docx":
            data = DR.make_docx(
                current,
                final=final,
                config=load_report_config(),
                storage_root=get_storage_root(),
            )
            return Response(
                content=data,
                media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                headers=_attachment_headers(f"{base_name}_{suffix}.docx"),
            )
        if fmt == "html":
            doc = HR.render_report_html(
                current,
                final=final,
                editing=False,
                config=load_report_config(),
                storage_root=get_storage_root(),
            )
            return Response(
                content=doc.encode("utf-8"),
                media_type="text/html; charset=utf-8",
                headers=_attachment_headers(f"{base_name}_{suffix}.html"),
            )
        if fmt == "csv":
            data = PS.export_annotations_csv(current)
            return Response(
                content=data,
                media_type="text/csv; charset=utf-8",
                headers=_attachment_headers(f"{base_name}_标注明细.csv"),
            )
        if fmt == "json":
            import json

            raw = (json.dumps(current, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            return Response(
                content=raw,
                media_type="application/json; charset=utf-8",
                headers=_attachment_headers(f"{base_name}_项目备份.json"),
            )
        raise ValueError(f"不支持的导出格式：{fmt}")
    except ValueError as exc:
        raise _http_err(exc) from exc


@detection_report_router.post("/migrate-legacy")
async def migrate_legacy(req: DetectionReportLegacyMigrateRequest) -> Dict[str, Any]:
    try:
        result = LM.migrate_legacy_directory(req.legacy_dir, target_storage=get_storage_root())
        return {"ok": True, **result, "projects": _store().list_projects()}
    except ValueError as exc:
        raise _http_err(exc) from exc
