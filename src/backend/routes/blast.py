
import os
import logging
import gc
import time
import zipfile
import shutil
import re
from pathlib import Path
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List, Any
from Bio.Blast import NCBIXML
from Bio import SeqIO
from ...core.blast_utils import parse_blast_csv, select_consensus_hit
from ...core.path_guard import resolve_allowed_read_file, resolve_safe_child

# 获取项目根目录 (相对于 src/backend/routes/)
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent

logger = logging.getLogger("api_server")
router = APIRouter(tags=["BLAST"])

# ─── 模型定义 ─────────────────────────────────────────

class BlastJobRequest(BaseModel):
    query: Optional[str] = None
    files: Optional[List[str]] = None
    program: str = "auto"
    database: str = "nt"
    evalue: float = 0.05
    hitlist_size: int = 50
    task_name: Optional[str] = None
    auto_backfill_task_id: Optional[str] = None

class RenameRequest(BaseModel):
    new_name: str

class VisDataRequest(BaseModel):
    xml_path: str
    sort_mode: Optional[str] = "evalue"
    query_id: Optional[str] = None

class MakeDbRequest(BaseModel):
    input_file: str
    db_type: str  # 'nucl' or 'prot'
    title: str
    out_name: Optional[str] = None

class ProcessBlastFilesRequest(BaseModel):
    paths: List[str]

class TreeBatchBlastRequest(BaseModel):
    seq_ids: List[str]
    source_rel_path: str

# ─── 任务生命周期 ─────────────────────────────────────

@router.post("/api/blast/run")
async def run_blast_job(req: BlastJobRequest):
    from ...blast.manager import get_blast_manager
    try:
        params = req.model_dump(exclude_none=True)
        task_id = get_blast_manager().create_task(params)
        return {"status": "started", "task_id": task_id}
    except Exception as exc:
        logger.warning("进化树批量发起 BLAST 比对失败: %s", exc)
        return {"status": "error", "error": str(exc)}

@router.post("/api/blast/stop/{task_id}")
async def stop_blast(task_id: str):
    from ...blast.manager import get_blast_manager
    get_blast_manager().stop_task(task_id)
    return {"status": "stopped"}

@router.post("/api/blast/pause/{task_id}")
async def pause_blast(task_id: str):
    from ...blast.manager import get_blast_manager
    get_blast_manager().pause_task(task_id)
    return {"status": "paused"}

@router.post("/api/blast/resume/{task_id}")
async def resume_blast(task_id: str):
    from ...blast.manager import get_blast_manager
    get_blast_manager().resume_task(task_id)
    return {"status": "resumed"}

@router.get("/api/blast/status/{task_id}")
async def get_task_status(task_id: str):
    from ...blast.manager import get_blast_manager
    return get_blast_manager().get_task_status(task_id) or {}

def _get_optional_phagescope_index() -> Optional[Any]:
    """按需返回本地 PhageScope 2.1 SQLite 索引，无库或旧库时静默返回 None。"""
    try:
        from ...core.bio_services.phagescope_index import PhageScopeIndex
        from ...workbench.models.tool_config import ToolConfig

        ps_dir = ToolConfig.get_db_dir("phagescope")
        if not ps_dir:
            return None
        idx = PhageScopeIndex(Path(ps_dir))
        return idx if idx.has_sqlite() else None
    except Exception as exc:
        logger.debug("跳过 BLAST PhageScope 索引加载: %s", exc)
        return None


@router.get("/api/blast/results/{task_id}")
async def get_task_results(task_id: str):
    from ...blast.manager import get_blast_manager
    results = get_blast_manager().get_task_results(task_id)
    ps_idx = _get_optional_phagescope_index()
    for res in results:
        if 'csv_file' in res and os.path.exists(res['csv_file']):
            top_hits = parse_blast_csv(res['csv_file'], limit=50)
            best_hit = select_consensus_hit(top_hits)
            if best_hit:
                if ps_idx is not None:
                    try:
                        best_hit = ps_idx.enrich_blast_hit(best_hit)
                    except Exception as exc:
                        logger.debug("BLAST 命中补充 PhageScope 分类失败: %s", exc)
                res['data'] = [best_hit]
                if res.get('status') == 'pending':
                    res['status'] = 'completed'
            else:
                res['data'] = []
    return results

# ─── 任务库操作 ───────────────────────────────────────

@router.get("/api/blast/tasks")
async def get_all_tasks():
    from ...blast.manager import get_blast_manager
    return get_blast_manager().list_tasks() or []

@router.post("/api/blast/clear")
async def clear_all_history():
    from ...blast.manager import get_blast_manager
    get_blast_manager().clear_history()
    gc.collect()
    return {"status": "cleared"}

