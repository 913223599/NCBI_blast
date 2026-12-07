# -*- coding: utf-8 -*-
"""
配型谱在线双工作表同步引擎 (`matching_sheet_sync.py`)：
- 导出标准化双工作表结构（`配型明细` 长表主同步表 + `配型矩阵` 二维总览表）；
- 生成可一键导入腾讯文档或本地浏览的标准 `.xlsx` 工作簿；
- 通过 `TencentDocsSheetDBSession` 或本地 `.xlsx` 通道原子推送更新至远端并回写指纹。
"""
from __future__ import annotations

import io
import json
import logging
import sqlite3
import uuid
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .connectors.base import TabularDataset
from .connectors.tencent_docs_browser import TencentDocsBrowserConnector
from .matching_store import MatchingStore
from .strain_sheet_normalizer import compute_normalized_fingerprint
from .tencent_docs_sheet_db import CellUpdate, TencentDocsSheetDBSession

logger = logging.getLogger(__name__)

MATCHING_DETAIL_SHEET_NAME = "配型明细"
MATCHING_MATRIX_SHEET_NAME = "配型矩阵"

MATCHING_DETAIL_HEADERS: Tuple[str, ...] = (
    "噬菌体编号",
    "噬菌体名称",
    "宿主菌编号",
    "宿主菌名称",
    "宿主物种",
    "测定方法",
    "点滴等级",
    "裂解评分",
    "EOP",
    "噬斑直径(mm)",
    "晕环直径(mm)",
    "MOI",
    "复孔序号",
    "测定日期",
    "操作员",
    "备注",
    "所属面板",
)

MATCHING_DETAIL_EXAMPLE_ROW: Tuple[str, ...] = (
    "示例：SMPS0001",
    "示例噬菌体 Alpha",
    "SMBS0001",
    "示例宿主菌 A",
    "沙门氏菌",
    "spot",
    "CL",
    "4",
    "1.0",
    "3.2",
    "",
    "0.1",
    "1",
    "2026-12-07",
    "LabUser",
    "此示例行同步时自动跳过",
    "默认配型面板",
)

_EMPTY_DEFAULT_SHEET_TITLES = frozenset({"sheet1", "工作表1", "工作表 1"})


def _fmt_num(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, int) and not isinstance(val, bool):
        return str(val)
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if num.is_integer():
        return str(int(num))
    return f"{num:g}"


def _fetch_records_and_panels_lookup(
    db_path: Path | str,
) -> Tuple[Dict[str, Dict[str, str]], Dict[str, str]]:
    """读取 records (sample_code/name/species) 与 matching_panels 名称映射。"""
    rec_map: Dict[str, Dict[str, str]] = {}
    panel_map: Dict[str, str] = {}
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "records" in tables:
            for row in conn.execute("SELECT id, name, sample_code, species FROM records").fetchall():
                rec_map[str(row["id"])] = {
                    "sample_code": str(row["sample_code"] or "").strip(),
                    "name": str(row["name"] or "").strip(),
                    "species": str(row["species"] or "").strip(),
                }
        if "matching_panels" in tables:
            for row in conn.execute("SELECT id, name FROM matching_panels").fetchall():
                panel_map[str(row["id"])] = str(row["name"] or "").strip()
    return rec_map, panel_map


