# -*- coding: utf-8 -*-
"""
菌毒种库配型谱与宿主测定持久化引擎 (`MatchingStore`)：
- 配型谱面板 (matching_panels) CRUD 与级联/解绑删除
- 宿主谱测定 (phage_host_assays) 批量幂等写入、点滴法分值推导、复孔与条件 JSON 解析
- 液体裂解 OD600 曲线指标计算回写
- 未建档噬菌体/宿主菌实体按 sample_code -> accession -> name 自动解析与一键逻辑入库
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .matching_analytics import compute_od_curve_metrics, normalize_spot_grade_and_score
from .schema import ensure_biobank_schema

logger = logging.getLogger(__name__)


def is_assay_lytic(
    lysis_score: Any,
    eop: Any = None,
    spot_grade: Any = None,
) -> bool:
    """判定单条配型测定是否具备实际裂解能力（过滤 0 分 / '-' 无裂解记录）。"""
    if lysis_score is not None and lysis_score != "":
        try:
            if float(lysis_score) > 0.0:
                return True
        except (TypeError, ValueError):
            pass
    if eop is not None and eop != "":
        try:
            if float(eop) > 0.0:
                return True
        except (TypeError, ValueError):
            pass
    if lysis_score is None and spot_grade is not None and str(spot_grade).strip():
        _, derived = normalize_spot_grade_and_score(str(spot_grade), None)
        if derived > 0:
            return True
    return False


def _pick(data: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    """按优先级从映射中提取首个非 None 值。"""
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def _pick_present(data: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    """只要键在映射中显式存在即返回其值（允许 None/空串清空字段），均不存在时回退 default。"""
    for key in keys:
        if key in data:
            return data[key]
    return default


def _to_float_or_none(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    return float(value)


def _to_int_or_default(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    return int(float(value))


def _serialize_json_field(raw: Any) -> Optional[str]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        return raw
    return json.dumps(raw, ensure_ascii=False)


def _deserialize_json_field(raw: Optional[str], *, context: str) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception as exc:
        logger.debug("解析 %s JSON 失败: %s", context, exc)
        return None


_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DB_PATH = _PROJECT_ROOT / "database" / "strain.db"


def _default_db_path() -> Path:
    from ...db_paths import resolve_default_db_path

    return resolve_default_db_path()


class MatchingStore:
    """基于 strain.db 的配型谱与测定记录持久化仓储。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        """幂等初始化核心依赖表及 biobank 扩展 Schema。"""
        with closing(self._connect()) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS freezers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    model TEXT,
                    location TEXT,
                    structure TEXT,
                    created_at TEXT,
                    updated_at TEXT
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    accession TEXT,
                    species TEXT,
                    strain TEXT,
                    sample_type TEXT,
                    sequence_type TEXT,
                    source TEXT,
                    host TEXT,
                    collection_date TEXT,
                    freezer_id TEXT,
                    shelf_id TEXT,
                    cabinet_id TEXT,
                    drawer_id TEXT,
                    box_id TEXT,
                    position TEXT,
                    metadata TEXT,
                    added_at TEXT,
                    sample_code TEXT,
                    code_source TEXT,
                    code_category TEXT,
                    code_genus TEXT,
                    code_species TEXT,
                    code_passage INTEGER,
                    code_serial INTEGER,
                    sequence TEXT,
                    country TEXT
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS phage_host_assays (
                    id TEXT PRIMARY KEY,
                    phage_sample_id TEXT NOT NULL,
                    host_strain_id TEXT,
                    host_name TEXT NOT NULL,
                    host_species TEXT,
                    assay_type TEXT NOT NULL DEFAULT 'spot',
                    lysis_score INTEGER DEFAULT 0,
                    eop REAL,
                    spot_grade TEXT,
                    plaque_diameter_mm REAL,
                    halo_diameter_mm REAL,
                    moi REAL,
                    assay_date TEXT,
                    operator TEXT,
                    notes TEXT,
                    created_at TEXT,
                    updated_at TEXT
                )
                """
            )
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_pha_phage ON phage_host_assays(phage_sample_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_pha_host ON phage_host_assays(host_name)")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS sample_analysis_links (
                    id TEXT PRIMARY KEY,
                    sample_id TEXT NOT NULL,
                    module TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    task_name TEXT,
                    status TEXT DEFAULT 'completed',
                    summary_json TEXT,
                    result_path TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    UNIQUE(sample_id, module, task_id)
                )
                """
            )
            ensure_biobank_schema(cursor)
            conn.commit()

    # ─── 配型谱面板 (matching_panels) ──────────────────────────

    @staticmethod
    def _row_to_panel(row: sqlite3.Row, assay_count: Optional[int] = None) -> Dict[str, Any]:
        raw_cond = row["default_conditions_json"]
        raw_layout = row["layout_json"] if "layout_json" in row.keys() else None
        result: Dict[str, Any] = {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "assay_method": row["assay_method"],
            "default_metric": row["default_metric"],
            "default_conditions_json": raw_cond,
            "default_conditions": _deserialize_json_field(raw_cond, context="panel.default_conditions"),
            "connector_id": row["connector_id"],
            "last_synced_at": row["last_synced_at"],
            "is_local_archived": bool(row["is_local_archived"]),
            "experiment_code": row["experiment_code"] if "experiment_code" in row.keys() else None,
            "dish_shape": (row["dish_shape"] if "dish_shape" in row.keys() else None) or "square",
            "plate_capacity": int(row["plate_capacity"]) if "plate_capacity" in row.keys() and row["plate_capacity"] else 36,
            "layout_json": raw_layout,
            "layout": _deserialize_json_field(raw_layout, context="panel.layout"),
            "fill_order": (row["fill_order"] if "fill_order" in row.keys() else None) or "row",
            "axis": (row["axis"] if "axis" in row.keys() else None) or "host_per_plate",
            "replicate_count": int(row["replicate_count"]) if "replicate_count" in row.keys() and row["replicate_count"] else 1,
            "status": (row["status"] if "status" in row.keys() else None) or "draft",
            "operator": row["operator"] if "operator" in row.keys() else None,
            "assay_date": row["assay_date"] if "assay_date" in row.keys() else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if assay_count is not None:
            result["assay_count"] = assay_count
        return result

    _ACTIVE_ASSAY_SQL = (
        "(a.plate_id IS NULL OR ("
        "a.plate_id NOT IN (SELECT id FROM matching_plates WHERE status = 'void') "
        "AND NOT EXISTS ("
        "SELECT 1 FROM matching_plate_wells w "
        "WHERE w.plate_id = a.plate_id AND w.well_label = a.well_label AND w.well_status = 'void'"
        ")))"
    )

    def list_panels(self) -> List[Dict[str, Any]]:
        """列出全部配型谱面板及各自有效测定条目计数（排除作废板与作废点位）。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"""
                SELECT p.*, COALESCE(c.cnt, 0) AS assay_count
                FROM matching_panels p
                LEFT JOIN (
                    SELECT a.panel_id, COUNT(*) AS cnt
                    FROM phage_host_assays a
                    WHERE a.panel_id IS NOT NULL AND {self._ACTIVE_ASSAY_SQL}
                    GROUP BY a.panel_id
                ) c ON p.id = c.panel_id
                ORDER BY p.updated_at DESC, p.created_at DESC
                """
            ).fetchall()
            return [self._row_to_panel(r, assay_count=r["assay_count"]) for r in rows]

    def get_panel(self, panel_id: str) -> Optional[Dict[str, Any]]:
        """按 ID 查询单个配型谱面板（测定计数排除作废板与作废点位）。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                f"""
                SELECT p.*, (
                    SELECT COUNT(*) FROM phage_host_assays a
                    WHERE a.panel_id = p.id AND {self._ACTIVE_ASSAY_SQL}
                ) AS assay_count
                FROM matching_panels p
                WHERE p.id = ?
                """,
                (panel_id,),
            ).fetchone()
            return self._row_to_panel(row, assay_count=row["assay_count"]) if row else None

    def upsert_panel(self, data: Mapping[str, Any]) -> Dict[str, Any]:
        """创建或更新配型谱面板，兼容 snake_case 与 camelCase；未提交字段沿用库内旧值。"""
        name = str(_pick(data, "name", default="") or "").strip()
        if not name:
            raise ValueError("配型谱名称不能为空")

        now = datetime.now().isoformat()
        panel_id = str(_pick(data, "id", default="") or "").strip() or f"panel_{uuid.uuid4().hex[:12]}"

        with closing(self._connect()) as conn:
            existing = conn.execute("SELECT * FROM matching_panels WHERE id = ?", (panel_id,)).fetchone()
            created_at = existing["created_at"] if existing else _pick(data, "created_at", "createdAt", default=now)

            def _pick_or_existing(column: str, *keys: str, default: Any = None) -> Any:
                """优先取本次提交值，其次保留库内旧值，最后回落默认值。"""
                val = _pick(data, *keys, default=None)
                if val is not None:
                    return val
                if existing is not None and column in existing.keys() and existing[column] is not None:
                    return existing[column]
                return default

            description = _pick_or_existing("description", "description", default=None)
            assay_method = str(
                _pick_or_existing("assay_method", "assay_method", "assayMethod", default="spot") or "spot"
            ).strip()
            default_metric = str(
                _pick_or_existing("default_metric", "default_metric", "defaultMetric", default="lysis_score")
                or "lysis_score"
            ).strip()
            raw_cond = _pick(
                data,
                "default_conditions",
                "defaultConditions",
                "default_conditions_json",
                "defaultConditionsJson",
                default=None,
            )
            if raw_cond is None:
                cond_str = existing["default_conditions_json"] if existing is not None else None
            else:
                cond_str = _serialize_json_field(raw_cond)
            archived_raw = _pick(data, "is_local_archived", "isLocalArchived", default=None)
            if archived_raw is None:
                is_archived = (
                    int(existing["is_local_archived"])
                    if existing is not None and existing["is_local_archived"] is not None
                    else 1
                )
            else:
                is_archived = 1 if bool(archived_raw) else 0
            connector_id = _pick_or_existing("connector_id", "connector_id", "connectorId", default=None)
            last_synced_at = _pick_or_existing("last_synced_at", "last_synced_at", "lastSyncedAt", default=None)

            experiment_code = str(
                _pick_or_existing("experiment_code", "experiment_code", "experimentCode", default="") or ""
            ).strip() or None
            dish_shape = str(
                _pick_or_existing("dish_shape", "dish_shape", "dishShape", default="square") or "square"
            ).strip() or "square"
            plate_capacity = _to_int_or_default(
                _pick_or_existing("plate_capacity", "plate_capacity", "plateCapacity", default=36), 36
            )
            raw_layout = _pick(data, "layout", "layout_json", "layoutJson", default=None)
            if raw_layout is None:
                layout_str = existing["layout_json"] if existing is not None else None
            else:
                layout_str = _serialize_json_field(raw_layout)
            fill_order = str(
                _pick_or_existing("fill_order", "fill_order", "fillOrder", default="row") or "row"
            ).strip() or "row"
            axis = str(
                _pick_or_existing("axis", "axis", default="host_per_plate") or "host_per_plate"
            ).strip() or "host_per_plate"
            replicate_count = max(
                1,
                _to_int_or_default(
                    _pick_or_existing("replicate_count", "replicate_count", "replicateCount", default=1), 1
                ),
            )
            status = str(
                _pick_or_existing("status", "status", default="draft") or "draft"
            ).strip() or "draft"
            operator = _pick_or_existing("operator", "operator", default=None)
            assay_date = _pick_or_existing("assay_date", "assay_date", "assayDate", default=None)

            conn.execute(
                """
                INSERT OR REPLACE INTO matching_panels (
                    id, name, description, assay_method, default_metric,
                    default_conditions_json, connector_id, last_synced_at,
                    is_local_archived, created_at, updated_at,
                    experiment_code, dish_shape, plate_capacity, layout_json,
                    fill_order, axis, replicate_count, status, operator, assay_date
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    panel_id,
                    name,
                    description,
                    assay_method,
                    default_metric,
                    cond_str,
                    connector_id,
                    last_synced_at,
                    is_archived,
                    created_at,
                    now,
                    experiment_code,
                    dish_shape,
                    plate_capacity,
                    layout_str,
                    fill_order,
                    axis,
                    replicate_count,
                    status,
                    operator,
                    assay_date,
                ),
            )
            panel_row = conn.execute("SELECT * FROM matching_panels WHERE id = ?", (panel_id,)).fetchone()
            targets: List[str] = []
            if panel_row is not None:
                from src.backend.services.cloud_db import write_hooks

                targets = write_hooks.record_panel_upsert_in_tx(conn, dict(panel_row))
            conn.commit()
        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)

        saved = self.get_panel(panel_id)
        if saved is None:
            raise RuntimeError(f"保存配型谱面板失败: {panel_id}")
        return saved

    @staticmethod
    def _emit_assays_upsert_in_tx(conn: sqlite3.Connection, assay_ids: Sequence[str]) -> List[str]:
        cleaned = [aid.strip() for aid in assay_ids if aid and aid.strip()]
        if not cleaned:
            return []
        from src.backend.services.cloud_db import write_hooks

        targets: List[str] = []
        for idx in range(0, len(cleaned), 500):
            chunk = cleaned[idx : idx + 500]
            placeholders = ", ".join(["?"] * len(chunk))
            rows = conn.execute(
                f"SELECT * FROM phage_host_assays WHERE id IN ({placeholders})",
                tuple(chunk),
            ).fetchall()
            for row in rows:
                targets.extend(write_hooks.record_assay_upsert_in_tx(conn, dict(row)))
        return targets

    @staticmethod
    def _emit_plates_and_wells_upsert_in_tx(
        conn: sqlite3.Connection,
        plate_ids: Sequence[str],
    ) -> List[str]:
        cleaned = [pid.strip() for pid in plate_ids if pid and pid.strip()]
        if not cleaned:
            return []
        from src.backend.services.cloud_db import write_hooks

        targets: List[str] = []
        placeholders = ", ".join(["?"] * len(cleaned))
        for row in conn.execute(
            f"SELECT * FROM matching_plates WHERE id IN ({placeholders})", tuple(cleaned)
        ).fetchall():
            targets.extend(write_hooks.record_plate_upsert_in_tx(conn, dict(row)))
        for wrow in conn.execute(
            f"SELECT * FROM matching_plate_wells WHERE plate_id IN ({placeholders})", tuple(cleaned)
        ).fetchall():
            targets.extend(write_hooks.record_plate_well_upsert_in_tx(conn, dict(wrow)))
        return targets

    def delete_panel(self, panel_id: str, *, cascade_assays: bool = False) -> bool:
        """删除配型谱面板；默认保留测定并将 panel_id 置空，cascade_assays=True 时级联删除。"""
        now = datetime.now().isoformat()
        with closing(self._connect()) as conn:
            affected_assays = conn.execute(
                "SELECT id, external_row_key, od_curve_json FROM phage_host_assays WHERE panel_id = ?",
                (panel_id,),
            ).fetchall()
            affected_plates = conn.execute(
                "SELECT id FROM matching_plates WHERE panel_id = ?",
                (panel_id,),
            ).fetchall()
            affected_wells = conn.execute(
                "SELECT id FROM matching_plate_wells WHERE plate_id IN (SELECT id FROM matching_plates WHERE panel_id = ?)",
                (panel_id,),
            ).fetchall()
            if cascade_assays:
                conn.execute("DELETE FROM phage_host_assays WHERE panel_id = ?", (panel_id,))
            else:
                conn.execute(
                    """
                    UPDATE phage_host_assays
                    SET panel_id = NULL, plate_id = NULL, well_label = NULL, updated_at = ?
                    WHERE panel_id = ?
                    """,
                    (now, panel_id),
                )
            conn.execute(
                "DELETE FROM matching_plate_wells WHERE plate_id IN (SELECT id FROM matching_plates WHERE panel_id = ?)",
                (panel_id,),
            )
            conn.execute("DELETE FROM matching_plates WHERE panel_id = ?", (panel_id,))
            cursor = conn.execute("DELETE FROM matching_panels WHERE id = ?", (panel_id,))
            deleted = cursor.rowcount > 0

            from src.backend.services.cloud_db import write_hooks

            targets: List[str] = []
            for wrow in affected_wells:
                targets.extend(write_hooks.record_plate_well_delete_in_tx(conn, str(wrow["id"])))
            for prow in affected_plates:
                targets.extend(write_hooks.record_plate_delete_in_tx(conn, str(prow["id"])))
            if cascade_assays:
                for row in affected_assays:
                    targets.extend(
                        write_hooks.record_assay_delete_in_tx(
                            conn,
                            str(row["id"]),
                            external_row_key=row["external_row_key"],
                            has_od_curve=bool(str(row["od_curve_json"] or "").strip()),
                        )
                    )
            else:
                targets.extend(
                    self._emit_assays_upsert_in_tx(
                        conn, [str(row["id"]) for row in affected_assays]
                    )
                )
            if deleted:
                targets.extend(write_hooks.record_panel_delete_in_tx(conn, panel_id))

            conn.commit()
        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)
        return deleted

    @staticmethod
    def _query_pushed_outbox_entities(
        conn: sqlite3.Connection,
        table_name: str,
        entity_ids: Sequence[str],
    ) -> set[str]:
        pushed: set[str] = set()
        if not entity_ids:
            return pushed
        for idx in range(0, len(entity_ids), 400):
            batch = list(entity_ids[idx : idx + 400])
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT DISTINCT entity_id
                FROM sync_outbox
                WHERE db_target = 'viral'
                  AND table_name = ?
                  AND status = 'pushed'
                  AND entity_id IN ({placeholders})
                """,
                (table_name, *batch),
            ).fetchall()
            for r in rows:
                pushed.add(str(r[0]))
        return pushed

    @staticmethod
    def _delete_unsent_outbox_entities(
        conn: sqlite3.Connection,
        table_name: str,
        entity_ids: Sequence[str],
    ) -> int:
        deleted = 0
        if not entity_ids:
            return 0
        for idx in range(0, len(entity_ids), 400):
            batch = list(entity_ids[idx : idx + 400])
            placeholders = ",".join("?" for _ in batch)
            cur = conn.execute(
                f"""
                DELETE FROM sync_outbox
                WHERE db_target = 'viral'
                  AND table_name = ?
                  AND status IN ('pending', 'failed')
                  AND entity_id IN ({placeholders})
                """,
                (table_name, *batch),
            )
            deleted += int(cur.rowcount or 0)
        return deleted

    def purge_orphan_plates_and_wells(self, *, emit_cloud_deletes: bool = True) -> Dict[str, int]:
        """清理所属 panel_id 已不存在的孤儿实验板与孤儿点位，撤单未推 Outbox 并对已推孤儿写出云端软删墓碑。"""
        now = datetime.now().isoformat()
        with closing(self._connect()) as conn:
            orphan_plate_ids = [
                str(r["id"])
                for r in conn.execute(
                    """
                    SELECT id FROM matching_plates
                    WHERE COALESCE(TRIM(panel_id), '') = ''
                       OR panel_id NOT IN (SELECT id FROM matching_panels)
                    """
                ).fetchall()
            ]
            orphan_well_ids = [
                str(r["id"])
                for r in conn.execute(
                    """
                    SELECT id FROM matching_plate_wells
                    WHERE COALESCE(TRIM(plate_id), '') = ''
                       OR plate_id NOT IN (
                           SELECT id FROM matching_plates
                           WHERE panel_id IN (SELECT id FROM matching_panels)
                       )
                    """
                ).fetchall()
            ]

            if not orphan_plate_ids and not orphan_well_ids:
                return {
                    "deleted_plates": 0,
                    "deleted_wells": 0,
                    "detached_assays": 0,
                    "cancelled_outbox_rows": 0,
                    "cloud_delete_plates": 0,
                    "cloud_delete_wells": 0,
                }

            detached_assays = 0
            for idx in range(0, len(orphan_plate_ids), 400):
                batch = orphan_plate_ids[idx : idx + 400]
                placeholders = ",".join("?" for _ in batch)
                cur = conn.execute(
                    f"""
                    UPDATE phage_host_assays
                    SET plate_id = NULL, well_label = NULL, updated_at = ?
                    WHERE plate_id IN ({placeholders})
                    """,
                    (now, *batch),
                )
                detached_assays += int(cur.rowcount or 0)

            for idx in range(0, len(orphan_well_ids), 400):
                batch = orphan_well_ids[idx : idx + 400]
                placeholders = ",".join("?" for _ in batch)
                conn.execute(f"DELETE FROM matching_plate_wells WHERE id IN ({placeholders})", batch)

            for idx in range(0, len(orphan_plate_ids), 400):
                batch = orphan_plate_ids[idx : idx + 400]
                placeholders = ",".join("?" for _ in batch)
                conn.execute(f"DELETE FROM matching_plates WHERE id IN ({placeholders})", batch)

            existing_tables = {
                str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            cancelled_outbox_rows = 0
            cloud_delete_plates = 0
            cloud_delete_wells = 0
            targets: List[str] = []

            if "sync_outbox" in existing_tables:
                pushed_wells = self._query_pushed_outbox_entities(conn, "matching_plate_wells", orphan_well_ids)
                pushed_plates = self._query_pushed_outbox_entities(conn, "matching_plates", orphan_plate_ids)
                cancelled_outbox_rows += self._delete_unsent_outbox_entities(
                    conn, "matching_plate_wells", orphan_well_ids
                )
                cancelled_outbox_rows += self._delete_unsent_outbox_entities(
                    conn, "matching_plates", orphan_plate_ids
                )
                if emit_cloud_deletes and (pushed_wells or pushed_plates):
                    from src.backend.services.cloud_db import write_hooks

                    for wid in sorted(pushed_wells):
                        targets.extend(write_hooks.record_plate_well_delete_in_tx(conn, wid))
                        cloud_delete_wells += 1
                    for pid in sorted(pushed_plates):
                        targets.extend(write_hooks.record_plate_delete_in_tx(conn, pid))
                        cloud_delete_plates += 1

            conn.commit()

        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)

        return {
            "deleted_plates": len(orphan_plate_ids),
            "deleted_wells": len(orphan_well_ids),
            "detached_assays": detached_assays,
            "cancelled_outbox_rows": cancelled_outbox_rows,
            "cloud_delete_plates": cloud_delete_plates,
            "cloud_delete_wells": cloud_delete_wells,
        }

    # ─── 配型实验板与点位 (matching_plates / matching_plate_wells) ────

    @staticmethod
    def _row_to_plate(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "panel_id": row["panel_id"],
            "plate_no": row["plate_no"],
            "host_strain_id": row["host_strain_id"],
            "host_name": row["host_name"],
            "host_species": row["host_species"],
            "block_index": int(row["block_index"] or 1),
            "replicate_index": int(row["replicate_index"] or 1),
            "capacity": int(row["capacity"] or 0),
            "layout": _deserialize_json_field(row["layout_json"], context="plate.layout"),
            "orientation": _deserialize_json_field(row["orientation_json"], context="plate.orientation"),
            "status": row["status"] or "designed",
            "spotted_at": row["spotted_at"],
            "read_at": row["read_at"],
            "notes": row["notes"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _row_to_well(row: sqlite3.Row) -> Dict[str, Any]:
        keys = row.keys()
        return {
            "id": row["id"],
            "plate_id": row["plate_id"],
            "well_label": row["well_label"],
            "well_index": int(row["well_index"] or 0),
            "row": row["row"],
            "col": row["col"],
            "pos_x": row["pos_x"],
            "pos_y": row["pos_y"],
            "phage_sample_id": row["phage_sample_id"],
            "phage_name": row["phage_name"],
            "well_status": (row["well_status"] if "well_status" in keys else None) or "normal",
            "notes": row["notes"] if "notes" in keys else None,
        }

    def list_plates(self, panel_id: str) -> List[Dict[str, Any]]:
        """列出某实验的全部板及点位指派/读数进度摘要。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT p.*,
                    (SELECT COUNT(*) FROM matching_plate_wells w WHERE w.plate_id = p.id) AS well_count,
                    (SELECT COUNT(*) FROM matching_plate_wells w
                        WHERE w.plate_id = p.id AND w.phage_sample_id IS NOT NULL) AS assigned_count,
                    (SELECT COUNT(*) FROM phage_host_assays a WHERE a.plate_id = p.id) AS read_count
                FROM matching_plates p
                WHERE p.panel_id = ?
                ORDER BY p.block_index ASC, p.replicate_index ASC, p.plate_no ASC
                """,
                (panel_id,),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for row in rows:
                item = self._row_to_plate(row)
                item["well_count"] = int(row["well_count"] or 0)
                item["assigned_count"] = int(row["assigned_count"] or 0)
                item["read_count"] = int(row["read_count"] or 0)
                out.append(item)
            return out

    def get_plate(self, plate_id: str) -> Optional[Dict[str, Any]]:
        """查询单板详情（含点位指派与已存读数）。"""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM matching_plates WHERE id = ?", (plate_id,)).fetchone()
            if row is None:
                return None
            plate = self._row_to_plate(row)
            wells = conn.execute(
                "SELECT * FROM matching_plate_wells WHERE plate_id = ? ORDER BY well_index ASC",
                (plate_id,),
            ).fetchall()
            assays = conn.execute(
                "SELECT * FROM phage_host_assays WHERE plate_id = ? ORDER BY well_label ASC",
                (plate_id,),
            ).fetchall()
            plate["wells"] = [self._row_to_well(w) for w in wells]
            plate["assays"] = [self._row_to_assay(a) for a in assays]
            plate["well_count"] = len(plate["wells"])
            plate["assigned_count"] = sum(1 for w in plate["wells"] if w["phage_sample_id"])
            plate["read_count"] = len(plate["assays"])
            return plate

    def create_plates(
        self,
        plates: Sequence[Mapping[str, Any]],
        *,
        prune_panel_id: Optional[str] = None,
    ) -> List[str]:
        """幂等写入板与点位：已存在的未读未锁定板按新设计同步重建，可选清理超出范围的未读旧板。"""
        now = datetime.now().isoformat()
        saved_ids: List[str] = []
        targets_outbox: List[str] = []
        with closing(self._connect()) as conn:
            def _insert_wells(target_plate_id: str, wells: Sequence[Mapping[str, Any]]) -> None:
                for well in wells:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO matching_plate_wells (
                            id, plate_id, well_label, well_index, row, col,
                            pos_x, pos_y, phage_sample_id, phage_name,
                            well_status, notes, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            f"well_{uuid.uuid4().hex[:12]}",
                            target_plate_id,
                            str(_pick(well, "well_label", "wellLabel", default="") or "").strip(),
                            _to_int_or_default(_pick(well, "well_index", "wellIndex"), 0),
                            _pick(well, "row"),
                            _pick(well, "col"),
                            float(_pick(well, "pos_x", "posX", default=0.0) or 0.0),
                            float(_pick(well, "pos_y", "posY", default=0.0) or 0.0),
                            _pick(well, "phage_sample_id", "phageSampleId"),
                            _pick(well, "phage_name", "phageName"),
                            str(_pick(well, "well_status", "wellStatus", default="normal") or "normal"),
                            _pick(well, "notes"),
                            now,
                            now,
                        ),
                    )

            for spec in plates:
                panel_id = str(_pick(spec, "panel_id", "panelId", default="") or "").strip()
                host_name = str(_pick(spec, "host_name", "hostName", default="") or "").strip()
                if not panel_id or not host_name:
                    continue
                block_index = _to_int_or_default(_pick(spec, "block_index", "blockIndex"), 1)
                replicate_index = _to_int_or_default(_pick(spec, "replicate_index", "replicateIndex"), 1)
                plate_id = str(_pick(spec, "id", default="") or "").strip() or f"plate_{uuid.uuid4().hex[:12]}"
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO matching_plates (
                        id, panel_id, plate_no, host_strain_id, host_name, host_species,
                        block_index, replicate_index, capacity, layout_json, orientation_json,
                        status, notes, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        plate_id,
                        panel_id,
                        str(_pick(spec, "plate_no", "plateNo", default="") or "").strip(),
                        _pick(spec, "host_strain_id", "hostStrainId"),
                        host_name,
                        _pick(spec, "host_species", "hostSpecies"),
                        block_index,
                        replicate_index,
                        _to_int_or_default(_pick(spec, "capacity"), 0),
                        _serialize_json_field(_pick(spec, "layout")),
                        _serialize_json_field(_pick(spec, "orientation")),
                        str(_pick(spec, "status", default="designed") or "designed"),
                        _pick(spec, "notes"),
                        now,
                        now,
                    ),
                )
                if cursor.rowcount == 0:
                    host_strain_id = str(_pick(spec, "host_strain_id", "hostStrainId", default="") or "").strip()
                    if host_strain_id:
                        existing = conn.execute(
                            """
                            SELECT id, layout_locked FROM matching_plates
                            WHERE panel_id = ? AND host_strain_id = ? AND block_index = ? AND replicate_index = ?
                            """,
                            (panel_id, host_strain_id, block_index, replicate_index),
                        ).fetchone()
                    else:
                        existing = conn.execute(
                            """
                            SELECT id, layout_locked FROM matching_plates
                            WHERE panel_id = ? AND host_name = ? AND block_index = ? AND replicate_index = ?
                            """,
                            (panel_id, host_name, block_index, replicate_index),
                        ).fetchone()
                    if existing is not None:
                        existing_id = str(existing["id"])
                        # 尚未录入读数、且点位未被手工调整的板，才按最新设计重建；
                        # 已录入读数或已手工调过点位/顺序的板保留原样，避免覆盖实验数据。
                        assay_count = 0
                        try:
                            row = conn.execute(
                                "SELECT COUNT(*) AS c FROM phage_host_assays WHERE plate_id = ?",
                                (existing_id,),
                            ).fetchone()
                            assay_count = int(row["c"] or 0) if row is not None else 0
                        except Exception:
                            assay_count = 0
                        locked = int(existing["layout_locked"] or 0) != 0
                        if assay_count == 0 and not locked:
                            old_well_rows = conn.execute(
                                "SELECT id FROM matching_plate_wells WHERE plate_id = ?", (existing_id,)
                            ).fetchall()
                            conn.execute(
                                "DELETE FROM matching_plate_wells WHERE plate_id = ?", (existing_id,)
                            )
                            from src.backend.services.cloud_db import write_hooks

                            for ow in old_well_rows:
                                targets_outbox.extend(write_hooks.record_plate_well_delete_in_tx(conn, str(ow["id"])))
                            conn.execute(
                                """
                                UPDATE matching_plates
                                SET plate_no = ?, host_name = ?, host_species = ?,
                                    capacity = ?, layout_json = ?, updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    str(_pick(spec, "plate_no", "plateNo", default="") or "").strip(),
                                    host_name,
                                    _pick(spec, "host_species", "hostSpecies"),
                                    _to_int_or_default(_pick(spec, "capacity"), 0),
                                    _serialize_json_field(_pick(spec, "layout")),
                                    now,
                                    existing_id,
                                ),
                            )
                            _insert_wells(existing_id, _pick(spec, "wells", default=[]) or [])
                        saved_ids.append(existing_id)
                    continue

                _insert_wells(plate_id, _pick(spec, "wells", default=[]) or [])
                saved_ids.append(plate_id)

            if prune_panel_id:
                keep_set = set(saved_ids)
                stale_rows = conn.execute(
                    """
                    SELECT p.id, p.layout_locked, p.status,
                           (SELECT COUNT(*) FROM phage_host_assays a WHERE a.plate_id = p.id) AS assay_cnt
                    FROM matching_plates p
                    WHERE p.panel_id = ?
                    """,
                    (prune_panel_id,),
                ).fetchall()
                stale_ids = [
                    str(r["id"])
                    for r in stale_rows
                    if str(r["id"]) not in keep_set
                    and int(r["assay_cnt"] or 0) == 0
                    and int(r["layout_locked"] or 0) == 0
                    and str(r["status"] or "") != "void"
                ]
                if stale_ids:
                    placeholders = ", ".join(["?"] * len(stale_ids))
                    stale_well_rows = conn.execute(
                        f"SELECT id FROM matching_plate_wells WHERE plate_id IN ({placeholders})",
                        tuple(stale_ids),
                    ).fetchall()
                    conn.execute(
                        f"DELETE FROM matching_plate_wells WHERE plate_id IN ({placeholders})",
                        tuple(stale_ids),
                    )
                    conn.execute(
                        f"DELETE FROM matching_plates WHERE id IN ({placeholders})",
                        tuple(stale_ids),
                    )
                    from src.backend.services.cloud_db import write_hooks

                    for wrow in stale_well_rows:
                        targets_outbox.extend(write_hooks.record_plate_well_delete_in_tx(conn, str(wrow["id"])))
                    for spid in stale_ids:
                        targets_outbox.extend(write_hooks.record_plate_delete_in_tx(conn, spid))
            targets_outbox.extend(self._emit_plates_and_wells_upsert_in_tx(conn, saved_ids))
            conn.commit()
        if targets_outbox:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets_outbox)
        return saved_ids

    def replace_well_bindings(self, plate_id: str, wells: Sequence[Mapping[str, Any]]) -> bool:
        """全量覆盖某板的点位绑定（用于交换、重排与手工指派）；改绑噬菌体时解绑旧孔位测定防错位。"""
        now = datetime.now().isoformat()
        targets: List[str] = []
        with closing(self._connect()) as conn:
            exists = conn.execute("SELECT id FROM matching_plates WHERE id = ?", (plate_id,)).fetchone()
            if exists is None:
                return False
            prev_rows = conn.execute(
                "SELECT id, well_label, phage_sample_id FROM matching_plate_wells WHERE plate_id = ?",
                (plate_id,),
            ).fetchall()
            prev_phage_by_label = {
                str(r["well_label"]): str(r["phage_sample_id"] or "").strip() for r in prev_rows
            }
            next_phage_by_label = {
                str(_pick(w, "well_label", "wellLabel", default="") or "").strip(): str(
                    _pick(w, "phage_sample_id", "phageSampleId", default="") or ""
                ).strip()
                for w in wells
            }
            changed_labels = [
                label
                for label, prev_pid in prev_phage_by_label.items()
                if prev_pid and next_phage_by_label.get(label, "") != prev_pid
            ]
            unbound_assay_ids: List[str] = []
            if changed_labels:
                placeholders = ", ".join(["?"] * len(changed_labels))
                unbound_assay_ids = [
                    str(r["id"])
                    for r in conn.execute(
                        f"SELECT id FROM phage_host_assays WHERE plate_id = ? AND well_label IN ({placeholders})",
                        (plate_id, *changed_labels),
                    ).fetchall()
                ]
                conn.execute(
                    f"""
                    UPDATE phage_host_assays
                    SET plate_id = NULL, well_label = NULL, updated_at = ?
                    WHERE plate_id = ? AND well_label IN ({placeholders})
                    """,
                    (now, plate_id, *changed_labels),
                )
            conn.execute("DELETE FROM matching_plate_wells WHERE plate_id = ?", (plate_id,))
            from src.backend.services.cloud_db import write_hooks

            for prow in prev_rows:
                targets.extend(write_hooks.record_plate_well_delete_in_tx(conn, str(prow["id"])))
            for well in wells:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO matching_plate_wells (
                        id, plate_id, well_label, well_index, row, col,
                        pos_x, pos_y, phage_sample_id, phage_name,
                        well_status, notes, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"well_{uuid.uuid4().hex[:12]}",
                        plate_id,
                        str(_pick(well, "well_label", "wellLabel", default="") or "").strip(),
                        _to_int_or_default(_pick(well, "well_index", "wellIndex"), 0),
                        _pick(well, "row"),
                        _pick(well, "col"),
                        float(_pick(well, "pos_x", "posX", default=0.0) or 0.0),
                        float(_pick(well, "pos_y", "posY", default=0.0) or 0.0),
                        _pick(well, "phage_sample_id", "phageSampleId"),
                        _pick(well, "phage_name", "phageName"),
                        str(_pick(well, "well_status", "wellStatus", default="normal") or "normal"),
                        _pick(well, "notes"),
                        now,
                        now,
                    ),
                )
            conn.execute(
                "UPDATE matching_plates SET layout_locked = 1, updated_at = ? WHERE id = ?",
                (now, plate_id),
            )
            targets.extend(self._emit_plates_and_wells_upsert_in_tx(conn, [plate_id]))
            if unbound_assay_ids:
                targets.extend(self._emit_assays_upsert_in_tx(conn, unbound_assay_ids))
            conn.commit()
        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)
        return True

    def set_plate_status(self, plate_id: str, status: str, notes: Optional[str] = None) -> bool:
        """更新板状态（designed / spotted / read / void），写入对应时间戳并同步实验面板状态。"""
        now = datetime.now().isoformat()
        targets: List[str] = []
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT panel_id FROM matching_plates WHERE id = ?", (plate_id,)).fetchone()
            if row is None:
                return False
            panel_id = str(row["panel_id"] or "").strip()
            extra_set = ""
            params: List[Any] = [status, notes]
            if status == "read":
                extra_set = ", read_at = ?"
                params.append(now)
            elif status == "spotted":
                extra_set = ", spotted_at = ?"
                params.append(now)
            params.extend([now, plate_id])
            cursor = conn.execute(
                f"UPDATE matching_plates SET status = ?, notes = COALESCE(?, notes){extra_set}, updated_at = ? WHERE id = ?",
                tuple(params),
            )
            from src.backend.services.cloud_db import write_hooks

            plate_row = conn.execute("SELECT * FROM matching_plates WHERE id = ?", (plate_id,)).fetchone()
            if plate_row is not None:
                targets.extend(write_hooks.record_plate_upsert_in_tx(conn, dict(plate_row)))
            if panel_id:
                active_statuses = [
                    str(r["status"] or "")
                    for r in conn.execute(
                        "SELECT status FROM matching_plates WHERE panel_id = ? AND status <> 'void'",
                        (panel_id,),
                    ).fetchall()
                ]
                if active_statuses:
                    if all(st == "read" for st in active_statuses):
                        panel_status = "completed"
                    elif any(st in {"read", "spotted"} for st in active_statuses):
                        panel_status = "in_progress"
                    else:
                        panel_status = "designed"
                    conn.execute(
                        "UPDATE matching_panels SET status = ?, updated_at = ? WHERE id = ?",
                        (panel_status, now, panel_id),
                    )
                    panel_row = conn.execute("SELECT * FROM matching_panels WHERE id = ?", (panel_id,)).fetchone()
                    if panel_row is not None:
                        targets.extend(write_hooks.record_panel_upsert_in_tx(conn, dict(panel_row)))
            conn.commit()
            updated = cursor.rowcount > 0
        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)
        return updated

    def get_plate_assay_index(self, plate_id: str) -> Dict[str, Dict[str, Any]]:
        """返回 {well_label: 完整测定字典}，用于整板读数幂等定位并保留原有备注与条件字段。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM phage_host_assays WHERE plate_id = ?",
                (plate_id,),
            ).fetchall()
            return {
                str(row["well_label"]): self._row_to_assay(row)
                for row in rows
                if str(row["well_label"] or "").strip()
            }

    # ─── 宿主谱测定 (phage_host_assays) ────────────────────────

    @staticmethod
    def _row_to_assay(row: sqlite3.Row) -> Dict[str, Any]:
        cond_raw = row["condition_json"]
        od_raw = row["od_curve_json"]
        return {
            "id": row["id"],
            "panel_id": row["panel_id"],
            "phage_sample_id": row["phage_sample_id"],
            "phage_name": row["phage_name"],
            "host_strain_id": row["host_strain_id"],
            "host_name": row["host_name"],
            "host_species": row["host_species"],
            "assay_type": row["assay_type"],
            "lysis_score": row["lysis_score"],
            "eop": row["eop"],
            "spot_grade": row["spot_grade"],
            "plaque_diameter_mm": row["plaque_diameter_mm"],
            "halo_diameter_mm": row["halo_diameter_mm"],
            "moi": row["moi"],
            "assay_date": row["assay_date"],
            "operator": row["operator"],
            "notes": row["notes"],
            "condition_json": cond_raw,
            "condition": _deserialize_json_field(cond_raw, context="assay.condition"),
            "replicate_index": row["replicate_index"] if row["replicate_index"] is not None else 1,
            "growth_inhibition_pct": row["growth_inhibition_pct"],
            "auc_ratio": row["auc_ratio"],
            "od_curve_json": od_raw,
            "od_curve": _deserialize_json_field(od_raw, context="assay.od_curve"),
            "source_type": row["source_type"] or "manual",
            "source_connector_id": row["source_connector_id"],
            "external_row_key": row["external_row_key"],
            "synced_at": row["synced_at"],
            "is_verified": bool(row["is_verified"]) if row["is_verified"] is not None else True,
            "plate_id": row["plate_id"] if "plate_id" in row.keys() else None,
            "well_label": row["well_label"] if "well_label" in row.keys() else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_assay(self, assay_id: str) -> Optional[Dict[str, Any]]:
        """按 ID 查询单条测定记录。"""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM phage_host_assays WHERE id = ?", (assay_id,)).fetchone()
            return self._row_to_assay(row) if row else None

    def list_assays(
        self,
        panel_id: Optional[str] = None,
        phage_sample_id: Optional[str] = None,
        host_strain_id: Optional[str] = None,
        host_name: Optional[str] = None,
        source_type: Optional[str] = None,
        limit: int = 5000,
        include_void_plates: bool = False,
    ) -> List[Dict[str, Any]]:
        """按多维度条件过滤查询宿主谱测定列表；默认排除已作废实验板的读数。"""
        clauses: List[str] = []
        params: List[Any] = []
        filters = (
            ("a.panel_id = ?", panel_id),
            ("a.phage_sample_id = ?", phage_sample_id),
            ("a.host_strain_id = ?", host_strain_id),
            ("a.host_name = ?", host_name),
            ("a.source_type = ?", source_type),
        )
        for sql_frag, val in filters:
            if val is not None and val.strip() != "":
                clauses.append(sql_frag)
                params.append(val.strip())

        if not include_void_plates:
            clauses.append(self._ACTIVE_ASSAY_SQL)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, limit))

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT a.* FROM phage_host_assays a {where_sql} ORDER BY a.updated_at DESC, a.created_at DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [self._row_to_assay(r) for r in rows]

    @staticmethod
    def _find_existing_assay(
        cursor: sqlite3.Cursor,
        explicit_id: str,
        connector_id: Optional[str],
        external_row_key: Optional[str],
        panel_id: Optional[str],
    ) -> Optional[sqlite3.Row]:
        if explicit_id:
            row = cursor.execute(
                "SELECT id, created_at, plate_id, well_label FROM phage_host_assays WHERE id = ?",
                (explicit_id,),
            ).fetchone()
            if row:
                return row
        if connector_id and external_row_key:
            if panel_id:
                row = cursor.execute(
                    """
                    SELECT id, created_at, plate_id, well_label FROM phage_host_assays
                    WHERE source_connector_id = ? AND external_row_key = ? AND panel_id = ?
                    """,
                    (connector_id, external_row_key, panel_id),
                ).fetchone()
            else:
                row = cursor.execute(
                    """
                    SELECT id, created_at, plate_id, well_label FROM phage_host_assays
                    WHERE source_connector_id = ? AND external_row_key = ?
                    """,
                    (connector_id, external_row_key),
                ).fetchone()
            if row:
                return row
        return None

    def upsert_assays_batch(
        self,
        items: Sequence[Mapping[str, Any]],
        default_panel_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """批量新增或幂等更新宿主谱测定记录。"""
        now = datetime.now().isoformat()
        inserted_count = 0
        updated_count = 0
        saved_ids: List[str] = []
        skipped: List[Dict[str, Any]] = []

        with closing(self._connect()) as conn:
            cursor = conn.cursor()
            for idx, item in enumerate(items):
                prepared = self._prepare_assay_params(item, default_panel_id=default_panel_id, now=now, cursor=cursor)
                if prepared is None:
                    skipped.append({"index": idx, "reason": "缺少有效的噬菌体或宿主名称"})
                    continue
                is_update, assay_id, params = prepared
                cursor.execute(
                    """
                    INSERT OR REPLACE INTO phage_host_assays (
                        id, phage_sample_id, host_strain_id, host_name, host_species,
                        assay_type, lysis_score, eop, spot_grade, plaque_diameter_mm,
                        halo_diameter_mm, moi, assay_date, operator, notes,
                        created_at, updated_at,
                        panel_id, phage_name, condition_json, replicate_index,
                        growth_inhibition_pct, auc_ratio, od_curve_json,
                        source_type, source_connector_id, external_row_key,
                        synced_at, is_verified, plate_id, well_label
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    params,
                )
                saved_ids.append(assay_id)
                if is_update:
                    updated_count += 1
                else:
                    inserted_count += 1
            targets = self._emit_assays_upsert_in_tx(conn, saved_ids)
            conn.commit()
            if targets:
                from src.backend.services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)

            saved_items: List[Dict[str, Any]] = []
            for aid in saved_ids:
                row = conn.execute("SELECT * FROM phage_host_assays WHERE id = ?", (aid,)).fetchone()
                if row:
                    saved_items.append(self._row_to_assay(row))

        return {
            "count": len(saved_items),
            "inserted_count": inserted_count,
            "updated_count": updated_count,
            "skipped_count": len(skipped),
            "skipped": skipped,
            "items": saved_items,
        }

    def _prepare_assay_params(
        self,
        item: Mapping[str, Any],
        *,
        default_panel_id: Optional[str],
        now: str,
        cursor: sqlite3.Cursor,
    ) -> Optional[Tuple[bool, str, Tuple[Any, ...]]]:
        raw_phage_id = str(_pick(item, "phage_sample_id", "phageSampleId", default="") or "").strip()
        raw_phage_name = str(_pick(item, "phage_name", "phageName", default="") or "").strip()
        host_name = str(_pick(item, "host_name", "hostName", default="") or "").strip()

        if not raw_phage_id and raw_phage_name:
            raw_phage_id = f"ext:{raw_phage_name}"
        if not raw_phage_name and raw_phage_id.startswith("ext:"):
            raw_phage_name = raw_phage_id[4:]

        if not raw_phage_id or not host_name:
            return None

        panel_id_val = _pick(item, "panel_id", "panelId", default=default_panel_id)
        panel_id = str(panel_id_val).strip() if panel_id_val is not None and str(panel_id_val).strip() else None
        connector_id = _pick(item, "source_connector_id", "sourceConnectorId")
        external_key = _pick(item, "external_row_key", "externalRowKey")
        explicit_id = str(_pick(item, "id", default="") or "").strip()

        existing = self._find_existing_assay(cursor, explicit_id, connector_id, external_key, panel_id)
        if existing is not None:
            assay_id = str(existing["id"])
            created_at = existing["created_at"]
            is_update = True
        else:
            assay_id = explicit_id or f"assay_{uuid.uuid4().hex[:12]}"
            created_at = _pick(item, "created_at", "createdAt", default=now)
            is_update = False

        raw_grade = _pick(item, "spot_grade", "spotGrade")
        raw_score = _pick(item, "lysis_score", "lysisScore")
        spot_grade, lysis_score = normalize_spot_grade_and_score(raw_grade, raw_score)

        raw_cond = _pick(item, "condition", "condition_json", "conditionJson")
        raw_od = _pick(item, "od_curve", "odCurve", "od_curve_json", "odCurveJson")
        is_verified = 1 if bool(_pick(item, "is_verified", "isVerified", default=True)) else 0

        # 板/点位溯源与扩展条件：本次提交未携带时沿用旧值，避免其它写入路径抹掉已有信息
        raw_plate_id = _pick(item, "plate_id", "plateId")
        raw_well_label = _pick(item, "well_label", "wellLabel")
        plate_id_val = str(raw_plate_id).strip() if raw_plate_id is not None and str(raw_plate_id).strip() else None
        well_label_val = (
            str(raw_well_label).strip() if raw_well_label is not None and str(raw_well_label).strip() else None
        )
        if existing is not None:
            existing_keys = existing.keys()
            if plate_id_val is None and "plate_id" in existing_keys:
                plate_id_val = existing["plate_id"]
            if well_label_val is None and "well_label" in existing_keys:
                well_label_val = existing["well_label"]
            if raw_cond is None and "condition_json" in existing_keys:
                raw_cond = existing["condition_json"]
            if raw_od is None and "od_curve_json" in existing_keys:
                raw_od = existing["od_curve_json"]

        params = (
            assay_id,
            raw_phage_id,
            _pick(item, "host_strain_id", "hostStrainId"),
            host_name,
            _pick(item, "host_species", "hostSpecies"),
            str(_pick(item, "assay_type", "assayType", default="spot") or "spot"),
            lysis_score,
            _to_float_or_none(_pick(item, "eop")),
            spot_grade,
            _to_float_or_none(_pick(item, "plaque_diameter_mm", "plaqueDiameterMm")),
            _to_float_or_none(_pick(item, "halo_diameter_mm", "haloDiameterMm")),
            _to_float_or_none(_pick(item, "moi")),
            _pick(item, "assay_date", "assayDate"),
            _pick(item, "operator"),
            _pick(item, "notes"),
            created_at,
            now,
            panel_id,
            raw_phage_name or None,
            _serialize_json_field(raw_cond),
            _to_int_or_default(_pick(item, "replicate_index", "replicateIndex"), 1),
            _to_float_or_none(_pick(item, "growth_inhibition_pct", "growthInhibitionPct")),
            _to_float_or_none(_pick(item, "auc_ratio", "aucRatio")),
            _serialize_json_field(raw_od),
            str(_pick(item, "source_type", "sourceType", default="manual") or "manual"),
            connector_id,
            external_key,
            _pick(item, "synced_at", "syncedAt"),
            is_verified,
            plate_id_val,
            well_label_val,
        )
        return is_update, assay_id, params

    def save_od_curve(
        self,
        assay_id: str,
        points: Sequence[Mapping[str, Any]],
        control_points: Optional[Sequence[Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """计算 OD600 生长曲线 AUC 与抑制率并回写测定记录。"""
        existing = self.get_assay(assay_id)
        if existing is None:
            raise LookupError(f"测定记录不存在: {assay_id}")

        metrics = compute_od_curve_metrics(points, control_points)
        payload = {
            "treated": list(points),
            "control": list(control_points) if control_points is not None else None,
            "metrics": metrics,
        }
        now = datetime.now().isoformat()

        with closing(self._connect()) as conn:
            conn.execute(
                """
                UPDATE phage_host_assays
                SET od_curve_json = ?, auc_ratio = ?, growth_inhibition_pct = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, ensure_ascii=False),
                    metrics["auc_ratio"],
                    metrics["growth_inhibition_pct"],
                    now,
                    assay_id,
                ),
            )
            targets = self._emit_assays_upsert_in_tx(conn, [assay_id])
            conn.commit()
        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)

        updated = self.get_assay(assay_id)
        if updated is None:
            raise RuntimeError(f"回写 OD 曲线后未找到测定记录: {assay_id}")
        updated["od_metrics"] = metrics
        return updated

    # ─── 实体自动绑定与一键逻辑入库 ────────────────────────────

    def get_record_names_by_ids(self, record_ids: Sequence[str]) -> Dict[str, str]:
        """批量查询 records 表中的展示名称。"""
        cleaned = sorted({rid.strip() for rid in record_ids if rid and rid.strip()})
        if not cleaned:
            return {}
        out: Dict[str, str] = {}
        with closing(self._connect()) as conn:
            for idx in range(0, len(cleaned), 500):
                chunk = cleaned[idx : idx + 500]
                placeholders = ", ".join(["?"] * len(chunk))
                rows = conn.execute(
                    f"SELECT id, name, sample_code FROM records WHERE id IN ({placeholders})",
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    out[str(row["id"])] = str(row["name"] or row["sample_code"] or row["id"])
        return out

    @staticmethod
    def _build_record_indices(records: Sequence[sqlite3.Row]) -> Dict[str, Dict[str, List[sqlite3.Row]]]:
        by_code: Dict[str, List[sqlite3.Row]] = {}
        by_acc: Dict[str, List[sqlite3.Row]] = {}
        by_name: Dict[str, List[sqlite3.Row]] = {}
        for rec in records:
            for field, bucket in (("sample_code", by_code), ("accession", by_acc), ("name", by_name)):
                val = str(rec[field] or "").strip().lower()
                if val:
                    bucket.setdefault(val, []).append(rec)
        return {"sample_code": by_code, "accession": by_acc, "name": by_name}

    @staticmethod
    def _match_unique_record(
        keys: Sequence[str],
        indices: Mapping[str, Mapping[str, List[sqlite3.Row]]],
        *,
        preferred_sample_type: str,
    ) -> Tuple[Optional[sqlite3.Row], str]:
        """按 sample_code -> accession -> name 优先级寻找唯一匹配记录。"""
        clean_keys = [k.strip().lower() for k in keys if k and k.strip()]
        if not clean_keys:
            return None, "missing_key"

        for tier in ("sample_code", "accession", "name"):
            tier_map = indices[tier]
            for key in clean_keys:
                hits = tier_map.get(key)
                if not hits:
                    continue
                if len(hits) == 1:
                    return hits[0], "matched"
                typed_hits = [r for r in hits if str(r["sample_type"] or "").strip().lower() == preferred_sample_type]
                if len(typed_hits) == 1:
                    return typed_hits[0], "matched"
                return None, "ambiguous"
        return None, "not_found"

    def resolve_entities(self, panel_id: Optional[str] = None) -> Dict[str, Any]:
        """扫描未绑定实体并按 sample_code -> accession -> name 优先级自动回填关联。"""
        with closing(self._connect()) as conn:
            rec_rows = conn.execute(
                "SELECT id, name, sample_code, accession, sample_type, species FROM records"
            ).fetchall()
            valid_record_ids = {str(r["id"]) for r in rec_rows}
            indices = self._build_record_indices(rec_rows)

            if panel_id:
                assay_rows = conn.execute(
                    "SELECT * FROM phage_host_assays WHERE panel_id = ?", (panel_id,)
                ).fetchall()
            else:
                assay_rows = conn.execute("SELECT * FROM phage_host_assays").fetchall()

            auto_linked_count = 0
            unresolved_phages_map: Dict[str, Dict[str, Any]] = {}
            unresolved_hosts_map: Dict[str, Dict[str, Any]] = {}
            now = datetime.now().isoformat()

            for row in assay_rows:
                assay_id = str(row["id"])
                pid = str(row["phage_sample_id"] or "").strip()
                p_name = str(row["phage_name"] or "").strip()
                if not pid or pid.startswith("ext:") or pid not in valid_record_ids:
                    p_candidates = [p_name, pid[4:] if pid.startswith("ext:") else pid]
                    matched, reason = self._match_unique_record(
                        p_candidates, indices, preferred_sample_type="phage"
                    )
                    if matched is not None:
                        conn.execute(
                            """
                            UPDATE phage_host_assays
                            SET phage_sample_id = ?, phage_name = COALESCE(NULLIF(phage_name, ''), ?), updated_at = ?
                            WHERE id = ?
                            """,
                            (str(matched["id"]), str(matched["name"]), now, assay_id),
                        )
                        auto_linked_count += 1
                    else:
                        u_key = p_name or pid
                        entry = unresolved_phages_map.setdefault(
                            u_key,
                            {
                                "phage_key": u_key,
                                "phage_sample_id": pid,
                                "phage_name": p_name or (pid[4:] if pid.startswith("ext:") else pid),
                                "reason": reason,
                                "suggested_sample_type": "phage",
                                "assay_ids": [],
                                "assay_count": 0,
                            },
                        )
                        entry["assay_ids"].append(assay_id)
                        entry["assay_count"] += 1

                hid = str(row["host_strain_id"] or "").strip()
                h_name = str(row["host_name"] or "").strip()
                if not hid or hid.startswith("ext:") or hid not in valid_record_ids:
                    matched_h, reason_h = self._match_unique_record(
                        [h_name, hid[4:] if hid.startswith("ext:") else hid],
                        indices,
                        preferred_sample_type="bacteria",
                    )
                    if matched_h is not None:
                        conn.execute(
                            """
                            UPDATE phage_host_assays
                            SET host_strain_id = ?,
                                host_species = COALESCE(NULLIF(host_species, ''), ?),
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (str(matched_h["id"]), matched_h["species"], now, assay_id),
                        )
                        auto_linked_count += 1
                    else:
                        entry_h = unresolved_hosts_map.setdefault(
                            h_name,
                            {
                                "host_name": h_name,
                                "host_species": row["host_species"],
                                "reason": reason_h,
                                "suggested_sample_type": "bacteria",
                                "assay_ids": [],
                                "assay_count": 0,
                            },
                        )
                        entry_h["assay_ids"].append(assay_id)
                        entry_h["assay_count"] += 1

            conn.commit()

        return {
            "auto_linked_count": auto_linked_count,
            "unresolved_phages": list(unresolved_phages_map.values()),
            "unresolved_hosts": list(unresolved_hosts_map.values()),
        }

    def auto_create_missing_records(self, entities: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        """将确认的未建档噬菌体/宿主一键逻辑入库至 records 并回填测定关联。"""
        now = datetime.now().isoformat()
        created_records: List[Dict[str, Any]] = []
        created_ids: List[str] = []
        backfilled_assay_ids: List[str] = []
        updated_assays_count = 0

        with closing(self._connect()) as conn:
            valid_ids = {str(r["id"]) for r in conn.execute("SELECT id FROM records").fetchall()}
            for entity in entities:
                raw_role = str(
                    _pick(entity, "role", "entity_role", "entityRole", "sample_type", "sampleType", default="phage")
                    or "phage"
                ).strip().lower()
                sample_type = "Phage" if raw_role == "phage" else "Bacteria"
                name = str(_pick(entity, "name", "phage_name", "phageName", "host_name", "hostName", default="") or "").strip()
                if not name:
                    continue

                rec_id = f"smp_{uuid.uuid4().hex[:12]}"
                species = _pick(entity, "species", "host_species", "hostSpecies")
                accession = _pick(entity, "accession")
                sample_code = _pick(entity, "sample_code", "sampleCode")
                strain = _pick(entity, "strain")
                source = _pick(entity, "source", default="biobank_matching")
                meta_str = json.dumps({"logical_only": True, "source": "auto_create"}, ensure_ascii=False)

                conn.execute(
                    """
                    INSERT INTO records (
                        id, name, accession, species, strain, sample_type,
                        sequence_type, source, host, collection_date,
                        freezer_id, shelf_id, cabinet_id, drawer_id, box_id, position,
                        metadata, added_at, sample_code
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL, NULL, ?, ?, ?)
                    """,
                    (
                        rec_id,
                        name,
                        accession,
                        species,
                        strain,
                        sample_type,
                        _pick(entity, "sequence_type", "sequenceType"),
                        source,
                        _pick(entity, "host"),
                        _pick(entity, "collection_date", "collectionDate"),
                        meta_str,
                        now,
                        sample_code,
                    ),
                )
                valid_ids.add(rec_id)
                created_ids.append(rec_id)
                created_records.append(
                    {
                        "id": rec_id,
                        "name": name,
                        "species": species,
                        "sample_type": sample_type,
                        "accession": accession,
                        "sample_code": sample_code,
                        "freezer_id": None,
                        "box_id": None,
                    }
                )

                panel_scope = _pick(entity, "panel_id", "panelId")
                updated_assays_count += self._backfill_assays_for_created_record(
                    conn,
                    rec_id=rec_id,
                    name=name,
                    sample_type=sample_type,
                    species=species,
                    explicit_ext_id=_pick(entity, "phage_sample_id", "phageSampleId"),
                    panel_scope=panel_scope,
                    valid_ids=valid_ids,
                    now=now,
                    updated_assay_ids=backfilled_assay_ids,
                )

            targets: List[str] = []
            if created_ids:
                placeholders = ", ".join(["?"] * len(created_ids))
                new_rec_rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM records WHERE id IN ({placeholders})",
                        tuple(created_ids),
                    ).fetchall()
                ]
                from src.backend.services.cloud_db import write_hooks

                targets.extend(
                    write_hooks.record_samples_upsert_in_tx(
                        conn, old_rows_by_id={}, new_rows=new_rec_rows
                    )
                )
            if backfilled_assay_ids:
                targets.extend(self._emit_assays_upsert_in_tx(conn, backfilled_assay_ids))

            conn.commit()
        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)

        return {
            "created_count": len(created_records),
            "updated_assays_count": updated_assays_count,
            "records": created_records,
        }

    # ─── 噬菌体 ⇄ 菌株裂解双向关联 (phage_host_assays) ──────────

    @staticmethod
    def _normalize_lysis_anchor_type(value: Any) -> str:
        """将前端/接口传入的发起方类型收敛为 phage / strain。"""
        raw = str(value or "").strip().lower()
        if raw in {"phage", "phages", "bacteriophage", "噬菌体"}:
            return "phage"
        if raw in {"strain", "host", "bacteria", "bacterium", "菌株", "细菌", "宿主菌", "宿主"}:
            return "strain"
        return ""

    @classmethod
    def _resolve_record_lysis_role(cls, sample_type: Any) -> str:
        """根据 records.sample_type 识别记录在裂解配对中的角色（phage / strain / 空表示未标注）。"""
        return cls._normalize_lysis_anchor_type(sample_type)

    @staticmethod
    def _fetch_record_rows(conn: sqlite3.Connection, record_ids: Sequence[str]) -> Dict[str, sqlite3.Row]:
        """批量读取 records 展示字段，供裂解关联补全对端名称与物种。"""
        cleaned = sorted({rid.strip() for rid in record_ids if rid and rid.strip()})
        out: Dict[str, sqlite3.Row] = {}
        for idx in range(0, len(cleaned), 500):
            chunk = cleaned[idx : idx + 500]
            placeholders = ", ".join(["?"] * len(chunk))
            rows = conn.execute(
                f"SELECT id, name, sample_code, species, sample_type, strain, accession "
                f"FROM records WHERE id IN ({placeholders})",
                tuple(chunk),
            ).fetchall()
            for row in rows:
                out[str(row["id"])] = row
        return out

    @staticmethod
    def _lysis_link_item(
        row: sqlite3.Row,
        *,
        direction: str,
        records: Mapping[str, sqlite3.Row],
    ) -> Dict[str, Any]:
        """将一条测定行投影为「裂解 / 被裂解」双向关联条目。"""
        if direction == "as_phage":
            partner_id = str(row["host_strain_id"] or "").strip() or None
            partner_name = str(row["host_name"] or "").strip()
            partner_species = row["host_species"]
            partner_type = "bacteria"
        else:
            partner_id = str(row["phage_sample_id"] or "").strip() or None
            partner_name = str(row["phage_name"] or "").strip()
            partner_species = None
            partner_type = "phage"

        partner_record = records.get(partner_id) if partner_id else None
        partner_sample_code = None
        partner_strain = None
        if partner_record is not None:
            partner_name = partner_name or str(partner_record["name"] or "")
            partner_species = partner_species or partner_record["species"]
            partner_sample_code = partner_record["sample_code"]
            partner_strain = partner_record["strain"]

        return {
            "assay_id": row["id"],
            "direction": direction,
            "partner_id": partner_id,
            "partner_name": partner_name or partner_id or "-",
            "partner_species": partner_species,
            "partner_sample_code": partner_sample_code,
            "partner_strain": partner_strain,
            "partner_type": partner_type,
            "phage_sample_id": row["phage_sample_id"],
            "phage_name": row["phage_name"],
            "host_strain_id": row["host_strain_id"],
            "host_name": row["host_name"],
            "assay_type": row["assay_type"],
            "lysis_score": row["lysis_score"],
            "spot_grade": row["spot_grade"],
            "eop": row["eop"],
            "assay_date": row["assay_date"],
            "operator": row["operator"],
            "notes": row["notes"],
            "panel_id": row["panel_id"],
            "source_type": row["source_type"] or "manual",
            "updated_at": row["updated_at"],
            "is_lytic": is_assay_lytic(row["lysis_score"], row["eop"], row["spot_grade"]),
        }

    @staticmethod
    def _group_lysis_rows(
        rows: Sequence[sqlite3.Row],
        *,
        direction: str,
        records: Mapping[str, sqlite3.Row],
    ) -> List[Dict[str, Any]]:
        """同一对端存在复孔/多面板测定时聚合为一条关联，保留最新一条可编辑。"""
        grouped: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            item = MatchingStore._lysis_link_item(row, direction=direction, records=records)
            key = item["partner_id"] or f"name:{str(item['partner_name']).strip().lower()}"
            current = grouped.get(key)
            if current is None:
                item["assay_count"] = 1
                item["assay_ids"] = [item["assay_id"]]
                grouped[key] = item
            else:
                current["assay_count"] += 1
                current["assay_ids"].append(item["assay_id"])
        return list(grouped.values())

    def list_lysis_links(self, record_id: str) -> Dict[str, Any]:
        """查询某记录的双向裂解关联：它裂解了哪些菌株 / 被哪些噬菌体裂解。"""
        rid = (record_id or "").strip()
        if not rid:
            raise ValueError("缺少记录 ID (record_id)")

        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM phage_host_assays
                WHERE phage_sample_id = ? OR host_strain_id = ?
                ORDER BY updated_at DESC, created_at DESC
                """,
                (rid, rid),
            ).fetchall()
            partner_ids: List[str] = []
            for row in rows:
                if str(row["phage_sample_id"] or "").strip() == rid:
                    partner_ids.append(str(row["host_strain_id"] or "").strip())
                else:
                    partner_ids.append(str(row["phage_sample_id"] or "").strip())
            records = self._fetch_record_rows(conn, partner_ids)
            as_phage = self._group_lysis_rows(
                [r for r in rows if str(r["phage_sample_id"] or "").strip() == rid],
                direction="as_phage",
                records=records,
            )
            as_host = self._group_lysis_rows(
                [r for r in rows if str(r["host_strain_id"] or "").strip() == rid],
                direction="as_host",
                records=records,
            )

        positive_as_phage_count = sum(1 for item in as_phage if item.get("is_lytic"))
        positive_as_host_count = sum(1 for item in as_host if item.get("is_lytic"))
        return {
            "record_id": rid,
            "as_phage": as_phage,
            "as_host": as_host,
            "count": len(as_phage) + len(as_host),
            "positive_as_phage_count": positive_as_phage_count,
            "positive_as_host_count": positive_as_host_count,
            "non_lytic_as_phage_count": len(as_phage) - positive_as_phage_count,
            "non_lytic_as_host_count": len(as_host) - positive_as_host_count,
        }

    def get_lysis_link_summary(self) -> Dict[str, Any]:
        """按记录统计具备实际裂解能力的关联数量（排除 0 分无裂解测定），与 _group_lysis_rows 同口径。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT phage_sample_id, host_strain_id, host_name, lysis_score, eop, spot_grade
                FROM phage_host_assays
                ORDER BY updated_at DESC, created_at DESC
                """
            ).fetchall()

        seen_pairs: set[Tuple[str, str]] = set()
        phage_hosts: Dict[str, set[str]] = {}
        host_phages: Dict[str, set[str]] = {}
        for row in rows:
            pid = str(row["phage_sample_id"] or "").strip()
            hid = str(row["host_strain_id"] or "").strip()
            h_name = str(row["host_name"] or "").strip()
            if not pid:
                continue
            host_key = hid if hid else (f"name:{h_name.lower()}" if h_name else "")
            if not host_key:
                continue
            pair = (pid, host_key)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            if not is_assay_lytic(row["lysis_score"], row["eop"], row["spot_grade"]):
                continue
            phage_hosts.setdefault(pid, set()).add(host_key)
            if hid and not hid.startswith("ext:"):
                host_phages.setdefault(hid, set()).add(pid)

        as_phage = {pid: len(hosts) for pid, hosts in phage_hosts.items() if hosts}
        as_host = {hid: len(phages) for hid, phages in host_phages.items() if phages}

        return {
            "as_phage": as_phage,
            "as_host": as_host,
            "total_links": sum(as_phage.values()),
        }

    @staticmethod
    def _find_prior_lysis_assay(
        cursor: sqlite3.Cursor,
        *,
        phage_id: str,
        host_id: str,
        host_name: str,
        explicit_id: str,
    ) -> Optional[sqlite3.Row]:
        """按 phage+host -> 显式 assay_id -> 未绑定历史名称记录 的优先级查找已有测定。"""
        prior = cursor.execute(
            """
            SELECT * FROM phage_host_assays
            WHERE phage_sample_id = ? AND host_strain_id = ?
            ORDER BY updated_at DESC, created_at DESC LIMIT 1
            """,
            (phage_id, host_id),
        ).fetchone()
        if prior is None and explicit_id:
            prior = cursor.execute(
                "SELECT * FROM phage_host_assays WHERE id = ?", (explicit_id,)
            ).fetchone()
        if prior is None:
            # 接管历史连接器按名称导入、尚未绑定实体的同类测定，避免重复登记
            prior = cursor.execute(
                """
                SELECT * FROM phage_host_assays
                WHERE phage_sample_id = ?
                  AND (host_strain_id IS NULL OR TRIM(host_strain_id) = '' OR host_strain_id LIKE 'ext:%')
                  AND LOWER(TRIM(host_name)) = LOWER(?)
                ORDER BY updated_at DESC, created_at DESC LIMIT 1
                """,
                (phage_id, host_name),
            ).fetchone()
        return prior

    @staticmethod
    def _resolve_lysis_grade_and_score(
        raw_target: Mapping[str, Any],
        prior: Optional[sqlite3.Row],
    ) -> Tuple[Any, Any]:
        """协调裂解等级与分值的更新策略，消除单字段改写造成的脏数据矛盾。"""
        raw_grade = _pick(raw_target, "spot_grade", "spotGrade")
        raw_score = _pick(raw_target, "lysis_score", "lysisScore")
        has_explicit_grade = raw_grade is not None and str(raw_grade).strip() != ""
        has_explicit_score = raw_score is not None and raw_score != ""

        if has_explicit_grade and not has_explicit_score:
            return raw_grade, None
        if raw_score is not None and raw_score != "" and not has_explicit_grade:
            prior_grade = prior["spot_grade"] if prior else None
            _, prior_grade_score = normalize_spot_grade_and_score(prior_grade, None)
            try:
                target_score_int = int(float(raw_score))
            except (TypeError, ValueError):
                target_score_int = None
            kept_grade = prior_grade if (prior_grade and prior_grade_score == target_score_int) else None
            return kept_grade, raw_score
        return (
            raw_grade if has_explicit_grade else (prior["spot_grade"] if prior else None),
            raw_score if has_explicit_score else (prior["lysis_score"] if prior else 3),
        )

    @classmethod
    def _build_lysis_assay_payload(
        cls,
        raw_target: Mapping[str, Any],
        *,
        phage_id: str,
        phage_name: str,
        host_id: str,
        host_name: str,
        host_species: Any,
        prior: Optional[sqlite3.Row],
        today: str,
    ) -> Dict[str, Any]:
        """组装用于 _prepare_assay_params 的完整裂解关联字典。"""
        resolved_grade, resolved_score = cls._resolve_lysis_grade_and_score(raw_target, prior)
        raw_eop = _pick_present(raw_target, "eop", default=(prior["eop"] if prior else None))
        raw_notes = _pick_present(raw_target, "notes", default=(prior["notes"] if prior else None))
        if isinstance(raw_notes, str) and not raw_notes.strip():
            raw_notes = None

        item: Dict[str, Any] = {
            "phage_sample_id": phage_id,
            "phage_name": phage_name,
            "host_strain_id": host_id,
            "host_name": host_name,
            "host_species": host_species or (prior["host_species"] if prior else None),
            "assay_type": _pick(
                raw_target, "assay_type", "assayType",
                default=(prior["assay_type"] if prior else "spot"),
            ),
            "lysis_score": resolved_score,
            "spot_grade": resolved_grade,
            "eop": raw_eop,
            "notes": raw_notes,
            "assay_date": _pick(
                raw_target, "assay_date", "assayDate",
                default=(prior["assay_date"] if prior else today),
            ),
            "operator": _pick(raw_target, "operator", default=(prior["operator"] if prior else None)),
            "panel_id": _pick(
                raw_target, "panel_id", "panelId",
                default=(prior["panel_id"] if prior else None),
            ),
            "plaque_diameter_mm": _pick(
                raw_target, "plaque_diameter_mm", "plaqueDiameterMm",
                default=(prior["plaque_diameter_mm"] if prior else None),
            ),
            "halo_diameter_mm": _pick(
                raw_target, "halo_diameter_mm", "haloDiameterMm",
                default=(prior["halo_diameter_mm"] if prior else None),
            ),
            "moi": _pick(raw_target, "moi", default=(prior["moi"] if prior else None)),
            "condition": _pick(
                raw_target, "condition", "condition_json",
                default=(prior["condition_json"] if prior else None),
            ),
            "replicate_index": _pick(
                raw_target, "replicate_index", "replicateIndex",
                default=(prior["replicate_index"] if prior else 1),
            ),
            "growth_inhibition_pct": _pick(
                raw_target, "growth_inhibition_pct", "growthInhibitionPct",
                default=(prior["growth_inhibition_pct"] if prior else None),
            ),
            "auc_ratio": _pick(
                raw_target, "auc_ratio", "aucRatio",
                default=(prior["auc_ratio"] if prior else None),
            ),
            "od_curve": _pick(
                raw_target, "od_curve", "od_curve_json",
                default=(prior["od_curve_json"] if prior else None),
            ),
            "source_type": prior["source_type"] if prior else "manual_link",
            "source_connector_id": prior["source_connector_id"] if prior else None,
            "external_row_key": prior["external_row_key"] if prior else None,
            "synced_at": prior["synced_at"] if prior else None,
            "is_verified": True,
        }
        if prior is not None:
            item["id"] = str(prior["id"])
            item["created_at"] = prior["created_at"]
        return item

    def save_lysis_links(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """登记或编辑「噬菌体裂解菌株」关联，按 phage+host 对去重后落盘。"""
        anchor_type = self._normalize_lysis_anchor_type(_pick(payload, "anchor_type", "anchorType"))
        anchor_id = str(_pick(payload, "anchor_record_id", "anchorRecordId", default="") or "").strip()
        targets = _pick(payload, "targets", default=[]) or []

        if not anchor_type:
            raise ValueError("缺少有效的发起方类型 (anchor_type)")
        if not anchor_id:
            raise ValueError("缺少发起方记录 ID (anchor_record_id)")
        if not isinstance(targets, (list, tuple)):
            raise ValueError("目标列表格式不正确 (targets)")

        now = datetime.now().isoformat()
        today = now[:10]
        created_count = 0
        updated_count = 0
        skipped: List[Dict[str, Any]] = []
        saved_ids: List[str] = []
        seen_targets: set[str] = set()

        with closing(self._connect()) as conn:
            cursor = conn.cursor()
            target_ids = [
                str(_pick(t, "record_id", "recordId", "partner_id", "partnerId", default="") or "").strip()
                for t in targets
                if isinstance(t, Mapping)
            ]
            records = self._fetch_record_rows(conn, [anchor_id, *target_ids])
            if anchor_id not in records:
                raise ValueError(f"发起方记录不存在: {anchor_id}")
            anchor_role = self._resolve_record_lysis_role(records[anchor_id]["sample_type"])
            if anchor_role and anchor_role != anchor_type:
                raise ValueError(f"发起方样本类型与裂解方向不匹配: {anchor_id}")
            expected_target_role = "strain" if anchor_type == "phage" else "phage"

            for idx, raw_target in enumerate(targets):
                if not isinstance(raw_target, Mapping):
                    skipped.append({"index": idx, "reason": "目标记录格式不正确"})
                    continue
                target_id = str(
                    _pick(raw_target, "record_id", "recordId", "partner_id", "partnerId", default="") or ""
                ).strip()
                if not target_id:
                    skipped.append({"index": idx, "reason": "缺少目标记录 ID"})
                    continue
                if target_id == anchor_id:
                    skipped.append({"index": idx, "record_id": target_id, "reason": "发起方与目标不能相同"})
                    continue
                if target_id in seen_targets:
                    skipped.append({"index": idx, "record_id": target_id, "reason": "同一批次重复目标"})
                    continue
                if target_id not in records:
                    skipped.append({"index": idx, "record_id": target_id, "reason": "目标记录不存在"})
                    continue
                target_role = self._resolve_record_lysis_role(records[target_id]["sample_type"])
                if target_role and target_role != expected_target_role:
                    skipped.append({"index": idx, "record_id": target_id, "reason": "目标样本类型与裂解方向不匹配"})
                    continue
                seen_targets.add(target_id)

                phage_id, host_id = (anchor_id, target_id) if anchor_type == "phage" else (target_id, anchor_id)
                phage_record, host_record = records[phage_id], records[host_id]
                phage_name = str(phage_record["name"] or phage_record["sample_code"] or phage_id).strip()
                host_name = str(host_record["name"] or host_record["sample_code"] or host_id).strip()
                explicit_id = str(_pick(raw_target, "assay_id", "assayId", default="") or "").strip()

                prior = self._find_prior_lysis_assay(
                    cursor,
                    phage_id=phage_id,
                    host_id=host_id,
                    host_name=host_name,
                    explicit_id=explicit_id,
                )
                item = self._build_lysis_assay_payload(
                    raw_target,
                    phage_id=phage_id,
                    phage_name=phage_name,
                    host_id=host_id,
                    host_name=host_name,
                    host_species=host_record["species"],
                    prior=prior,
                    today=today,
                )

                prepared = self._prepare_assay_params(item, default_panel_id=None, now=now, cursor=cursor)
                if prepared is None:
                    skipped.append({"index": idx, "record_id": target_id, "reason": "缺少有效的噬菌体或宿主名称"})
                    continue
                _, assay_id, params = prepared
                cursor.execute(
                    """
                    INSERT OR REPLACE INTO phage_host_assays (
                        id, phage_sample_id, host_strain_id, host_name, host_species,
                        assay_type, lysis_score, eop, spot_grade, plaque_diameter_mm,
                        halo_diameter_mm, moi, assay_date, operator, notes,
                        created_at, updated_at,
                        panel_id, phage_name, condition_json, replicate_index,
                        growth_inhibition_pct, auc_ratio, od_curve_json,
                        source_type, source_connector_id, external_row_key,
                        synced_at, is_verified, plate_id, well_label
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    params,
                )
                saved_ids.append(assay_id)
                if prior is not None:
                    updated_count += 1
                else:
                    created_count += 1

            targets = self._emit_assays_upsert_in_tx(conn, saved_ids)
            conn.commit()
            if targets:
                from src.backend.services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            saved_items: List[Dict[str, Any]] = []
            for aid in saved_ids:
                row = cursor.execute("SELECT * FROM phage_host_assays WHERE id = ?", (aid,)).fetchone()
                if row:
                    saved_items.append(self._row_to_assay(row))

        return {
            "anchor_type": anchor_type,
            "anchor_record_id": anchor_id,
            "created_count": created_count,
            "updated_count": updated_count,
            "skipped_count": len(skipped),
            "skipped": skipped,
            "items": saved_items,
        }

    def delete_lysis_link(self, assay_id: str) -> bool:
        """解除一条裂解关联；同一 phage+host 对的复孔测定一并清理。"""
        aid = (assay_id or "").strip()
        if not aid:
            return False

        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT phage_sample_id, host_strain_id FROM phage_host_assays WHERE id = ?", (aid,)
            ).fetchone()
            if row is None:
                return False
            phage_id = str(row["phage_sample_id"] or "").strip()
            host_id = str(row["host_strain_id"] or "").strip()
            if phage_id and host_id:
                old_assays = conn.execute(
                    "SELECT id, external_row_key, od_curve_json FROM phage_host_assays WHERE phage_sample_id = ? AND host_strain_id = ?",
                    (phage_id, host_id),
                ).fetchall()
                cursor = conn.execute(
                    "DELETE FROM phage_host_assays WHERE phage_sample_id = ? AND host_strain_id = ?",
                    (phage_id, host_id),
                )
            else:
                old_assays = conn.execute(
                    "SELECT id, external_row_key, od_curve_json FROM phage_host_assays WHERE id = ?",
                    (aid,),
                ).fetchall()
                cursor = conn.execute("DELETE FROM phage_host_assays WHERE id = ?", (aid,))
            deleted = cursor.rowcount > 0
            targets: List[str] = []
            if deleted:
                from src.backend.services.cloud_db import write_hooks

                for old_assay in old_assays:
                    targets.extend(
                        write_hooks.record_assay_delete_in_tx(
                            conn,
                            str(old_assay["id"]),
                            external_row_key=old_assay["external_row_key"],
                            has_od_curve=bool(str(old_assay["od_curve_json"] or "").strip()),
                        )
                    )
            conn.commit()
        if targets:
            from src.backend.services.cloud_db import write_hooks

            write_hooks.emit_after_commit(targets)
        return deleted

    @staticmethod
    def _backfill_assays_for_created_record(
        conn: sqlite3.Connection,
        *,
        rec_id: str,
        name: str,
        sample_type: str,
        species: Optional[str],
        explicit_ext_id: Optional[str],
        panel_scope: Optional[str],
        valid_ids: set[str],
        now: str,
        updated_assay_ids: Optional[List[str]] = None,
    ) -> int:
        updated = 0
        rows = conn.execute("SELECT id, panel_id, phage_sample_id, phage_name, host_strain_id, host_name FROM phage_host_assays").fetchall()
        norm_name = name.strip().lower()
        for row in rows:
            if panel_scope and row["panel_id"] != panel_scope:
                continue
            if (sample_type or "").strip().lower() == "phage":
                pid = str(row["phage_sample_id"] or "").strip()
                p_name = str(row["phage_name"] or "").strip().lower()
                is_unlinked = (not pid) or pid.startswith("ext:") or (pid not in valid_ids)
                matches_target = (
                    p_name == norm_name
                    or pid == f"ext:{name}"
                    or (explicit_ext_id and pid == explicit_ext_id)
                    or pid.lower() == norm_name
                )
                if is_unlinked and matches_target:
                    conn.execute(
                        """
                        UPDATE phage_host_assays
                        SET phage_sample_id = ?, phage_name = COALESCE(NULLIF(phage_name, ''), ?), updated_at = ?
                        WHERE id = ?
                        """,
                        (rec_id, name, now, row["id"]),
                    )
                    if updated_assay_ids is not None:
                        updated_assay_ids.append(str(row["id"]))
                    updated += 1
            else:
                hid = str(row["host_strain_id"] or "").strip()
                h_name = str(row["host_name"] or "").strip().lower()
                is_unlinked_h = (not hid) or hid.startswith("ext:") or (hid not in valid_ids)
                if is_unlinked_h and h_name == norm_name:
                    conn.execute(
                        """
                        UPDATE phage_host_assays
                        SET host_strain_id = ?, host_species = COALESCE(NULLIF(host_species, ''), ?), updated_at = ?
                        WHERE id = ?
                        """,
                        (rec_id, species, now, row["id"]),
                    )
                    if updated_assay_ids is not None:
                        updated_assay_ids.append(str(row["id"]))
                    updated += 1
        return updated