@router.delete("/api/blast/task/{task_id}")
async def delete_task(task_id: str):
    from ...blast.manager import get_blast_manager
    success, failed_path = get_blast_manager().delete_task(task_id)
    return {"success": success, "failed_path": failed_path}

@router.post("/api/blast/rename/{task_id}")
async def rename_task(task_id: str, req: RenameRequest):
    from ...blast.manager import get_blast_manager
    get_blast_manager().rename_task(task_id, req.new_name)
    return {"status": "renamed"}

def _allowed_blast_read_roots() -> List[Path]:
    return [
        PROJECT_ROOT / "results",
        PROJECT_ROOT / "data",
        PROJECT_ROOT / "storage",
        PROJECT_ROOT / "temp",
    ]


@router.get("/api/blast/detailed/{csv_path:path}")
async def get_detailed_results(csv_path: str):
    try:
        safe_csv = resolve_allowed_read_file(
            csv_path,
            _allowed_blast_read_roots(),
            project_root=PROJECT_ROOT,
            allowed_exts=(".csv", ".tsv", ".txt"),
        )
    except ValueError as exc:
        logger.warning("拦截非法 BLAST 详情路径请求 (%r): %s", csv_path, exc)
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return parse_blast_csv(str(safe_csv), limit=None)

# ─── 测序文件高级预处理 ───────────────────────────────

@router.post("/api/blast/process_files")
async def process_blast_files(req: ProcessBlastFilesRequest):
    """处理 BLAST 上传文件：解压缩并基于优先级去重"""
    extracted_root = PROJECT_ROOT / "results" / "extracted"
    extracted_root.mkdir(parents=True, exist_ok=True)
    session_dir = extracted_root / f"staged_{int(time.time())}_{os.getpid()}"
    session_dir.mkdir(parents=True, exist_ok=True)
    
    input_paths = []
    valid_exts = {'.fasta', '.fas', '.fa', '.seq', '.txt', '.fna', '.ab1', '.abi'}
    priority_cfg = {'.fasta': 10, '.fas': 10, '.fa': 10, '.fna': 10, '.seq': 8, '.txt': 5, '.ab1': 3, '.abi': 3}
    
    try:
        for p_str in req.paths:
            src_path = Path(p_str)
            if not src_path.exists():
                continue
            if src_path.suffix.lower() == '.zip':
                with zipfile.ZipFile(src_path, 'r') as zf:
                    m_map = {}
                    for name in zf.namelist():
                        if name.endswith('/') or '__MACOSX' in name:
                            continue
                        m_path = Path(name)
                        if m_path.suffix.lower() in valid_exts:
                            stem = m_path.stem.lower()
                            prio = priority_cfg.get(m_path.suffix.lower(), 0)
                            if stem not in m_map or prio > m_map[stem][0]:
                                m_map[stem] = (prio, name)
                    for _, name in m_map.values():
                        target = session_dir / Path(name).name
                        with zf.open(name) as s, open(target, 'wb') as t:
                            shutil.copyfileobj(s, t)
                        input_paths.append(str(target.resolve()))
            else:
                input_paths.append(str(src_path.resolve()))
        
        final_map = {}
        for p in input_paths:
            obj = Path(p)
            stem, prio = obj.stem.lower(), priority_cfg.get(obj.suffix.lower(), 0)
            if stem not in final_map or prio > final_map[stem][0]:
                final_map[stem] = (prio, p)
                
        return {"success": True, "paths": [v[1] for v in final_map.values()]}
    except Exception as exc:
        logger.warning("预处理 BLAST 上传文件失败: %s", exc)
        return {"success": False, "error": str(exc)}

# ─── 数据库管理 ───────────────────────────────────────

@router.get("/api/blast/databases")
async def list_databases():
    from ...blast.database_manager import DatabaseManager
    from ..utils.bio_db_manager import bio_db_manager
    
    # 1. 获取用户自建数据库
    user_dbs = DatabaseManager().list_local_databases()
    
    # 2. 获取已就绪的系统级生物数据库
    bio_dbs = []
    for db in bio_db_manager.list_all_status():
        if db.get('installed'):
            bio_dbs.append({
                'name': db.get('db_id'),
                'type': 'nucl',
                'path': db.get('db_id'), # 逻辑路径
                'display_name': f"[系统库] {db.get('name')} ({db.get('version')})"
            })
            
    return user_dbs + bio_dbs

@router.post("/api/blast/database/make")
async def make_database(req: MakeDbRequest):
    from ...blast.database_manager import DatabaseManager
    s, m = DatabaseManager().make_blast_db(req.input_file, req.db_type, req.title, req.out_name)
    return {"success": s, "message": m}

@router.delete("/api/blast/database/{name}")
async def delete_database(name: str):
    from ...blast.database_manager import DatabaseManager
    return {"success": DatabaseManager().delete_database(name)}