def _build_detail_rows_and_normalized(
    assays: Sequence[Mapping[str, Any]],
    rec_map: Mapping[str, Mapping[str, str]],
    panel_map: Mapping[str, str],
    *,
    scope: str,
) -> Tuple[List[List[str]], List[Dict[str, Any]]]:
    detail_rows: List[List[str]] = []
    normalized_rows: List[Dict[str, Any]] = []

    def _sort_key(item: Mapping[str, Any]) -> Tuple[str, str, int, str]:
        p_info = rec_map.get(str(item.get("phage_sample_id") or ""), {})
        h_info = rec_map.get(str(item.get("host_strain_id") or ""), {})
        p_tok = p_info.get("sample_code") or str(item.get("phage_name") or item.get("phage_sample_id") or "")
        h_tok = h_info.get("sample_code") or str(item.get("host_name") or "")
        return (p_tok, h_tok, int(item.get("replicate_index") or 1), str(item.get("id") or ""))

    for assay in sorted(assays, key=_sort_key):
        pid = str(assay.get("phage_sample_id") or "").strip()
        hid = str(assay.get("host_strain_id") or "").strip()
        p_rec = rec_map.get(pid, {})
        h_rec = rec_map.get(hid, {})

        phage_code = p_rec.get("sample_code") or ("" if pid.startswith("ext:") else "")
        phage_name = str(assay.get("phage_name") or p_rec.get("name") or (pid[4:] if pid.startswith("ext:") else pid)).strip()
        host_code = h_rec.get("sample_code") or ""
        host_name = str(assay.get("host_name") or h_rec.get("name") or "").strip()
        host_species = str(assay.get("host_species") or h_rec.get("species") or "").strip()
        assay_type = str(assay.get("assay_type") or "spot").strip() or "spot"
        spot_grade = str(assay.get("spot_grade") or "").strip()
        lysis_score = assay.get("lysis_score")
        eop = assay.get("eop")
        plaque_mm = assay.get("plaque_diameter_mm")
        halo_mm = assay.get("halo_diameter_mm")
        moi = assay.get("moi")
        rep_idx = int(assay.get("replicate_index") or 1)
        assay_date = str(assay.get("assay_date") or "").strip()
        operator = str(assay.get("operator") or "").strip()
        notes = str(assay.get("notes") or "").strip()
        panel_name = panel_map.get(str(assay.get("panel_id") or ""), "")

        detail_rows.append(
            [
                phage_code,
                phage_name,
                host_code,
                host_name,
                host_species,
                assay_type,
                spot_grade,
                _fmt_num(lysis_score),
                _fmt_num(eop),
                _fmt_num(plaque_mm),
                _fmt_num(halo_mm),
                _fmt_num(moi),
                str(rep_idx),
                assay_date,
                operator,
                notes,
                panel_name,
            ]
        )

        ext_phage = phage_code or phage_name
        ext_host = host_code or host_name
        ext_key = f"{scope}::{ext_phage}::{ext_host}" if rep_idx == 1 else f"{scope}::{ext_phage}::{ext_host}::{rep_idx}"
        normalized_rows.append(
            {
                "phage_code": phage_code or None,
                "phage_name": phage_name or phage_code,
                "host_code": host_code or None,
                "host_name": host_name or host_code,
                "host_species": host_species or None,
                "assay_type": assay_type,
                "spot_grade": spot_grade or None,
                "lysis_score": int(float(lysis_score)) if lysis_score is not None and lysis_score != "" else 0,
                "eop": float(eop) if eop is not None and eop != "" else None,
                "plaque_diameter_mm": float(plaque_mm) if plaque_mm is not None and plaque_mm != "" else None,
                "halo_diameter_mm": float(halo_mm) if halo_mm is not None and halo_mm != "" else None,
                "moi": float(moi) if moi is not None and moi != "" else None,
                "replicate_index": rep_idx,
                "assay_date": assay_date or None,
                "operator": operator or None,
                "notes": notes or None,
                "panel_name": panel_name or None,
                "external_row_key": ext_key,
            }
        )
    return detail_rows, normalized_rows


def _build_matrix_sheet_grid(
    assays: Sequence[Mapping[str, Any]],
    rec_map: Mapping[str, Mapping[str, str]],
) -> Tuple[List[str], List[List[str]]]:
    """根据测定数据构造直观的 `噬菌体 × 宿主菌` 二维矩阵表。"""
    if not assays:
        return ["噬菌体 \\ 宿主菌", "示例：SMBS0001"], [["示例：SMPS0001", "CL"]]

    phage_labels: Dict[str, str] = {}
    host_labels: Dict[str, str] = {}
    cell_best: Dict[Tuple[str, str], Mapping[str, Any]] = {}

    for assay in assays:
        pid = str(assay.get("phage_sample_id") or "").strip()
        hid = str(assay.get("host_strain_id") or "").strip()
        p_rec = rec_map.get(pid, {})
        h_rec = rec_map.get(hid, {})
        p_key = p_rec.get("sample_code") or str(assay.get("phage_name") or pid)
        h_key = h_rec.get("sample_code") or str(assay.get("host_name") or hid)
        phage_labels[p_key] = p_key
        host_labels[h_key] = h_key
        pair = (p_key, h_key)
        prev = cell_best.get(pair)
        if prev is None or int(assay.get("lysis_score") or 0) >= int(prev.get("lysis_score") or 0):
            cell_best[pair] = assay

    sorted_phages = sorted(phage_labels.keys())
    sorted_hosts = sorted(host_labels.keys())
    matrix_headers = ["噬菌体 \\ 宿主菌", *sorted_hosts]
    matrix_rows: List[List[str]] = []
    for p_key in sorted_phages:
        row_vals = [p_key]
        for h_key in sorted_hosts:
            cell = cell_best.get((p_key, h_key))
            if cell is None:
                row_vals.append("")
                continue
            grade = str(cell.get("spot_grade") or "").strip()
            score = cell.get("lysis_score")
            if grade:
                row_vals.append(grade)
            elif score is not None:
                row_vals.append(_fmt_num(score))
            else:
                row_vals.append("")
        matrix_rows.append(row_vals)
    return matrix_headers, matrix_rows


