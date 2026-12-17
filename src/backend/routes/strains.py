# -*- coding: utf-8 -*-
import logging
import re
import socket
import time
import urllib.error
import urllib.parse
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core import http_guard
from ...core.broadcaster import broadcaster

logger = logging.getLogger("api_server")
router = APIRouter(tags=["Strains & Taxonomy"])

# 性能优化: 内存快照与硬限流
_last_load_time = 0
_cached_data = None
_LOAD_DEBOUNCE_MS = 1500
_LOAD_CACHE_MS = 2500

# ─── 模型定义 ─────────────────────────────────────────

class FreezerRequest(BaseModel):
    data: dict

class RecordRequest(BaseModel):
    data: dict

# ─── 核心逻辑：缓存失效 ────────────────────────────────

def invalidate_cache():
    """彻底清除后端快照缓存与防抖计时器，确保下一次请求命中磁盘最新值而不触发 throttled。"""
    global _cached_data, _last_load_time
    _cached_data = None
    _last_load_time = 0
    logger.info("[Cache] 数据已变更，后端快照与防抖计数已即时失效")

# ─── 菌种数据 CRUD ────────────────────────────────────

@router.get("/api/strain/load")
async def strain_load_all(force: bool = Query(False)):
    """
    性能保卫战：
    1. 内存快照机制，减少磁盘IO压力。
    2. 数据库层已做序列字段脱水优化（load_all_data 不含 sequence），安全全量下发。
    3. 始终附带 total_count 供前端准确显示；force=True 时穿透防抖与缓存直查数据库。
    """
    from ...backend.strain_db import get_strain_db_manager
    from ...utils.system_monitor import log_resources
    
    global _last_load_time, _cached_data
    now = time.time() * 1000
    
    # 命中快照缓存
    if not force and _cached_data is not None and (now - _last_load_time < _LOAD_CACHE_MS):
        logger.info(f"[Cache] 命中内存快照 ({now - _last_load_time:.0f}ms)")
        return _cached_data
    
    # 强制防抖保护
    if not force and (now - _last_load_time < _LOAD_DEBOUNCE_MS):
        logger.warning("[FlowControl] 请求过频且无快照，拦截以防止IO风暴")
        return {"freezers": [], "records": [], "status": "throttled"}

    try:
        start_time = time.time()
        # 记录后端资源情况
        log_resources(force=False)
        
        # 核心数据库操作 (load_all_data 已在 SQL 层排除 sequence/metadata 大字段)
        all_data: dict[str, Any] = get_strain_db_manager().load_all_data()
        elapsed = (time.time() - start_time) * 1000
        
        # 始终附带 total_count，确保前端可以准确报告数据总量
        total_records = all_data.get('records') or []
        all_data['total_count'] = len(total_records)
        
        _cached_data = all_data
        _last_load_time = now
        
        logger.info(f"[Load] 全部加载成功: {len(total_records)}条记录, 耗时{elapsed:.0f}ms")
        return all_data
    except Exception as e:
        logger.error(f"[Error] /api/strain/load 发生异常: {e}")
        return {"freezers": [], "records": [], "success": False, "error": str(e)}

@router.post("/api/strain/freezer")
async def save_freezer(req: FreezerRequest, x_client_id: Optional[str] = Header(None, alias="X-Client-ID")):
    from ...backend.strain_db import get_strain_db_manager
    invalidate_cache()
    success = get_strain_db_manager().save_freezer(req.data)
    if success and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": success}

@router.delete("/api/strain/freezer/{freezer_id}")
async def delete_freezer(freezer_id: str, x_client_id: Optional[str] = Header(None, alias="X-Client-ID")):
    from ...backend.strain_db import get_strain_db_manager
    invalidate_cache()
    success = get_strain_db_manager().delete_freezer(freezer_id)
    if success and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": success}

@router.post("/api/strain/record")
async def save_record(req: RecordRequest, x_client_id: Optional[str] = Header(None, alias="X-Client-ID")):
    from ...backend.strain_db import get_strain_db_manager
    invalidate_cache()
    success = get_strain_db_manager().save_record(req.data)
    if success and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": success}

def _build_strain_preservation_service() -> Any:
    from ...backend.sequence_db import get_sequence_db_manager
    from ...backend.strain_db import get_strain_db_manager
    from ..services.biobank.preservation_service import PreservationService

    strain_mgr = get_strain_db_manager()
    seq_mgr = get_sequence_db_manager()
    return PreservationService(db_path=strain_mgr.db_path, sequence_db=seq_mgr)