# ─── 跨模块联动：从分析树发起比对 ───────────────────────

@router.post("/api/blast/batch_from_tree")
async def batch_blast_from_tree(req: TreeBatchBlastRequest):
    """从进化树工作区发起批量比对，自动查找原始序列"""
    from ...blast.manager import get_blast_manager
    try:
        results_dir = PROJECT_ROOT / "results" / "tree_results"
        try:
            full_path = resolve_safe_child(results_dir, req.source_rel_path, allow_nested=True)
        except ValueError as exc:
            logger.warning("拦截非法进化树批量比对路径 (%r): %s", req.source_rel_path, exc)
            return {"status": "error", "error": f"非法的源文件路径: {exc}"}
        if not full_path.exists():
            safe_name = Path(req.source_rel_path).name
            if not safe_name or safe_name in (".", ".."):
                return {"status": "error", "error": "找不到源文件"}
            matches = list(results_dir.rglob(safe_name))
            if not matches:
                return {"status": "error", "error": "找不到源文件"}
            full_path = matches[0]

        target_file = full_path
        if full_path.is_dir():
            fasta_files = [f for f in full_path.rglob("*") if f.suffix.lower() in ('.fasta', '.fa', '.seq', '.txt') and "aligned" not in f.name.lower()]
            if not fasta_files:
                return {"status": "error", "error": "未找到原始序列"}
            target_file = fasta_files[0]

        sid_set = {sid for sid in req.seq_ids} | {sid.replace(' ', '_') for sid in req.seq_ids} | {sid.replace('_', ' ') for sid in req.seq_ids}
        queries = [f">{rec.id}\n{str(rec.seq)}" for rec in SeqIO.parse(target_file, "fasta") if rec.id.strip() in sid_set or rec.id.strip().replace('_', ' ') in sid_set]

        if not queries:
            return {"status": "error", "error": "未找到匹配序列"}
        
        task_id = get_blast_manager().create_task({"query": "\n".join(queries), "program": "auto", "database": "nt", "task_name": f"Identify_{len(queries)}_Seqs_From_Tree"})
        return {"status": "started", "task_id": task_id}
    except Exception as exc:
        logger.warning("进化树批量发起 BLAST 比对失败: %s", exc)
        return {"status": "error", "error": str(exc)}

# ─── 可视化 ───────────────────────────────────────────

def _find_matching_record(records: List[Any], query_id: Optional[str]) -> Optional[Any]:
    if not records:
        return None
    if not query_id or not query_id.strip():
        return records[0]
    
    qid_clean = query_id.strip()
    qid_safe = re.sub(r'[^a-zA-Z0-9_\-]', '_', qid_clean).lower()

    # 1. 精确匹配
    for r in records:
        r_query = (getattr(r, 'query', '') or '').strip()
        r_qid = (getattr(r, 'query_id', '') or '').strip()
        if qid_clean == r_query or qid_clean == r_qid:
            return r

    # 2. 安全格式化名称精确匹配
    for r in records:
        r_query = (getattr(r, 'query', '') or '').strip()
        r_safe = re.sub(r'[^a-zA-Z0-9_\-]', '_', r_query).lower()
        if qid_safe and r_safe and qid_safe == r_safe:
            return r

    # 3. 包含/子串匹配
    for r in records:
        r_query = (getattr(r, 'query', '') or '').strip()
        if qid_clean in r_query or r_query in qid_clean:
            return r
        r_safe = re.sub(r'[^a-zA-Z0-9_\-]', '_', r_query).lower()
        if qid_safe in r_safe or r_safe in qid_safe:
            return r

    return None

def _parse_xml_matching_record(xml_file: Path, query_id: Optional[str]):
    with open(xml_file, 'r', encoding='utf-8') as f:
        records = list(NCBIXML.parse(f))
    return _find_matching_record(records, query_id)


def _resolve_visualization_record(xml_path_obj: Optional[Path], query_id: Optional[str]):
    target_record = None
    if xml_path_obj and xml_path_obj.exists():
        try:
            target_record = _parse_xml_matching_record(xml_path_obj, query_id)
        except Exception as parse_err:
            logger.warning(f"Failed to parse initial xml {xml_path_obj}: {parse_err}")

    if not target_record and query_id and xml_path_obj:
        xml_parent = xml_path_obj.parent
        if xml_parent.exists() and xml_parent.is_dir():
            safe_id = re.sub(r'[^a-zA-Z0-9_\-]', '_', query_id)
            candidate_single = xml_parent / f"{safe_id}.xml"
            if candidate_single.exists() and candidate_single != xml_path_obj:
                try:
                    target_record = _parse_xml_matching_record(candidate_single, query_id)
                except Exception as _exc:
                    logger.warning("解析指定 Query 的 BLAST XML 可视化记录失败: %s", _exc)

            if not target_record:
                for alt_xml in xml_parent.glob("*.xml"):
                    if alt_xml in (xml_path_obj, candidate_single):
                        continue
                    try:
                        match = _parse_xml_matching_record(alt_xml, query_id)
                        if match:
                            target_record = match
                            break
                    except Exception as _exc:
                        logger.debug("扫描 BLAST 输入文件匹配记录时跳过异常文件: %s", _exc)

    if not target_record and not query_id and xml_path_obj and xml_path_obj.exists():
        try:
            with open(xml_path_obj, 'r', encoding='utf-8') as f:
                records = list(NCBIXML.parse(f))
            if records:
                target_record = records[0]
        except Exception as _exc:
            logger.warning("解析默认 BLAST XML 可视化首条记录失败: %s", _exc)

    return target_record