def build_matching_export_tables(
    db_path: Path | str,
    *,
    panel_id: Optional[str] = None,
    include_existing_data: bool = True,
    scope: str = "matching_remote",
) -> Dict[str, Any]:
    """生成用于模板下载与远程双表推送的 `配型明细` 与 `配型矩阵` 数据集。"""
    store = MatchingStore(db_path=db_path)
    assays = store.list_assays(panel_id=panel_id, limit=50000) if include_existing_data else []
    rec_map, panel_map = _fetch_records_and_panels_lookup(db_path)

    detail_rows, normalized_rows = _build_detail_rows_and_normalized(
        assays,
        rec_map,
        panel_map,
        scope=scope,
    )
    matrix_headers, matrix_rows = _build_matrix_sheet_grid(assays, rec_map)
    return {
        "detail_headers": list(MATCHING_DETAIL_HEADERS),
        "detail_rows": detail_rows,
        "normalized_rows": normalized_rows,
        "matrix_headers": matrix_headers,
        "matrix_rows": matrix_rows,
        "assay_count": len(assays),
        "matrix_phages": max(0, len(matrix_rows)) if assays else 0,
        "matrix_hosts": max(0, len(matrix_headers) - 1) if assays else 0,
    }


def _apply_xlsx_header_style(ws: Any, headers: Sequence[str], *, freeze_cell: str) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore[import-untyped]

    ws.freeze_panes = freeze_cell
    fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
    font = Font(bold=True, color="0F172A")
    align = Alignment(horizontal="center", vertical="center")
    for col_idx, _ in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = fill
        cell.font = font
        cell.alignment = align


def build_matching_workbook_xlsx_bytes(
    db_path: Path | str,
    *,
    panel_id: Optional[str] = None,
    include_existing_data: bool = True,
) -> bytes:
    """生成包含 `配型明细` 与 `配型矩阵` 双工作表的标准 `.xlsx` 文件字节流。"""
    try:
        import openpyxl  # type: ignore[import-untyped]
        from openpyxl.utils import get_column_letter  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl 依赖，无法生成 .xlsx 在线表格模板") from exc

    tables = build_matching_export_tables(
        db_path,
        panel_id=panel_id,
        include_existing_data=include_existing_data,
    )

    wb = openpyxl.Workbook()
    ws_detail = wb.active
    if ws_detail is None:
        ws_detail = wb.create_sheet(title=MATCHING_DETAIL_SHEET_NAME)
    ws_detail.title = MATCHING_DETAIL_SHEET_NAME
    ws_detail.append(tables["detail_headers"])
    _apply_xlsx_header_style(ws_detail, tables["detail_headers"], freeze_cell="A2")

    detail_rows = tables["detail_rows"]
    if not detail_rows:
        ws_detail.append(list(MATCHING_DETAIL_EXAMPLE_ROW))
    else:
        for row in detail_rows:
            ws_detail.append(row)

    for col_idx, header in enumerate(tables["detail_headers"], start=1):
        col_letter = get_column_letter(col_idx)
        ws_detail.column_dimensions[col_letter].width = max(12, min(28, len(header) * 2 + 4))

    ws_matrix = wb.create_sheet(title=MATCHING_MATRIX_SHEET_NAME)
    ws_matrix.append(tables["matrix_headers"])
    _apply_xlsx_header_style(ws_matrix, tables["matrix_headers"], freeze_cell="B2")
    for m_row in tables["matrix_rows"]:
        ws_matrix.append(m_row)
    for col_idx, header in enumerate(tables["matrix_headers"], start=1):
        col_letter = get_column_letter(col_idx)
        ws_matrix.column_dimensions[col_letter].width = 18 if col_idx == 1 else max(11, min(18, len(str(header)) + 3))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _chunked_batch_set(db: Any, sheet_name: str, grid: List[List[str]], *, chunk_size: int = 800) -> None:
    updates: List[CellUpdate] = []
    for r_idx, row in enumerate(grid):
        for c_idx, val in enumerate(row):
            updates.append(CellUpdate(row=r_idx, col=c_idx, value=val))
    for start in range(0, len(updates), chunk_size):
        batch = updates[start : start + chunk_size]
        res = db.batch_set_cells(sheet_name, batch)
        if not res.ok:
            raise RuntimeError(res.error or f"写入远端工作表「{sheet_name}」失败")