def _coerce_sync_remote_flag(raw_value: Any, *, default: bool = True) -> bool:
    if raw_value is None:
        return default
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str):
        return raw_value.strip().lower() not in {"false", "0", "no", "off", ""}
    return bool(raw_value)


async def _finalize_delete_response(
    res: Dict[str, Any],
    x_client_id: Optional[str],
) -> Any:
    if not res.get("success"):
        detail = str(res.get("message") or "菌株记录删除失败")
        return JSONResponse(
            status_code=502,
            content={"status": "error", "detail": detail, **res},
        )
    if int(res.get("deleted_count") or 0) > 0:
        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        if res.get("remote_cleared_codes"):
            await broadcaster.broadcast(
                "data_updated",
                {"module": "biobank_connectors"},
                exclude_id=x_client_id,
            )
    return {"status": "partial" if res.get("partial") else "ok", **res}


@router.delete("/api/strain/record/{record_id}")
async def delete_record(
    record_id: str,
    sync_remote: bool = Query(True),
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    svc = _build_strain_preservation_service()
    res = await run_in_threadpool(
        svc.delete_strain_records_with_remote,
        [record_id],
        sync_remote=sync_remote,
    )
    return await _finalize_delete_response(res, x_client_id)


@router.post("/api/strain/records/delete_batch")
async def delete_records_batch(req: dict, x_client_id: Optional[str] = Header(None, alias="X-Client-ID")):
    raw_ids = req.get("ids", [])
    if not isinstance(raw_ids, list):
        raise HTTPException(status_code=400, detail="ids 必须为数组")
    record_ids = [str(rid).strip() for rid in raw_ids if str(rid or "").strip()]
    sync_remote = _coerce_sync_remote_flag(req.get("sync_remote"), default=True)
    svc = _build_strain_preservation_service()
    res = await run_in_threadpool(
        svc.delete_strain_records_with_remote,
        record_ids,
        sync_remote=sync_remote,
    )
    return await _finalize_delete_response(res, x_client_id)

@router.post("/api/strain/records/batch")
async def save_records_batch(req: dict, x_client_id: Optional[str] = Header(None, alias="X-Client-ID")):
    from ...backend.strain_db import get_strain_db_manager
    invalidate_cache()
    data_list = req.get("data", [])
    success = get_strain_db_manager().save_records_batch(data_list)
    if success and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": success}

@router.post("/api/strain/clear")
async def strain_clear_all(x_client_id: Optional[str] = Header(None, alias="X-Client-ID")):
    from ...backend.strain_db import get_strain_db_manager
    invalidate_cache()
    success = get_strain_db_manager().clear_all()
    if success and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": success}

# ─── 序列、分类学等其它接口逻辑顺延保持不变 (略) ────────────────

@router.post("/api/strain/sequence")
async def save_sequence(req: dict):
    from ...backend.sequence_db import get_sequence_db_manager
    success = get_sequence_db_manager().save_sequence(req)
    return {"success": success}

@router.get("/api/strain/sequences/search")
async def search_sequences(q: str = "", keyword: str = ""):
    from ...backend.sequence_db import get_sequence_db_manager
    term = (q or keyword).strip()
    if not term:
        return []
    return get_sequence_db_manager().search_sequences(term) or []

@router.get("/api/strain/sequences/{sample_id}")
async def load_sequences_by_sample(sample_id: str):
    from ...backend.sequence_db import get_sequence_db_manager
    return get_sequence_db_manager().load_sequences_by_sample(sample_id) or []

@router.delete("/api/strain/sequence/{seq_id}")
async def delete_sequence(seq_id: str):
    from ...backend.sequence_db import get_sequence_db_manager
    success = get_sequence_db_manager().delete_sequence(seq_id)
    return {"success": success}

@router.post("/api/strains/import_paths")
async def import_strains_from_paths(req: dict, x_client_id: Optional[str] = Header(None, alias="X-Client-ID")):
    """支持通过物理路径批量导入菌种 (复用 Common 上传后的暂存路径)"""
    from ...utils.file_handler import FileHandler
    from ...backend.strain_db import get_strain_db_manager
    from ...backend.services.biobank.strain_sheet_normalizer import normalize_sample_type
    
    paths = req.get("paths", [])
    if not paths:
        return {"success": False, "error": "未提供有效路径"}
    raw_sample_type = req.get("sampleType") or req.get("sample_type") or ""
    normalized_type = normalize_sample_type(str(raw_sample_type), default="Bacteria") if raw_sample_type else None
    
    fh = FileHandler()
    db = get_strain_db_manager()
    
    try:
        invalidate_cache()
        # 收集所有序列到列表，统一批量写入，避免逐条事务造成的 I/O 风暴
        batch_records = []
        now_str = time.strftime('%Y-%m-%d %H:%M:%S')
        for p in paths:
            # 使用 FileHandler 的迭代读取功能 (支持 ZIP/GZ/ABI)
            for seq_info in fh.read_fasta_file_iter(p):
                seq_id = str(seq_info.get("id") or "")
                desc = str(seq_info.get("description", "") or "")
                inferred_type = normalized_type or (
                    "Phage" if ("phage" in desc.lower() or "噬菌体" in desc) else "Bacteria"
                )
                batch_records.append({
                    "id": seq_id,
                    "name": str(seq_info.get("name") or seq_id),
                    "sampleCode": seq_id,
                    "sampleType": inferred_type,
                    "species": desc,
                    "sequence": seq_info["sequence"],
                    "addedAt": now_str,
                })
        
        count = 0
        if batch_records:
            # 单事务批量写入
            success = db.save_records_batch(batch_records)
            if success:
                count = len(batch_records)
        
        if count > 0 and x_client_id:
            await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
            
        return {"success": True, "count": count}
    except Exception as e:
        logger.error(f"批量导入路径失败: {e}")
        return {"success": False, "error": str(e)}


# ─── Phase 3: 噬菌体样本资产详情、宿主谱、分析联动、批次及文本/NCBI 导入 ─────

_MAX_IMPORT_TEXT_BYTES = 50 * 1024 * 1024
_VALID_SEQ_RE = re.compile(r"^[A-Za-z*-]+$")
_NCBI_ACCESSION_RE = re.compile(r"^[A-Za-z]{1,6}_?[0-9]{4,12}(\.[0-9]{1,3})?$")
_ALLOWED_NCBI_DBS = {"nuccore", "nucleotide", "protein"}
_NCBI_EFETCH_ENDPOINT = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


class TextImportRequest(BaseModel):
    text: Optional[str] = None
    sequence_text: Optional[str] = None
    content: Optional[str] = None
    name: Optional[str] = None
    sampleType: Optional[str] = None
    sample_type: Optional[str] = None
    seqType: Optional[str] = None
    seq_type: Optional[str] = None
    sequenceType: Optional[str] = None
    sequence_type: Optional[str] = None
    species: Optional[str] = None
    strain: Optional[str] = None
    host: Optional[str] = None
    source: Optional[str] = None
    accession: Optional[str] = None
    country: Optional[str] = None
    collectionDate: Optional[str] = None
    collection_date: Optional[str] = None
    freezerId: Optional[str] = None
    freezer_id: Optional[str] = None
    shelfId: Optional[str] = None
    shelf_id: Optional[str] = None
    cabinetId: Optional[str] = None
    cabinet_id: Optional[str] = None
    drawerId: Optional[str] = None
    drawer_id: Optional[str] = None
    boxId: Optional[str] = None
    box_id: Optional[str] = None
    posCode: Optional[str] = None
    pos_code: Optional[str] = None
    position: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class NcbiImportRequest(BaseModel):
    accession: str
    db: str = "nuccore"
    name: Optional[str] = None
    sampleType: Optional[str] = None
    sample_type: Optional[str] = None
    seqType: Optional[str] = None
    seq_type: Optional[str] = None
    host: Optional[str] = None
    source: Optional[str] = None
    freezerId: Optional[str] = None
    freezer_id: Optional[str] = None
    posCode: Optional[str] = None
    pos_code: Optional[str] = None
    position: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


def _unwrap_payload(req: Dict[str, Any]) -> Dict[str, Any]:
    nested = req.get("data")
    if isinstance(nested, dict):
        return nested
    return req


def _compute_gc(sequence: str) -> Optional[float]:
    if not sequence:
        return None
    atgc = sum(1 for ch in sequence if ch in {"A", "T", "U", "G", "C"})
    if atgc == 0:
        return None
    gc = sum(1 for ch in sequence if ch in {"G", "C"})
    return round((gc / atgc) * 100.0, 2)


def _parse_sequence_text(raw_text: str, default_name: Optional[str] = None) -> List[Dict[str, str]]:
    """安全解析 FASTA 或纯序列文本并验证字符合法性。"""
    cleaned_raw = (raw_text or "").strip()
    if not cleaned_raw:
        raise ValueError("序列文本不能为空")
    if len(cleaned_raw.encode("utf-8")) > _MAX_IMPORT_TEXT_BYTES:
        raise ValueError("输入文本超出 50MB 限制")

    lines = [ln.strip() for ln in cleaned_raw.splitlines() if ln.strip()]
    has_fasta_header = any(ln.startswith(">") for ln in lines)
    entries: List[Dict[str, str]] = []

    if has_fasta_header:
        current_header: Optional[str] = None
        seq_parts: List[str] = []
        for ln in lines:
            if ln.startswith(">"):
                if current_header is not None:
                    entries.append({"header": current_header, "sequence": "".join(seq_parts)})
                current_header = ln[1:].strip()
                seq_parts = []
            else:
                if current_header is None:
                    raise ValueError("FASTA 首行必须以 '>' 开头")
                seq_parts.append(re.sub(r"\s+", "", ln))
        if current_header is not None:
            entries.append({"header": current_header, "sequence": "".join(seq_parts)})
    else:
        entries.append(
            {
                "header": (default_name or "").strip() or "Imported_Seq_1",
                "sequence": re.sub(r"\s+", "", "".join(lines)),
            }
        )

    parsed: List[Dict[str, str]] = []
    for idx, entry in enumerate(entries, start=1):
        header = entry["header"]
        seq = entry["sequence"].upper()
        if not seq:
            raise ValueError(f"第 {idx} 条序列内容为空")
        if not _VALID_SEQ_RE.match(seq):
            raise ValueError(f"第 {idx} 条序列包含非法字符，仅允许标准字母、'*' 与 '-'")
        parts = header.split(None, 1)
        seq_id = parts[0] if parts else f"Imported_Seq_{idx}"
        desc = parts[1].strip() if len(parts) > 1 else ""
        parsed.append({"name": seq_id, "description": desc, "sequence": seq})
    return parsed


def _persist_imported_entries(
    entries: List[Dict[str, str]],
    *,
    sample_type: str,
    seq_type: str,
    species: Optional[str] = None,
    strain: Optional[str] = None,
    host: Optional[str] = None,
    source: Optional[str] = None,
    accession: Optional[str] = None,
    country: Optional[str] = None,
    collection_date: Optional[str] = None,
    freezer_id: Optional[str] = None,
    shelf_id: Optional[str] = None,
    cabinet_id: Optional[str] = None,
    drawer_id: Optional[str] = None,
    box_id: Optional[str] = None,
    position: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    explicit_name: Optional[str] = None,
) -> Dict[str, Any]:
    from ...backend.sequence_db import get_sequence_db_manager
    from ...backend.strain_db import get_strain_db_manager

    strain_db = get_strain_db_manager()
    seq_db = get_sequence_db_manager()
    now_iso = datetime.now().isoformat()

    records_to_save: List[Dict[str, Any]] = []
    sequences_to_save: List[Dict[str, Any]] = []

    for idx, item in enumerate(entries):
        sample_id = f"smp_{uuid.uuid4().hex[:12]}"
        seq_id = f"seq_{uuid.uuid4().hex[:12]}"
        rec_name = explicit_name.strip() if (explicit_name and len(entries) == 1) else item["name"]
        seq_str = item["sequence"]
        seq_len = len(seq_str)
        gc_val = _compute_gc(seq_str)

        rec_payload: Dict[str, Any] = {
            "id": sample_id,
            "name": rec_name,
            "accession": accession or (item["name"] if accession is None and "." in item["name"] else None),
            "species": species or item["description"] or "",
            "strain": strain or "",
            "sampleType": sample_type,
            "sequenceType": seq_type,
            "source": source or "",
            "host": host or "",
            "collectionDate": collection_date,
            "freezerId": freezer_id,
            "shelfId": shelf_id,
            "cabinetId": cabinet_id,
            "drawerId": drawer_id,
            "boxId": box_id,
            "position": position,
            "sampleCode": f"{sample_id}_{idx + 1}",
            "sequence": seq_str,
            "country": country,
            "metadata": dict(metadata or {}),
            "addedAt": now_iso,
        }
        seq_payload: Dict[str, Any] = {
            "id": seq_id,
            "sampleId": sample_id,
            "sampleCode": rec_payload["sampleCode"],
            "seqType": seq_type,
            "title": f"{rec_name} {item['description']}".strip(),
            "sequence": seq_str,
            "seqLen": seq_len,
            "gcContent": gc_val,
            "metadata": {"source": source or "import", "accession": rec_payload["accession"]},
            "addedAt": now_iso,
            "createdAt": now_iso,
        }
        records_to_save.append(rec_payload)
        sequences_to_save.append(seq_payload)

    invalidate_cache()
    if not strain_db.save_records_batch(records_to_save):
        raise RuntimeError("写入样本主库失败")
    for seq_item in sequences_to_save:
        if not seq_db.save_sequence(seq_item):
            raise RuntimeError("写入序列库失败")

    return {
        "records": records_to_save,
        "sequences": sequences_to_save,
    }


def _fetch_ncbi_fasta_sync(accession: str, db_name: str) -> str:
    """使用 http_guard.safe_urlopen 从 NCBI E-utilities 获取 FASTA 文本。"""
    clean_acc = accession.strip()
    if not _NCBI_ACCESSION_RE.match(clean_acc):
        raise ValueError(f"非法的 NCBI Accession 格式: {accession}")
    clean_db = (db_name or "nuccore").strip().lower()
    if clean_db not in _ALLOWED_NCBI_DBS:
        raise ValueError(f"不支持的 NCBI 数据库类型: {db_name}")

    query = urllib.parse.urlencode(
        {
            "db": clean_db,
            "id": clean_acc,
            "rettype": "fasta",
            "retmode": "text",
        }
    )
    url = f"{_NCBI_EFETCH_ENDPOINT}?{query}"
    req = http_guard.build_safe_request(
        url,
        headers={"User-Agent": "NCBIBioStation/3.0"},
        method="GET",
    )
    with http_guard.safe_urlopen(req, timeout=20.0) as resp:
        raw_bytes: bytes = resp.read()
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    if not text or ">" not in text:
        raise LookupError(f"NCBI 未返回有效 FASTA 序列: {clean_acc}")
    return text


@router.get("/api/strain/record/{record_id}")
async def get_strain_record_detail(record_id: str):
    """获取单条样本完整详情（含关联序列与宿主谱/联动/批次统计）。"""
    from ...backend.sequence_db import get_sequence_db_manager
    from ...backend.strain_db import get_strain_db_manager

    strain_db = get_strain_db_manager()
    record = await run_in_threadpool(strain_db.get_record_by_id, record_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"样本记录不存在: {record_id}")

    sequences = await run_in_threadpool(get_sequence_db_manager().load_sequences_by_sample, record_id)
    counts = await run_in_threadpool(strain_db.get_record_related_counts, record_id)

    payload = dict(record)
    if not payload.get("sequence") and sequences:
        payload["sequence"] = sequences[0].get("sequence")
    payload["sequences"] = sequences
    payload["sequence_count"] = len(sequences)
    payload["assay_count"] = counts["assay_count"]
    payload["batch_count"] = counts["batch_count"]
    payload["link_count"] = counts["link_count"]
    return payload


@router.get("/api/strain/assays")
async def list_host_assays(
    phage_sample_id: Optional[str] = None,
    host_name: Optional[str] = None,
):
    from ...backend.strain_db import get_strain_db_manager

    items = await run_in_threadpool(
        get_strain_db_manager().list_host_assays,
        phage_sample_id,
        host_name,
    )
    return {"items": items, "total": len(items)}


@router.get("/api/strain/assays/matrix")
async def get_host_assay_matrix(
    metric: str = "lysis_score",
    phage_ids: Optional[List[str]] = Query(None),
):
    from ...backend.strain_db import get_strain_db_manager

    expanded_ids: List[str] = []
    for item in phage_ids or []:
        for part in item.split(","):
            if part.strip():
                expanded_ids.append(part.strip())

    try:
        return await run_in_threadpool(
            get_strain_db_manager().build_host_matrix,
            expanded_ids or None,
            metric,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/strain/assays")
async def upsert_host_assay(
    req: Dict[str, Any],
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    from ...backend.strain_db import get_strain_db_manager

    payload = _unwrap_payload(req)
    saved = await run_in_threadpool(get_strain_db_manager().upsert_host_assay, payload)
    if saved is None:
        raise HTTPException(status_code=400, detail="保存宿主谱测定失败：请提供有效的 phage_sample_id 与 host_name")
    if x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": True, "item": saved}


@router.delete("/api/strain/assays/{assay_id}")
async def delete_host_assay(
    assay_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    from ...backend.strain_db import get_strain_db_manager

    deleted = await run_in_threadpool(get_strain_db_manager().delete_host_assay, assay_id)
    if deleted and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": deleted, "id": assay_id}


@router.get("/api/strain/linkable-tasks")
async def list_linkable_analysis_tasks(
    module: Optional[str] = None,
    sample_id: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 200,
):
    """列出全项目可关联的已完成生信分析任务（支持按样本编号匹配度置顶推荐）。"""
    from ...backend.services.biobank.genomic_bridge import BiobankGenomicBridge

    items = await run_in_threadpool(
        lambda: BiobankGenomicBridge().list_linkable_tasks(
            limit=max(1, min(500, int(limit))),
            module=module,
            sample_id=sample_id,
            query=query,
        )
    )
    return {"items": items, "total": len(items)}


@router.get("/api/strain/links")
async def list_analysis_links(
    sample_id: Optional[str] = None,
    module: Optional[str] = None,
    task_id: Optional[str] = None,
):
    from ...backend.strain_db import get_strain_db_manager

    items = await run_in_threadpool(
        get_strain_db_manager().list_analysis_links,
        sample_id,
        module,
        task_id,
    )
    return {"items": items, "total": len(items)}


def _refresh_genomic_feature_for_link(sample_id: Optional[str], module: Optional[str]) -> None:
    """关联注释或结构分析任务后，在路由层轻量增量刷新该单株尾丝与防御特征缓存。"""
    sid = str(sample_id or "").strip()
    mod = str(module or "").strip().lower()
    if not sid or mod not in {"annotation", "phage_structure"}:
        return
    try:
        from ...backend.services.biobank.genomic_features import GenomicFeatureService

        GenomicFeatureService().refresh_sample_feature(sid)
    except Exception as exc:
        logger.debug("刷新样本 %s 基因组特征缓存失败（已忽略）: %s", sid, exc)


@router.post("/api/strain/links")
async def upsert_analysis_link(
    req: Dict[str, Any],
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    from ...backend.strain_db import get_strain_db_manager

    payload = _unwrap_payload(req)
    saved = await run_in_threadpool(get_strain_db_manager().upsert_analysis_link, payload)
    if saved is None:
        raise HTTPException(status_code=400, detail="保存分析联动失败：请提供 sample_id、module 与 task_id")
    await run_in_threadpool(
        _refresh_genomic_feature_for_link,
        saved.get("sample_id"),
        saved.get("module"),
    )
    if x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, "item": saved}


@router.delete("/api/strain/links/{link_id}")
async def delete_analysis_link(
    link_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    from ...backend.strain_db import get_strain_db_manager

    def _delete_and_refresh() -> bool:
        mgr = get_strain_db_manager()
        existing = next((it for it in mgr.list_analysis_links() if str(it.get("id")) == str(link_id)), None)
        deleted_ok = mgr.delete_analysis_link(link_id)
        if deleted_ok and existing:
            _refresh_genomic_feature_for_link(existing.get("sample_id"), existing.get("module"))
        return deleted_ok

    deleted = await run_in_threadpool(_delete_and_refresh)
    if deleted and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": deleted, "id": link_id}


@router.get("/api/strain/batches/{sample_id}")
async def list_sample_batches(sample_id: str):
    from ...backend.strain_db import get_strain_db_manager

    items = await run_in_threadpool(get_strain_db_manager().list_sample_batches, sample_id)
    return {"items": items, "total": len(items)}


@router.post("/api/strain/batches")
async def upsert_sample_batch(
    req: Dict[str, Any],
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    from ...backend.strain_db import get_strain_db_manager

    payload = _unwrap_payload(req)
    saved = await run_in_threadpool(get_strain_db_manager().upsert_sample_batch, payload)
    if saved is None:
        raise HTTPException(status_code=400, detail="保存样本批次失败：请提供 sample_id 与 batch_code")
    if x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": True, "item": saved}


@router.delete("/api/strain/batches/{batch_id}")
async def delete_sample_batch(
    batch_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    from ...backend.strain_db import get_strain_db_manager

    deleted = await run_in_threadpool(get_strain_db_manager().delete_sample_batch, batch_id)
    if deleted and x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    return {"success": deleted, "id": batch_id}


@router.post("/api/strain/import_text")
async def import_strain_from_text(
    req: TextImportRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    """安全解析 FASTA 或纯序列文本并同步落库样本主表与序列库。"""
    raw_text = req.text or req.sequence_text or req.content or ""
    try:
        entries = _parse_sequence_text(raw_text, default_name=req.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    from ...backend.services.biobank.strain_sheet_normalizer import normalize_sample_type

    sample_type = normalize_sample_type(req.sampleType or req.sample_type or "Phage", default="Phage")
    seq_type = (req.seqType or req.seq_type or req.sequenceType or req.sequence_type or "WGS").strip()
    position = req.posCode or req.pos_code or req.position
    try:
        persisted = await run_in_threadpool(
            _persist_imported_entries,
            entries,
            sample_type=sample_type,
            seq_type=seq_type,
            species=req.species,
            strain=req.strain,
            host=req.host,
            source=req.source or "text_import",
            accession=req.accession,
            country=req.country,
            collection_date=req.collectionDate or req.collection_date,
            freezer_id=req.freezerId or req.freezer_id,
            shelf_id=req.shelfId or req.shelf_id,
            cabinet_id=req.cabinetId or req.cabinet_id,
            drawer_id=req.drawerId or req.drawer_id,
            box_id=req.boxId or req.box_id,
            position=position,
            metadata=req.metadata,
            explicit_name=req.name,
        )
    except Exception as exc:
        logger.error("文本序列导入失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"导入样本序列失败: {exc}") from exc

    if x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)

    return {
        "success": True,
        "count": len(persisted["records"]),
        "records": persisted["records"],
        "sequences": persisted["sequences"],
    }


@router.post("/api/strain/import_ncbi")
async def import_strain_from_ncbi(
    req: NcbiImportRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
):
    """通过 Accession 白名单校验并借助 http_guard 请求 NCBI E-utilities 落库。"""
    clean_acc = (req.accession or "").strip()
    try:
        fasta_text = await run_in_threadpool(_fetch_ncbi_fasta_sync, clean_acc, req.db)
        entries = _parse_sequence_text(fasta_text, default_name=req.name or clean_acc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TimeoutError, socket.timeout) as exc:
        logger.warning("请求 NCBI 超时 (%s): %s", clean_acc, exc)
        raise HTTPException(status_code=504, detail=f"请求 NCBI 超时: {exc}") from exc
    except urllib.error.HTTPError as exc:
        logger.warning("NCBI 返回 HTTP 错误 (%s): %s", clean_acc, exc)
        raise HTTPException(status_code=502, detail=f"NCBI 服务异常 (HTTP {exc.code})") from exc
    except (urllib.error.URLError, OSError) as exc:
        logger.warning("请求 NCBI 网络异常 (%s): %s", clean_acc, exc)
        raise HTTPException(status_code=502, detail=f"请求 NCBI 网络失败: {exc}") from exc

    from ...backend.services.biobank.strain_sheet_normalizer import normalize_sample_type

    sample_type = normalize_sample_type(req.sampleType or req.sample_type or "Phage", default="Phage")
    seq_type = (req.seqType or req.seq_type or "WGS").strip()
    position = req.posCode or req.pos_code or req.position
    try:
        persisted = await run_in_threadpool(
            _persist_imported_entries,
            entries,
            sample_type=sample_type,
            seq_type=seq_type,
            host=req.host,
            source=req.source or "NCBI",
            accession=clean_acc,
            freezer_id=req.freezerId or req.freezer_id,
            position=position,
            metadata=req.metadata,
            explicit_name=req.name,
        )
    except Exception as exc:
        logger.error("NCBI 导入落库失败 (%s): %s", clean_acc, exc)
        raise HTTPException(status_code=500, detail=f"NCBI 序列落库失败: {exc}") from exc

    if x_client_id:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)

    return {
        "success": True,
        "accession": clean_acc,
        "count": len(persisted["records"]),
        "record": persisted["records"][0],
        "sequence": persisted["sequences"][0],
        "records": persisted["records"],
        "sequences": persisted["sequences"],
    }