def _extract_hsp_mismatches(
    q_seq: str,
    s_seq: str,
    midline: str,
    q_start: int,
    s_start: int,
) -> list:
    if not (q_seq and s_seq):
        return []
    mismatches = []
    q_pos = q_start
    s_pos = s_start
    for q_b, s_b, m_c in zip(q_seq, s_seq, midline or q_seq):
        if q_b != s_b or m_c == ' ' or q_b == '-' or s_b == '-':
            m_type = 'insertion' if q_b == '-' else ('deletion' if s_b == '-' else 'snp')
            mismatches.append({
                'q_pos': q_pos,
                's_pos': s_pos,
                'q_base': q_b,
                's_base': s_b,
                'type': m_type,
            })
        if q_b != '-':
            q_pos += 1
        if s_b != '-':
            s_pos += 1
    return mismatches


def _build_visualization_hits(record, sort_mode: Optional[str]) -> list:
    hits = []
    for alignment in record.alignments:
        parsed_hsps = []
        for h in alignment.hsps:
            q_seq = getattr(h, 'query', '') or ''
            s_seq = getattr(h, 'sbjct', '') or ''
            midline = getattr(h, 'match', '') or ''
            mismatches = _extract_hsp_mismatches(q_seq, s_seq, midline, h.query_start, h.sbjct_start)
            identity_ratio = (h.identities / h.align_length) if (h.align_length and h.align_length > 0) else 0
            parsed_hsps.append({
                'query_start': h.query_start,
                'query_end': h.query_end,
                'sbjct_start': h.sbjct_start,
                'sbjct_end': h.sbjct_end,
                'score': float(h.score) if h.score is not None else 0,
                'evalue': float(h.expect) if h.expect is not None else 0,
                'identity': identity_ratio,
                'identity_pct': round(identity_ratio * 100, 2),
                'identities': getattr(h, 'identities', 0),
                'align_length': getattr(h, 'align_length', 0),
                'gaps': getattr(h, 'gaps', 0),
                'mismatch_count': len(mismatches),
                'mismatches': mismatches,
                'query_seq': q_seq,
                'sbjct_seq': s_seq,
                'midline': midline,
            })
        hits.append({
            'title': alignment.title,
            'length': alignment.length,
            'hsps': parsed_hsps,
        })

    if sort_mode == "evalue":
        hits.sort(key=lambda x: min([h['evalue'] for h in x['hsps']] + [1.0]))
    elif sort_mode == "score":
        hits.sort(key=lambda x: max([h['score'] for h in x['hsps']] + [0]), reverse=True)
    elif sort_mode == "start":
        hits.sort(key=lambda x: min([h['query_start'] for h in x['hsps']] + [0]))
    return hits


@router.post("/api/blast/visualization/data")
async def get_visualization_data(req: VisDataRequest):
    xml_path_obj: Optional[Path] = None
    if req.xml_path:
        try:
            xml_path_obj = resolve_allowed_read_file(
                req.xml_path,
                _allowed_blast_read_roots(),
                project_root=PROJECT_ROOT,
                allowed_exts=(".xml", ".txt"),
            )
        except ValueError as exc:
            logger.warning("拦截非法 BLAST 可视化路径 (%r): %s", req.xml_path, exc)
            return {"error": str(exc)}
    try:
        target_record = _resolve_visualization_record(xml_path_obj, req.query_id)
        if not target_record:
            if req.query_id:
                return {"error": f"未在比对结果中找到序列 [{req.query_id}] 的原始比对记录"}
            return {"error": "未在比对结果中发现有效的记录"}

        hits = _build_visualization_hits(target_record, req.sort_mode)
        return {
            "query_name": target_record.query,
            "query_length": target_record.query_length,
            "hits": hits[:100],
        }
    except Exception as e:
        logger.error(f"Visualization parse error: {e}", exc_info=True)
        return {"error": str(e)}