def _ensure_remote_sheet(
    db: Any,
    sheet_name: str,
    *,
    min_rows: int,
    min_cols: int,
    reuse_empty_default: bool = False,
) -> None:
    sheets = db.list_sheets_live()
    titles = {str(s.get("title") or "").strip() for s in sheets}
    if sheet_name in titles:
        return

    if reuse_empty_default and len(sheets) == 1:
        sole_title = str(sheets[0].get("title") or "").strip()
        if sole_title.lower() in _EMPTY_DEFAULT_SHEET_TITLES:
            live = db.read_sheet_live(sole_title, max_rows=5, max_cols=10)
            if int(live.get("non_empty_rows") or 0) == 0:
                ren_res = db.rename_sheet(sole_title, sheet_name)
                if not ren_res.ok:
                    raise RuntimeError(ren_res.error or f"重命名默认工作表为「{sheet_name}」失败")
                return

    create_res = db.create_sheet(
        sheet_name,
        row_count=max(100, int(min_rows)),
        col_count=max(20, int(min_cols)),
    )
    if not create_res.ok:
        raise RuntimeError(create_res.error or f"在远端文档创建工作表「{sheet_name}」失败")


def _overwrite_sheet_grid(
    db: Any,
    sheet_name: str,
    headers: List[str],
    rows: List[List[str]],
    *,
    freeze_rows: int = 1,
    freeze_cols: int = 0,
) -> None:
    grid = [headers, *rows]
    live = db.read_sheet_live(sheet_name, max_cols=max(40, len(headers) + 10))
    prev_rows = int(live.get("non_empty_rows") or 0)
    prev_cols = int(live.get("non_empty_cols") or 0)
    sheet_col_cap = max(prev_cols, len(headers))

    meta_list = [s for s in db.list_sheets_live() if s.get("title") == sheet_name]
    if meta_list:
        cur_col_cap = int(meta_list[0].get("col_count") or 0)
        if cur_col_cap > 0 and len(headers) > cur_col_cap and hasattr(db, "insert_cols"):
            ins_res = db.insert_cols(sheet_name, cur_col_cap - 1, len(headers) - cur_col_cap + 4, position="after")
            if not ins_res.ok:
                raise RuntimeError(ins_res.error or f"工作表「{sheet_name}」扩展列数失败")

    if prev_rows > len(grid):
        clr = db.clear_range(sheet_name, len(grid), prev_rows - 1, 0, max(0, sheet_col_cap - 1))
        if not clr.ok:
            raise RuntimeError(clr.error or f"清理工作表「{sheet_name}」旧尾行失败")

    if prev_cols > len(headers) and rows:
        clr_cols = db.clear_range(sheet_name, 0, len(grid) - 1, len(headers), prev_cols - 1)
        if not clr_cols.ok:
            raise RuntimeError(clr_cols.error or f"清理工作表「{sheet_name}」旧多余列失败")

    _chunked_batch_set(db, sheet_name, grid)
    if hasattr(db, "set_freeze"):
        db.set_freeze(sheet_name, row_count=freeze_rows, col_count=freeze_cols)


def _record_push_audit_and_connector_state(
    pipeline: Any,
    *,
    connector_id: str,
    panel_id: Optional[str],
    detail_sheet_name: str,
    tables: Dict[str, Any],
    fingerprint: str,
) -> str:
    now_iso = datetime.now(timezone.utc).isoformat()
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    conn_row = pipeline.get_connector(connector_id)
    mapping_profile = dict(conn_row.get("mapping_profile") or {})
    mapping_profile["layout_mode"] = "long_table"
    mapping_profile["sheet_id"] = detail_sheet_name
    if panel_id is not None:
        mapping_profile["panel_id"] = panel_id

    summary = {
        "direction": "push_remote",
        "detail_sheet_name": detail_sheet_name,
        "pushed_assay_count": tables["assay_count"],
        "matrix_phages": tables["matrix_phages"],
        "matrix_hosts": tables["matrix_hosts"],
        "fingerprint": fingerprint,
    }
    dataset = TabularDataset(
        headers=tables["detail_headers"],
        rows=tables["detail_rows"],
        source_label=detail_sheet_name,
    )
    snap_rel_path = pipeline._write_snapshot(  # noqa: SLF001
        connector_id,
        run_id,
        dataset,
        tables["normalized_rows"],
        summary,
    )

    db_conn = pipeline._connect()  # noqa: SLF001
    try:
        db_conn.execute(
            """
            INSERT INTO biobank_sync_runs (
                id, connector_id, target_type, panel_id, status,
                total_rows, inserted_count, updated_count, conflict_count, skipped_count,
                snapshot_rel_path, diff_summary_json, error_message, started_at, finished_at
            )
            VALUES (?, ?, 'matching_assays', ?, 'completed', ?, 0, ?, 0, 0, ?, ?, NULL, ?, ?)
            """,
            (
                run_id,
                connector_id,
                panel_id,
                len(tables["detail_rows"]),
                tables["assay_count"],
                snap_rel_path,
                json.dumps(summary, ensure_ascii=False),
                now_iso,
                now_iso,
            ),
        )
        db_conn.execute(
            """
            UPDATE biobank_connectors
            SET target_type = 'matching_assays',
                mapping_profile_json = ?,
                auto_sync_sheet_id = ?,
                last_sync_status = 'completed',
                last_sync_at = ?,
                last_checked_at = ?,
                last_fingerprint = ?,
                last_change_status = 'synced',
                last_changed_at = ?,
                last_error = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(mapping_profile, ensure_ascii=False),
                detail_sheet_name,
                now_iso,
                now_iso,
                fingerprint,
                now_iso,
                datetime.now().isoformat(),
                connector_id,
            ),
        )
        db_conn.commit()
    finally:
        db_conn.close()
    return run_id


def push_matching_to_remote(
    pipeline: Any,
    connector_id: str,
    *,
    panel_id: Optional[str] = None,
    detail_sheet_name: str = MATCHING_DETAIL_SHEET_NAME,
    matrix_sheet_name: str = MATCHING_MATRIX_SHEET_NAME,
    sync_matrix_sheet: bool = True,
    verify_after_write: bool = True,
    session_factory: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """将本地配型测定全量推送至远端在线表格或本地工作簿，并同步指纹防重拉。"""
    connector = pipeline.get_connector(connector_id)
    plugin_id = str(connector.get("plugin_id") or "")
    config = dict(connector.get("config") or {})
    clean_detail = detail_sheet_name.strip() or MATCHING_DETAIL_SHEET_NAME
    clean_matrix = matrix_sheet_name.strip() or MATCHING_MATRIX_SHEET_NAME

    tables = build_matching_export_tables(
        pipeline.db_path,
        panel_id=panel_id,
        include_existing_data=True,
        scope=panel_id or connector_id,
    )
    fingerprint = compute_normalized_fingerprint(tables["normalized_rows"], target_type="matching_assays")

    if plugin_id == "local_file_sync":
        raw_path = str(config.get("path") or "").strip()
        if not raw_path:
            raise ValueError("本地文件连接器缺少 path 配置")
        target = Path(raw_path).expanduser().resolve()
        if target.is_dir():
            target = target / "biobank_matching_sync.xlsx"
        target.parent.mkdir(parents=True, exist_ok=True)
        xlsx_bytes = build_matching_workbook_xlsx_bytes(
            pipeline.db_path,
            panel_id=panel_id,
            include_existing_data=True,
        )
        target.write_bytes(xlsx_bytes)
        run_id = _record_push_audit_and_connector_state(
            pipeline,
            connector_id=connector_id,
            panel_id=panel_id,
            detail_sheet_name=clean_detail,
            tables=tables,
            fingerprint=fingerprint,
        )
        return {
            "ok": True,
            "verified": True,
            "connector_id": connector_id,
            "run_id": run_id,
            "detail_sheet_name": clean_detail,
            "matrix_sheet_name": clean_matrix if sync_matrix_sheet else None,
            "pushed_assay_count": tables["assay_count"],
            "matrix_phages": tables["matrix_phages"],
            "matrix_hosts": tables["matrix_hosts"],
            "fingerprint": fingerprint,
            "message": f"已写出 {tables['assay_count']} 条配型记录至本地工作簿「{target.name}」。",
        }

    if plugin_id != "tencent_docs_browser":
        raise NotImplementedError(f"连接器类型 {plugin_id} 暂不支持推送配型表格，请使用「腾讯文档扫码直连」或「本地文件同步」。")

    browser_conn = TencentDocsBrowserConnector()
    if session_factory is None:
        status = browser_conn.get_login_status(config)
        if not status.get("logged_in"):
            return {
                "ok": False,
                "verified": False,
                "error_code": "login_required",
                "connector_id": connector_id,
                "message": "尚未完成腾讯文档扫码登录或会话已过期，请先扫码登录。",
            }

    allowed = {clean_detail, clean_matrix, "Sheet1", "sheet1", "工作表1", "工作表 1"}
    ctx_cm = (
        session_factory(config, allowed_sheet_names=allowed, browser_connector=browser_conn)
        if session_factory is not None
        else TencentDocsSheetDBSession(
            config,
            allowed_sheet_names=allowed,
            browser_connector=browser_conn,
            headless=True,
        )
    )

    verified = False
    with (ctx_cm if hasattr(ctx_cm, "__enter__") else nullcontext(ctx_cm)) as db:
        _ensure_remote_sheet(
            db,
            clean_detail,
            min_rows=len(tables["detail_rows"]) + 60,
            min_cols=len(tables["detail_headers"]) + 4,
            reuse_empty_default=True,
        )
        _overwrite_sheet_grid(
            db,
            clean_detail,
            tables["detail_headers"],
            tables["detail_rows"],
            freeze_rows=1,
            freeze_cols=0,
        )
        if sync_matrix_sheet:
            _ensure_remote_sheet(
                db,
                clean_matrix,
                min_rows=len(tables["matrix_rows"]) + 30,
                min_cols=len(tables["matrix_headers"]) + 8,
                reuse_empty_default=False,
            )
            _overwrite_sheet_grid(
                db,
                clean_matrix,
                tables["matrix_headers"],
                tables["matrix_rows"],
                freeze_rows=1,
                freeze_cols=1,
            )

        if hasattr(db, "wait_until_saved"):
            db.wait_until_saved(timeout_sec=15.0)
        if verify_after_write:
            live_back = db.read_sheet_live(clean_detail, max_rows=max(20, len(tables["detail_rows"]) + 5))
            verified = (
                list(live_back.get("headers") or [])[: len(tables["detail_headers"])] == tables["detail_headers"]
                and int(live_back.get("non_empty_rows") or 0) == len(tables["detail_rows"]) + 1
            )

    if hasattr(browser_conn, "invalidate_cached_export"):
        try:
            browser_conn.invalidate_cached_export(config)
        except Exception as exc:
            logger.debug("失效浏览器导出缓存忽略: %s", exc)

    run_id = _record_push_audit_and_connector_state(
        pipeline,
        connector_id=connector_id,
        panel_id=panel_id,
        detail_sheet_name=clean_detail,
        tables=tables,
        fingerprint=fingerprint,
    )
    return {
        "ok": True,
        "verified": verified,
        "connector_id": connector_id,
        "run_id": run_id,
        "detail_sheet_name": clean_detail,
        "matrix_sheet_name": clean_matrix if sync_matrix_sheet else None,
        "pushed_assay_count": tables["assay_count"],
        "matrix_phages": tables["matrix_phages"],
        "matrix_hosts": tables["matrix_hosts"],
        "fingerprint": fingerprint,
        "message": f"已向在线表格推送 {tables['assay_count']} 条配型明细并生成二维矩阵视图。",
    }
