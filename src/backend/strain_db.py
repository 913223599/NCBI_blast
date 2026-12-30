# -*- coding: utf-8 -*-
import csv
import io
import json
import logging
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = _PROJECT_ROOT / "database" / "strain.db"


def _default_db_path() -> Path:
    from .db_paths import resolve_default_db_path

    return resolve_default_db_path()


def _pick(data: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按优先级从字典中提取首个非 None 值。"""
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def _to_float_or_none(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    return float(value)


def _to_int_or_default(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    return int(value)


class StrainDBManager:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.logger = logging.getLogger(__name__)
        # 按线程隔离缓存数据库连接，避免 FastAPI 线程池跨线程复用 sqlite3.Connection 报错
        self._local = threading.local()
        self._conn_lock = threading.Lock()
        self._tracked_conns: List[sqlite3.Connection] = []
        self._conn_generation: int = 0
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """获取当前线程的数据库连接(带缓存与跨线程关闭代际自愈)。"""
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        local_gen: int = getattr(self._local, "generation", -1)
        if conn is None or local_gen != self._conn_generation:
            conn = sqlite3.connect(self.db_path)
            conn.row_factory = sqlite3.Row
            # 开启高并发读写模式与锁等待超时
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.conn = conn
            self._local.generation = self._conn_generation
            with self._conn_lock:
                self._tracked_conns.append(conn)
        return conn

    def _close_connection(self) -> None:
        """关闭当前线程缓存连接及所有受管连接，并推进代际号通知其他线程安全重建。"""
        with self._conn_lock:
            self._conn_generation += 1
            conns = list(self._tracked_conns)
            self._tracked_conns.clear()
        self._local.conn = None
        self._local.generation = -1
        for conn in conns:
            try:
                conn.close()
            except Exception as exc:
                self.logger.debug("关闭 StrainDB 缓存连接失败: %s", exc)

    def _init_db(self):
        """初始化数据库表结构及版本迁移"""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            # 1. 冰箱表 - 存储冰箱的基本信息和层级结构
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS freezers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    model TEXT,
                    location TEXT,
                    structure TEXT, -- 存储 shelves/cabinets/boxes 的 JSON 结构
                    created_at TEXT,
                    updated_at TEXT
                )
            ''')
            
            # 2. 样本记录表 - 存储具体的生物样本数据
            cursor.execute('''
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
                    metadata TEXT, -- 存储特定品类的元数据 JSON
                    added_at TEXT,
                    FOREIGN KEY (freezer_id) REFERENCES freezers (id)
                )
            ''')

            # 3. 动态升级：向 records 表追加缺失的字段 (P1 改动同步)
            # 通过 pragma table_info 检查列是否存在
            cursor.execute("PRAGMA table_info(records)")
            columns = [col[1] for col in cursor.fetchall()]
            
            new_columns = [
                ('sample_code', 'TEXT'),
                ('code_source', 'TEXT'),
                ('code_category', 'TEXT'),
                ('code_genus', 'TEXT'),
                ('code_species', 'TEXT'),
                ('code_passage', 'INTEGER'),
                ('code_serial', 'INTEGER'),
                ('sequence', 'TEXT'),
                ('country', 'TEXT')
            ]
            
            for col_name, col_type in new_columns:
                if col_name not in columns:
                    self.logger.info(f"Database Migration: Adding column {col_name} to records table")
                    cursor.execute(f"ALTER TABLE records ADD COLUMN {col_name} {col_type}")

            # 4. 进化树历史记录表
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS tree_history (
                    id TEXT PRIMARY KEY,
                    source_file TEXT,
                    name TEXT,
                    items_json TEXT, -- 存储 items 数组的 JSON
                    updated_at TEXT
                )
            ''')

            # 5. 系统配置表 - 存储通用全局设置
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS sys_config (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at TEXT
                )
            ''')

            # 6. 噬菌体宿主谱测定表
            cursor.execute('''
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
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_pha_phage ON phage_host_assays(phage_sample_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_pha_host ON phage_host_assays(host_name)')

            # 7. 样本与分析任务联动表
            cursor.execute('''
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
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_sal_sample ON sample_analysis_links(sample_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_sal_task ON sample_analysis_links(module, task_id)')

            # 8. 样本传代与效价批次表
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS sample_batches (
                    id TEXT PRIMARY KEY,
                    sample_id TEXT NOT NULL,
                    batch_code TEXT NOT NULL,
                    passage_number INTEGER DEFAULT 0,
                    initial_titer REAL,
                    current_titer REAL,
                    titer_unit TEXT DEFAULT 'PFU/mL',
                    volume_ul REAL,
                    storage_temp TEXT,
                    measured_at TEXT,
                    expires_at TEXT,
                    notes TEXT,
                    created_at TEXT,
                    updated_at TEXT
                )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_sb_sample ON sample_batches(sample_id)')

            from .services.biobank.schema import ensure_biobank_schema
            ensure_biobank_schema(cursor)

            conn.commit()
            conn.close()
            self.logger.info(f"Strain database initialized at {self.db_path}")
        except Exception as e:
            self.logger.error(f"Failed to initialize strain database: {e}")

    def save_freezer(self, freezer_data):
        """保存或更新冰箱"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            
            fid = freezer_data.get('id')
            name = freezer_data.get('name')
            model = freezer_data.get('model')
            location = freezer_data.get('location')
            # 这里的 shelves 包含嵌套结构，存为 JSON
            structure = json.dumps(freezer_data.get('shelves', []))
            now = datetime.now().isoformat()
            
            cursor.execute('''
                INSERT OR REPLACE INTO freezers (id, name, model, location, structure, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, COALESCE((SELECT created_at FROM freezers WHERE id=?), ?), ?)
            ''', (fid, name, model, location, structure, fid, now, now))

            cursor.execute("SELECT * FROM freezers WHERE id = ?", (fid,))
            saved_freezer = cursor.fetchone()
            targets: List[str] = []
            if saved_freezer is not None:
                from .services.cloud_db import write_hooks

                targets = write_hooks.record_freezer_upsert_in_tx(conn, dict(saved_freezer))

            conn.commit()
            if targets:
                from .services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            return True
        except Exception as e:
            self.logger.error(f"Error saving freezer: {e}")
            return False

    @staticmethod
    def _fetch_records_by_ids(
        cursor: sqlite3.Cursor,
        record_ids: List[str],
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
        rows_by_id: Dict[str, Dict[str, Any]] = {}
        ordered_rows: List[Dict[str, Any]] = []
        cleaned = [str(rid).strip() for rid in record_ids if str(rid or "").strip()]
        for idx in range(0, len(cleaned), 500):
            chunk = cleaned[idx : idx + 500]
            placeholders = ", ".join(["?"] * len(chunk))
            cursor.execute(f"SELECT * FROM records WHERE id IN ({placeholders})", tuple(chunk))
            for row in cursor.fetchall():
                d = dict(row)
                rid = str(d.get("id") or "")
                rows_by_id[rid] = d
                ordered_rows.append(d)
        return rows_by_id, ordered_rows

    @staticmethod
    def _fetch_cascade_children(
        cursor: sqlite3.Cursor,
        record_ids: List[str],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        if not record_ids:
            return [], [], []
        assays: List[Dict[str, Any]] = []
        links: List[Dict[str, Any]] = []
        batches: List[Dict[str, Any]] = []
        seen_assay_ids: set[str] = set()
        for idx in range(0, len(record_ids), 250):
            chunk = record_ids[idx : idx + 250]
            placeholders = ", ".join(["?"] * len(chunk))
            cursor.execute(
                f"""
                SELECT id, external_row_key, od_curve_json
                FROM phage_host_assays
                WHERE phage_sample_id IN ({placeholders}) OR host_strain_id IN ({placeholders})
                """,
                tuple(chunk) + tuple(chunk),
            )
            for row in cursor.fetchall():
                aid = str(row["id"])
                if aid not in seen_assay_ids:
                    seen_assay_ids.add(aid)
                    assays.append(dict(row))

            cursor.execute(
                f"SELECT sample_id, module, task_id FROM sample_analysis_links WHERE sample_id IN ({placeholders})",
                tuple(chunk),
            )
            links.extend(dict(r) for r in cursor.fetchall())

            cursor.execute(
                f"SELECT id, sample_id FROM sample_batches WHERE sample_id IN ({placeholders})",
                tuple(chunk),
            )
            batches.extend(dict(r) for r in cursor.fetchall())
        return assays, links, batches

    @staticmethod
    def _emit_cascade_children_tombstones(
        conn: sqlite3.Connection,
        old_records: List[Dict[str, Any]],
        child_assays: List[Dict[str, Any]],
        child_links: List[Dict[str, Any]],
        child_batches: List[Dict[str, Any]],
    ) -> List[str]:
        from .services.cloud_db import row_mapper, write_hooks

        sample_targets: Dict[str, str] = {}
        for rec in old_records:
            target = row_mapper._classify_record_target(rec)
            if target is not None:
                sample_targets[str(rec.get("id") or "")] = target

        touched: List[str] = []
        for assay in child_assays:
            touched.extend(
                write_hooks.record_assay_delete_in_tx(
                    conn,
                    str(assay.get("id") or ""),
                    external_row_key=assay.get("external_row_key"),
                    has_od_curve=bool(str(assay.get("od_curve_json") or "").strip()),
                )
            )
        for link in child_links:
            sid = str(link.get("sample_id") or "")
            target = sample_targets.get(sid)
            if target:
                touched.extend(
                    write_hooks.record_analysis_link_delete_in_tx(
                        conn,
                        target,
                        sid,
                        str(link.get("module") or ""),
                        str(link.get("task_id") or ""),
                    )
                )
        for batch in child_batches:
            sid = str(batch.get("sample_id") or "")
            target = sample_targets.get(sid)
            if target:
                touched.extend(
                    write_hooks.record_sample_batch_delete_in_tx(
                        conn, target, str(batch.get("id") or "")
                    )
                )
        return touched

    @staticmethod
    def _resolve_sample_target(cursor: sqlite3.Cursor, sample_id: str) -> Optional[str]:
        if not sample_id:
            return None
        cursor.execute(
            "SELECT id, sample_code, code_category, sample_type FROM records WHERE id = ?",
            (sample_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        from .services.cloud_db import row_mapper

        return row_mapper._classify_record_target(dict(row))

    def _cascade_delete_sample_children(self, cursor: sqlite3.Cursor, record_ids: List[str]) -> None:
        """同步清理与样本记录关联的子表数据，防止孤儿记录。"""
        if not record_ids:
            return
        pair_params = [(rid, rid) for rid in record_ids]
        single_params = [(rid,) for rid in record_ids]
        cursor.executemany(
            "DELETE FROM phage_host_assays WHERE phage_sample_id = ? OR host_strain_id = ?",
            pair_params,
        )
        cursor.executemany(
            "DELETE FROM sample_analysis_links WHERE sample_id = ?",
            single_params,
        )
        cursor.executemany(
            "DELETE FROM sample_batches WHERE sample_id = ?",
            single_params,
        )
        from .services.biobank.schema import cascade_delete_biobank_attachments
        cascade_delete_biobank_attachments(cursor, record_ids)

    def delete_freezer(self, freezer_id: str) -> bool:
        """删除冰箱及其关联记录和子表数据。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM records WHERE freezer_id = ?", (freezer_id,))
            old_records = [dict(row) for row in cursor.fetchall()]
            record_ids = [str(row["id"]) for row in old_records]
            child_assays, child_links, child_batches = self._fetch_cascade_children(cursor, record_ids)
            self._cascade_delete_sample_children(cursor, record_ids)
            cursor.execute("DELETE FROM records WHERE freezer_id = ?", (freezer_id,))
            cursor.execute("DELETE FROM freezers WHERE id = ?", (freezer_id,))

            from .services.cloud_db import write_hooks

            targets = write_hooks.record_freezer_delete_in_tx(
                conn, freezer_id, old_record_rows=old_records
            )
            targets.extend(
                self._emit_cascade_children_tombstones(
                    conn, old_records, child_assays, child_links, child_batches
                )
            )
            conn.commit()
            write_hooks.emit_after_commit(targets)
            return True
        except Exception as e:
            self.logger.error(f"Error deleting freezer: {e}")
            return False

    def save_record(self, record_data):
        """保存或更新样本记录"""
        return self.save_records_batch([record_data])

    def save_records_batch(self, records_list):
        """批量保存样本记录 (单一事务提高性能)"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            now = datetime.now().isoformat()

            # 使用与 save_record 相同的字段映射逻辑，兼容 camelCase 与 snake_case
            fields_mapping = [
                ("id", "id"),
                ("name", "name"),
                ("accession", "accession"),
                ("species", "species"),
                ("strain", "strain"),
                ("sample_type", "sampleType"),
                ("sequence_type", "sequenceType"),
                ("source", "source"),
                ("host", "host"),
                ("collection_date", "collectionDate"),
                ("freezer_id", "freezerId"),
                ("shelf_id", "shelfId"),
                ("cabinet_id", "cabinetId"),
                ("drawer_id", "drawerId"),
                ("box_id", "boxId"),
                ("position", "position"),
                ("sample_code", "sampleCode"),
                ("code_source", "codeSource"),
                ("code_category", "codeCategory"),
                ("code_genus", "codeGenus"),
                ("code_species", "codeSpecies"),
                ("code_passage", "codePassage"),
                ("code_serial", "codeSerial"),
                ("sequence", "sequence"),
                ("country", "country"),
            ]
            col_names = [m[0] for m in fields_mapping] + ["metadata", "added_at"]
            cols_str = ", ".join(col_names)
            placeholders = ", ".join(["?"] * len(col_names))

            record_ids: List[str] = []
            for record_data in records_list:
                rid = str(_pick(record_data, "id", default="") or "").strip()
                if rid:
                    record_ids.append(rid)

            old_rows_by_id, _ = self._fetch_records_by_ids(cursor, record_ids)

            data_to_insert = []
            for record_data in records_list:
                rid = str(_pick(record_data, "id", default="") or "").strip()
                raw_meta = record_data.get("metadata", {})
                if isinstance(raw_meta, str):
                    try:
                        parsed_new = json.loads(raw_meta) if raw_meta.strip() else {}
                        meta_dict = parsed_new if isinstance(parsed_new, dict) else {}
                    except json.JSONDecodeError:
                        meta_dict = {}
                elif isinstance(raw_meta, dict):
                    meta_dict = dict(raw_meta)
                else:
                    meta_dict = {}

                # 保留既有记录的远端同步溯源与基线快照，避免常规台账表单编辑将其冲掉
                old_row = old_rows_by_id.get(rid) if rid else None
                if old_row and old_row.get("metadata"):
                    try:
                        old_meta = (
                            json.loads(old_row["metadata"])
                            if isinstance(old_row["metadata"], str)
                            else dict(old_row["metadata"])
                        )
                    except (json.JSONDecodeError, TypeError):
                        old_meta = {}
                    old_rs = old_meta.get("remoteSync") if isinstance(old_meta, dict) else None
                    if isinstance(old_rs, dict):
                        new_rs = meta_dict.get("remoteSync")
                        if not isinstance(new_rs, dict):
                            meta_dict["remoteSync"] = dict(old_rs)
                        elif "baselineFields" not in new_rs and isinstance(old_rs.get("baselineFields"), dict):
                            merged_rs = dict(new_rs)
                            merged_rs["baselineFields"] = dict(old_rs["baselineFields"])
                            meta_dict["remoteSync"] = merged_rs

                metadata = json.dumps(meta_dict, ensure_ascii=False)
                values = [_pick(record_data, m[1], m[0]) for m in fields_mapping]
                values.append(metadata)
                values.append(_pick(record_data, "addedAt", "added_at", default=now))
                data_to_insert.append(tuple(values))

            cursor.executemany(
                f"""
                INSERT OR REPLACE INTO records ({cols_str})
                VALUES ({placeholders})
                """,
                data_to_insert,
            )

            _, new_rows = self._fetch_records_by_ids(cursor, record_ids)
            from .services.cloud_db import write_hooks

            targets = write_hooks.record_samples_upsert_in_tx(
                conn, old_rows_by_id=old_rows_by_id, new_rows=new_rows
            )
            conn.commit()
            write_hooks.emit_after_commit(targets)
            return True
        except Exception as e:
            self.logger.error(f"Error saving batch records: {e}")
            self._close_connection()  # 异常时关闭连接
            return False

    def delete_record(self, record_id):
        """删除单个样本记录"""
        return self.delete_records_batch([record_id])

    def delete_records_batch(self, record_ids: List[str]) -> bool:
        """批量删除样本记录并级联清理子表。"""
        if not record_ids:
            return True
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            _, old_records = self._fetch_records_by_ids(cursor, record_ids)
            child_assays, child_links, child_batches = self._fetch_cascade_children(cursor, record_ids)
            # 规避 SQLite 默认变量绑定数量上限限制
            self._cascade_delete_sample_children(cursor, record_ids)
            data_to_delete = [(rid,) for rid in record_ids]
            cursor.executemany("DELETE FROM records WHERE id = ?", data_to_delete)

            from .services.cloud_db import write_hooks

            targets = write_hooks.record_samples_delete_in_tx(conn, old_records)
            targets.extend(
                self._emit_cascade_children_tombstones(
                    conn, old_records, child_assays, child_links, child_batches
                )
            )
            conn.commit()
            write_hooks.emit_after_commit(targets)
            return True
        except Exception as e:
            self.logger.error(f"Error deleting batch records: {e}")
            self._close_connection()
            return False

    def save_sys_config(self, key, value_data):
        """保存系统全局配置项"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            now = datetime.now().isoformat()
            cursor.execute('''
                INSERT OR REPLACE INTO sys_config (key, value, updated_at)
                VALUES (?, ?, ?)
            ''', (key, json.dumps(value_data), now))
            conn.commit()
            return True
        except Exception as e:
            self.logger.error(f"Error saving sys config {key}: {e}")
            return False

    def _row_to_record_dict(self, row: sqlite3.Row, *, include_sequence: bool = False) -> Dict[str, Any]:
        record: Dict[str, Any] = {
            "id": row["id"],
            "name": row["name"],
            "accession": row["accession"],
            "species": row["species"],
            "strain": row["strain"],
            "sampleType": row["sample_type"],
            "sequenceType": row["sequence_type"],
            "source": row["source"],
            "host": row["host"],
            "collectionDate": row["collection_date"],
            "freezerId": row["freezer_id"],
            "shelfId": row["shelf_id"],
            "cabinetId": row["cabinet_id"],
            "drawerId": row["drawer_id"],
            "boxId": row["box_id"],
            "position": row["position"],
            "sampleCode": row["sample_code"],
            "codeSource": row["code_source"],
            "codeCategory": row["code_category"],
            "codeGenus": row["code_genus"],
            "codeSpecies": row["code_species"],
            "codePassage": row["code_passage"],
            "codeSerial": row["code_serial"],
            "country": row["country"],
            "metadata": json.loads(row["metadata"] or "{}"),
            "addedAt": row["added_at"],
        }
        if include_sequence:
            record["sequence"] = row["sequence"]
        return record

    def get_record_by_id(self, record_id: str) -> Optional[Dict[str, Any]]:
        """按 ID 查询单条样本完整详情（含 sequence 字段）。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM records WHERE id = ?", (record_id,))
            row = cursor.fetchone()
            if row is None:
                return None
            return self._row_to_record_dict(row, include_sequence=True)
        except Exception as exc:
            self.logger.error("Error getting record by id %s: %s", record_id, exc)
            return None

    def get_record_related_counts(self, record_id: str) -> Dict[str, int]:
        """查询样本在宿主谱、分析联动与批次表中的关联计数。"""
        counts = {"assay_count": 0, "batch_count": 0, "link_count": 0}
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COUNT(*) AS cnt FROM phage_host_assays WHERE phage_sample_id = ? OR host_strain_id = ?",
                (record_id, record_id),
            )
            counts["assay_count"] = int(cursor.fetchone()["cnt"])
            cursor.execute(
                "SELECT COUNT(*) AS cnt FROM sample_batches WHERE sample_id = ?",
                (record_id,),
            )
            counts["batch_count"] = int(cursor.fetchone()["cnt"])
            cursor.execute(
                "SELECT COUNT(*) AS cnt FROM sample_analysis_links WHERE sample_id = ?",
                (record_id,),
            )
            counts["link_count"] = int(cursor.fetchone()["cnt"])
            return counts
        except Exception as exc:
            self.logger.error("Error counting related rows for %s: %s", record_id, exc)
            return counts

    def load_all_data(self) -> Dict[str, Any]:
        """加载所有冰箱和记录数据"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()

            # 加载冰箱
            cursor.execute("SELECT * FROM freezers")
            freezers = []
            for row in cursor.fetchall():
                freezers.append(
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "model": row["model"],
                        "location": row["location"],
                        "shelves": json.loads(row["structure"] or "[]"),
                        "createdAt": row["created_at"],
                        "updatedAt": row["updated_at"],
                    }
                )

            # 加载记录 (核心优化：列表不加载庞大的 sequence 字段，防止内存溢出)
            cursor.execute(
                """
                SELECT id, name, accession, species, strain, sample_type, sequence_type,
                       source, host, collection_date, freezer_id, shelf_id, cabinet_id,
                       drawer_id, box_id, position, sample_code, code_source,
                       code_category, code_genus, code_species, code_passage,
                       code_serial, country, metadata, added_at
                FROM records
                """
            )
            records = [self._row_to_record_dict(row, include_sequence=False) for row in cursor.fetchall()]

            return {'freezers': freezers, 'records': records}
        except Exception as e:
            self.logger.error(f"Error loading data: {e}")
            return {'freezers': [], 'records': []}

    def search_by_species_list(self, species_names: List[str]) -> List[Dict[str, Any]]:
        """根据物种列表筛选记录"""
        if not species_names:
            return []
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            
            records = []
            chunk_size = 900
            for i in range(0, len(species_names), chunk_size):
                chunk = species_names[i:i + chunk_size]
                placeholders = ", ".join(["?"] * len(chunk))
                cursor.execute(f'SELECT * FROM records WHERE species IN ({placeholders})', tuple(chunk))
                
                for row in cursor.fetchall():
                    # 复用转换逻辑 (由于代码块限制，这里简化，实际开发中建议提取私有方法)
                    records.append({
                        'id': row['id'],
                        'name': row['name'],
                        'species': row['species'],
                        'strain': row['strain'],
                        'accession': row['accession']
                    })
            return records
        except Exception as e:
            self.logger.error(f"Search by species list error: {e}")
            return []

    def save_tree_history(self, history_data):
        """保存进化树项目组历史"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            now = datetime.now().isoformat()
            
            for group in history_data:
                gid = group.get('id')
                source = group.get('sourceFile')
                name = group.get('name')
                items = json.dumps(group.get('items', []))
                
                cursor.execute('''
                    INSERT OR REPLACE INTO tree_history (id, source_file, name, items_json, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                ''', (gid, source, name, items, now))
            
            conn.commit()
            return True
        except Exception as e:
            self.logger.error(f"Error saving tree history: {e}")
            return False

    def load_tree_history(self):
        """加载进化树历史，如果数据库为空则尝试从物理归档扫描恢复"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            
            # 1. 先尝试从数据库读取
            cursor.execute('SELECT * FROM tree_history ORDER BY updated_at DESC')
            rows = cursor.fetchall()
            
            # 2. 检查是否已经执行过首次自动重建
            cursor.execute('SELECT value FROM sys_config WHERE key = "tree_history_reconstructed"')
            reconstructed_flag = cursor.fetchone()
            
            if not rows and not reconstructed_flag:
                # 仅在数据库为空且从未执行过重建时，才触发自动扫描
                self.logger.info("First time initialization: RECONSTRUCTION START")
                
                self._reconstruct_from_fs()
                
                # 记录重建已完成
                cursor.execute('INSERT OR REPLACE INTO sys_config (key, value, updated_at) VALUES (?, ?, ?)',
                             ('tree_history_reconstructed', 'true', datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                conn.commit()

                cursor.execute('SELECT * FROM tree_history ORDER BY updated_at DESC')
                rows = cursor.fetchall()
                self.logger.info("First time initialization: RECONSTRUCTION FINISHED")

            # --- 动态路径适配 (Issue: 磁盘迁移后历史记录路径依旧指向 D:\) ---
            from src.workbench.models.tool_config import ToolConfig
            current_root = str(ToolConfig.PROJECT_ROOT).rstrip("\\/")
            
            history = []
            for row in rows:
                items = json.loads(row['items_json'] or '[]')
                
                # 对每一条记录进行路径重定向尝试
                for item in items:
                    fp = item.get('filePath', '')
                    if fp and (":" in fp or fp.startswith("/mnt/")):
                        # 如果路径不在当前根目录下且路径包含 "results"
                        if "results" in fp and not fp.startswith(current_root):
                            rel_part = fp.split("results")[-1].lstrip("\\/")
                            new_fp = str(ToolConfig.PROJECT_ROOT / "results" / rel_part)
                            item['filePath'] = new_fp
                            
                history.append({
                    'id': row['id'],
                    'sourceFile': row['source_file'],
                    'name': row['name'],
                    'items': items
                })
            return history
        except Exception as e:
            self.logger.error(f"Error loading tree history: {e}")
            return []

    @staticmethod
    def _find_first_seq_file(directory: Path, exts: Tuple[str, ...]) -> Optional[Path]:
        for ext in exts:
            f_list = list(directory.glob(ext))
            if f_list:
                return f_list[0]
        return None

    def _generate_fasta_fingerprints(self, fasta: Path, session_name: str) -> Dict[str, str]:
        import hashlib

        id_to_hash: Dict[str, str] = {}
        try:
            self.logger.info(f"Generating fingerprints from: {fasta}")
            content = fasta.read_text(encoding='utf-8', errors='ignore')
            for sec in content.split('>'):
                if not sec.strip():
                    continue
                lines = sec.split('\n')
                seq_id = lines[0].strip().split()[0].replace("'", "").replace('"', '').strip()
                seq_body = "".join(lines[1:]).strip().upper()
                if seq_id and seq_body:
                    id_to_hash[seq_id] = hashlib.md5(seq_body.encode()).hexdigest()
            self.logger.info(f"Generated {len(id_to_hash)} fingerprints for {session_name}")
        except Exception as e:
            self.logger.warning(f"Fingerprint generation failed for {fasta}: {e}")
        return id_to_hash

    def _build_reconstructed_session_item(
        self,
        p_id: str,
        s_dir: Path,
        nwk: Path,
        fasta: Optional[Path],
    ) -> Optional[Dict[str, Any]]:
        import os

        try:
            mtime = s_dir.stat().st_mtime
            algorithm = "Archived Task"
            params_file = s_dir / "analysis_params.json"
            if params_file.exists():
                try:
                    params = json.loads(params_file.read_text(encoding='utf-8'))
                    msa = params.get("msa", "Rapid").upper()
                    engine = params.get("engine", "NJ").upper()
                    model = params.get("model", "JC").upper()
                    algorithm = f"{msa} / {engine} ({model})"
                except Exception as exc:
                    self.logger.debug("读取历史进化树任务参数 metadata.json 失败 (%s): %s", params_file, exc)

            id_to_hash: Dict[str, str] = {}
            manifest_file = s_dir / "sequence_manifest.json"
            if manifest_file.exists():
                try:
                    id_to_hash = json.loads(manifest_file.read_text(encoding='utf-8'))
                except Exception as exc:
                    self.logger.debug("读取历史进化树 manifest.json 失败 (%s): %s", manifest_file, exc)

            if not id_to_hash and fasta and fasta.exists():
                id_to_hash = self._generate_fasta_fingerprints(fasta, s_dir.name)

            return {
                "id": os.urandom(4).hex(),
                "algorithm": algorithm,
                "nwk": nwk.read_text(encoding='utf-8', errors='ignore'),
                "filePath": str(fasta) if fasta else "",
                "archiveFile": f"{p_id}/{s_dir.name}/{fasta.name}" if fasta else "",
                "idToHash": id_to_hash if id_to_hash else None,
                "time": int(mtime * 1000),
            }
        except Exception as exc:
            self.logger.warning("解析菌株历史任务条目跳过异常记录: %s", exc)
            return None

    def _persist_reconstructed_history(self, history_map: Dict[str, List[Dict[str, Any]]]) -> None:
        import re

        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            for p_id, items in history_map.items():
                if not items:
                    continue
                items.sort(key=lambda x: x['time'], reverse=True)
                logical_id = re.sub(r'^Tree_\d+_\d+_', '', p_id)
                display_name = logical_id.replace(".fasta", "").replace(".seq", "")
                base_source = items[0].get("archiveFile", "")
                cursor.execute(
                    '''
                    INSERT OR REPLACE INTO tree_history (id, source_file, name, items_json, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ''',
                    (
                        p_id,
                        base_source,
                        display_name,
                        json.dumps(items),
                        datetime.fromtimestamp(items[0]['time'] / 1000).strftime('%Y-%m-%d %H:%M:%S'),
                    ),
                )
            conn.commit()
        except Exception as e:
            self.logger.error(f"Failed to save reconstructed history: {e}")

    def _reconstruct_from_fs(self):
        """内部方法：从文件系统物理扫描并填充索引数据库"""
        results_dir = self.db_path.parent.parent / "results" / "tree_results"
        if not results_dir.exists():
            return

        history_map: Dict[str, List[Dict[str, Any]]] = {}
        for p_dir in results_dir.iterdir():
            if not p_dir.is_dir():
                continue
            p_id = p_dir.name
            history_map.setdefault(p_id, [])
            parent_fasta = self._find_first_seq_file(p_dir, ("*.fasta", "*.fa", "*.seq", "*.fna"))

            for s_dir in p_dir.iterdir():
                if not s_dir.is_dir():
                    continue
                nwk = next(s_dir.glob("*.nwk"), None)
                if not nwk:
                    continue
                fasta = self._find_first_seq_file(s_dir, ("*.fasta", "*.fa", "*.seq", "*.fna", "*.txt")) or parent_fasta
                item_data = self._build_reconstructed_session_item(p_id, s_dir, nwk, fasta)
                if item_data is not None:
                    history_map[p_id].append(item_data)

        if history_map:
            self._persist_reconstructed_history(history_map)

    def delete_tree_history_group(self, group_id):
        """删除进化树项目组"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute('DELETE FROM tree_history WHERE id = ?', (group_id,))
            conn.commit()
            return True
        except Exception as e:
            self.logger.error(f"Error deleting tree history: {e}")
            return False

    # ─── 宿主谱测定 (phage_host_assays) ─────────────────────────

    @staticmethod
    def _row_to_host_assay(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "phage_sample_id": row["phage_sample_id"],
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
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_host_assays(
        self,
        phage_sample_id: Optional[str] = None,
        host_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """查询宿主谱测定列表，支持按噬菌体样本 ID 与宿主名称过滤。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            clauses: List[str] = []
            params: List[Any] = []
            if phage_sample_id:
                clauses.append("phage_sample_id = ?")
                params.append(phage_sample_id)
            if host_name:
                clauses.append("host_name = ?")
                params.append(host_name)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            cursor.execute(
                f"SELECT * FROM phage_host_assays {where_sql} ORDER BY updated_at DESC, created_at DESC",
                tuple(params),
            )
            return [self._row_to_host_assay(row) for row in cursor.fetchall()]
        except Exception as exc:
            self.logger.error("Error listing host assays: %s", exc)
            return []

    def upsert_host_assay(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """新增或更新宿主谱测定记录，兼容 snake_case 与 camelCase 输入。"""
        phage_sample_id = str(_pick(data, "phage_sample_id", "phageSampleId", default="") or "").strip()
        host_name = str(_pick(data, "host_name", "hostName", default="") or "").strip()
        if not phage_sample_id or not host_name:
            self.logger.warning("upsert_host_assay 缺少必填字段 phage_sample_id 或 host_name")
            return None

        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            now = datetime.now().isoformat()
            assay_id = str(_pick(data, "id", default="") or "").strip() or f"assay_{uuid.uuid4().hex[:12]}"

            cursor.execute("SELECT created_at FROM phage_host_assays WHERE id = ?", (assay_id,))
            existing = cursor.fetchone()
            created_at = existing["created_at"] if existing else _pick(data, "created_at", "createdAt", default=now)
            updated_at = now

            params = (
                assay_id,
                phage_sample_id,
                _pick(data, "host_strain_id", "hostStrainId"),
                host_name,
                _pick(data, "host_species", "hostSpecies"),
                str(_pick(data, "assay_type", "assayType", default="spot") or "spot"),
                _to_int_or_default(_pick(data, "lysis_score", "lysisScore"), 0),
                _to_float_or_none(_pick(data, "eop")),
                _pick(data, "spot_grade", "spotGrade"),
                _to_float_or_none(_pick(data, "plaque_diameter_mm", "plaqueDiameterMm")),
                _to_float_or_none(_pick(data, "halo_diameter_mm", "haloDiameterMm")),
                _to_float_or_none(_pick(data, "moi")),
                _pick(data, "assay_date", "assayDate"),
                _pick(data, "operator"),
                _pick(data, "notes"),
                created_at,
                updated_at,
            )
            cursor.execute(
                """
                INSERT OR REPLACE INTO phage_host_assays (
                    id, phage_sample_id, host_strain_id, host_name, host_species,
                    assay_type, lysis_score, eop, spot_grade, plaque_diameter_mm,
                    halo_diameter_mm, moi, assay_date, operator, notes,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                params,
            )
            cursor.execute("SELECT * FROM phage_host_assays WHERE id = ?", (assay_id,))
            saved = cursor.fetchone()
            targets: List[str] = []
            if saved is not None:
                from .services.cloud_db import write_hooks

                targets = write_hooks.record_assay_upsert_in_tx(conn, dict(saved))
            conn.commit()
            if targets:
                from .services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            return self._row_to_host_assay(saved) if saved else None
        except Exception as exc:
            self.logger.error("Error upserting host assay: %s", exc)
            return None

    def delete_host_assay(self, assay_id: str) -> bool:
        """删除宿主谱测定记录。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, external_row_key, od_curve_json FROM phage_host_assays WHERE id = ?",
                (assay_id,),
            )
            old_assay = cursor.fetchone()
            cursor.execute("DELETE FROM phage_host_assays WHERE id = ?", (assay_id,))
            deleted = cursor.rowcount > 0
            targets: List[str] = []
            if deleted and old_assay is not None:
                from .services.cloud_db import write_hooks

                targets = write_hooks.record_assay_delete_in_tx(
                    conn,
                    str(old_assay["id"]),
                    external_row_key=old_assay["external_row_key"],
                    has_od_curve=bool(str(old_assay["od_curve_json"] or "").strip()),
                )
            conn.commit()
            if targets:
                from .services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            return deleted
        except Exception as exc:
            self.logger.error("Error deleting host assay %s: %s", assay_id, exc)
            return False

    def build_host_matrix(
        self,
        phage_ids: Optional[List[str]] = None,
        metric: str = "lysis_score",
    ) -> Dict[str, Any]:
        """按噬菌体(行) x 宿主(列)聚合宿主谱矩阵及 HostMatrixTool 兼容 CSV。"""
        if metric not in {"lysis_score", "eop"}:
            raise ValueError(f"Unsupported metric: {metric}")

        conn = self._get_connection()
        cursor = conn.cursor()

        rows: List[sqlite3.Row] = []
        cleaned_ids = [pid.strip() for pid in (phage_ids or []) if pid and pid.strip()]
        if cleaned_ids:
            chunk_size = 500
            for idx in range(0, len(cleaned_ids), chunk_size):
                chunk = cleaned_ids[idx : idx + chunk_size]
                placeholders = ", ".join(["?"] * len(chunk))
                cursor.execute(
                    f"""
                    SELECT * FROM phage_host_assays
                    WHERE phage_sample_id IN ({placeholders})
                    ORDER BY updated_at ASC, created_at ASC, id ASC
                    """,
                    tuple(chunk),
                )
                rows.extend(cursor.fetchall())
        else:
            cursor.execute(
                "SELECT * FROM phage_host_assays ORDER BY updated_at ASC, created_at ASC, id ASC"
            )
            rows = cursor.fetchall()

        if not rows:
            return {
                "row_labels": [],
                "col_labels": [],
                "values": [],
                "col_groups": [],
                "matrix_csv": "",
                "assay_count": 0,
            }

        # 解析噬菌体展示名
        unique_pids: List[str] = sorted(
            {str(row["phage_sample_id"]) for row in rows if row["phage_sample_id"] is not None}
        )
        pid_to_raw_name: Dict[str, str] = {}
        chunk_size = 500
        for idx in range(0, len(unique_pids), chunk_size):
            chunk = unique_pids[idx : idx + chunk_size]
            placeholders = ", ".join(["?"] * len(chunk))
            cursor.execute(
                f"SELECT id, name, sample_code FROM records WHERE id IN ({placeholders})",
                tuple(chunk),
            )
            for rec in cursor.fetchall():
                pid_to_raw_name[str(rec["id"])] = str(
                    rec["name"] or rec["sample_code"] or rec["id"]
                )

        name_counts: Dict[str, int] = {}
        for pid in unique_pids:
            base: str = pid_to_raw_name.get(pid) or pid
            name_counts[base] = name_counts.get(base, 0) + 1

        pid_to_label: Dict[str, str] = {}
        for pid in unique_pids:
            base = pid_to_raw_name.get(pid) or pid
            pid_to_label[pid] = f"{base} ({pid[:6]})" if name_counts[base] > 1 else base

        # 收集并排序列（按物种分组、宿主名称）
        host_species_map: Dict[str, str] = {}
        for row in rows:
            h_name = str(row["host_name"])
            h_sp = str(row["host_species"] or "").strip()
            if h_name not in host_species_map or (h_sp and not host_species_map[h_name]):
                host_species_map[h_name] = h_sp

        sorted_hosts = sorted(host_species_map.keys(), key=lambda h: (host_species_map[h], h))
        col_groups = [host_species_map[h] for h in sorted_hosts]
        row_labels = sorted({pid_to_label[pid] for pid in unique_pids})

        row_index = {lbl: i for i, lbl in enumerate(row_labels)}
        col_index = {lbl: j for j, lbl in enumerate(sorted_hosts)}
        default_val: float | int = 0 if metric == "lysis_score" else 0.0
        values: List[List[Any]] = [[default_val for _ in sorted_hosts] for _ in row_labels]

        for row in rows:
            r_idx = row_index[pid_to_label[row["phage_sample_id"]]]
            c_idx = col_index[str(row["host_name"])]
            raw_val = row[metric]
            if raw_val is not None:
                values[r_idx][c_idx] = int(raw_val) if metric == "lysis_score" else float(raw_val)

        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf, lineterminator="\n")
        writer.writerow(["Phage", *sorted_hosts])
        for r_lbl, r_vals in zip(row_labels, values):
            writer.writerow([r_lbl, *r_vals])

        return {
            "row_labels": row_labels,
            "col_labels": sorted_hosts,
            "values": values,
            "col_groups": col_groups,
            "matrix_csv": csv_buf.getvalue().strip(),
            "assay_count": len(rows),
        }

    # ─── 样本与分析任务联动 (sample_analysis_links) ─────────────

    def _row_to_analysis_link(self, row: sqlite3.Row) -> Dict[str, Any]:
        raw_summary = row["summary_json"]
        parsed_summary: Any = None
        if raw_summary:
            try:
                parsed_summary = json.loads(raw_summary)
            except Exception as exc:
                self.logger.debug("解析 analysis link summary_json 失败 (id=%s): %s", row["id"], exc)
                parsed_summary = raw_summary

        keys = set(row.keys())
        item: Dict[str, Any] = {
            "id": row["id"],
            "sample_id": row["sample_id"],
            "module": row["module"],
            "task_id": row["task_id"],
            "task_name": row["task_name"],
            "status": row["status"],
            "summary_json": raw_summary,
            "summary": parsed_summary,
            "result_path": row["result_path"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if "rec_sample_code" in keys:
            rec_meta_raw = row["rec_metadata"] if "rec_metadata" in keys else None
            orig_code = str(row["rec_strain"] or "").strip() if "rec_strain" in keys else ""
            if not orig_code and rec_meta_raw:
                try:
                    parsed_meta = json.loads(rec_meta_raw) if isinstance(rec_meta_raw, str) else rec_meta_raw
                    if isinstance(parsed_meta, dict):
                        orig_code = str(
                            parsed_meta.get("originalCode") or parsed_meta.get("phageOriginalCode") or ""
                        ).strip()
                except Exception as exc:
                    self.logger.debug("解析样本 metadata 失败: %s", exc)
            item["sample_code"] = str(row["rec_sample_code"] or row["rec_name"] or "").strip()
            item["sample_name"] = str(row["rec_name"] or "").strip()
            item["sample_type"] = str(row["rec_sample_type"] or "").strip()
            item["species"] = str(row["rec_species"] or "").strip()
            item["original_code"] = orig_code
        return item

    def list_analysis_links(
        self,
        sample_id: Optional[str] = None,
        module: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """查询样本关联的分析任务记录，附带样本标准编号与物种摘要。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            clauses: List[str] = []
            params: List[Any] = []
            if sample_id:
                clauses.append("l.sample_id = ?")
                params.append(sample_id)
            if module:
                clauses.append("l.module = ?")
                params.append(module)
            if task_id:
                clauses.append("l.task_id = ?")
                params.append(task_id)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            cursor.execute(
                f"""
                SELECT
                    l.*,
                    r.sample_code AS rec_sample_code,
                    r.name AS rec_name,
                    r.sample_type AS rec_sample_type,
                    r.species AS rec_species,
                    r.strain AS rec_strain,
                    r.metadata AS rec_metadata
                FROM sample_analysis_links l
                LEFT JOIN records r ON r.id = l.sample_id
                {where_sql}
                ORDER BY l.updated_at DESC, l.created_at DESC
                """,
                tuple(params),
            )
            return [self._row_to_analysis_link(row) for row in cursor.fetchall()]
        except Exception as exc:
            self.logger.error("Error listing analysis links: %s", exc)
            return []

    def upsert_analysis_link(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """按 (sample_id, module, task_id) 幂等新增或更新分析联动记录。"""
        sample_id = str(_pick(data, "sample_id", "sampleId", default="") or "").strip()
        module = str(_pick(data, "module", default="") or "").strip()
        task_id = str(_pick(data, "task_id", "taskId", default="") or "").strip()
        if not sample_id or not module or not task_id:
            self.logger.warning("upsert_analysis_link 缺少 sample_id/module/task_id")
            return None

        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            now = datetime.now().isoformat()

            cursor.execute(
                "SELECT id, created_at FROM sample_analysis_links WHERE sample_id = ? AND module = ? AND task_id = ?",
                (sample_id, module, task_id),
            )
            existing = cursor.fetchone()
            if existing:
                link_id = str(existing["id"])
                created_at = existing["created_at"]
            else:
                link_id = str(_pick(data, "id", default="") or "").strip() or f"link_{uuid.uuid4().hex[:12]}"
                created_at = _pick(data, "created_at", "createdAt", default=now)

            raw_summary = _pick(data, "summary_json", "summaryJson", "summary")
            if raw_summary is None:
                summary_str = None
            elif isinstance(raw_summary, str):
                summary_str = raw_summary
            else:
                summary_str = json.dumps(raw_summary, ensure_ascii=False)

            cursor.execute(
                """
                INSERT OR REPLACE INTO sample_analysis_links (
                    id, sample_id, module, task_id, task_name, status,
                    summary_json, result_path, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    link_id,
                    sample_id,
                    module,
                    task_id,
                    _pick(data, "task_name", "taskName"),
                    str(_pick(data, "status", default="completed") or "completed"),
                    summary_str,
                    _pick(data, "result_path", "resultPath"),
                    created_at,
                    now,
                ),
            )
            cursor.execute("SELECT * FROM sample_analysis_links WHERE id = ?", (link_id,))
            saved = cursor.fetchone()
            targets: List[str] = []
            if saved is not None:
                target = self._resolve_sample_target(cursor, sample_id)
                if target:
                    from .services.cloud_db import write_hooks

                    targets = write_hooks.record_analysis_link_upsert_in_tx(
                        conn, target, dict(saved)
                    )
            conn.commit()
            if targets:
                from .services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            return self._row_to_analysis_link(saved) if saved else None
        except Exception as exc:
            self.logger.error("Error upserting analysis link: %s", exc)
            return None

    def delete_analysis_link(self, link_id: str) -> bool:
        """删除样本分析联动记录。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT sample_id, module, task_id FROM sample_analysis_links WHERE id = ?",
                (link_id,),
            )
            old_link = cursor.fetchone()
            cursor.execute("DELETE FROM sample_analysis_links WHERE id = ?", (link_id,))
            deleted = cursor.rowcount > 0
            targets: List[str] = []
            if deleted and old_link is not None:
                sid = str(old_link["sample_id"] or "")
                target = self._resolve_sample_target(cursor, sid)
                if target:
                    from .services.cloud_db import write_hooks

                    targets = write_hooks.record_analysis_link_delete_in_tx(
                        conn,
                        target,
                        sid,
                        str(old_link["module"] or ""),
                        str(old_link["task_id"] or ""),
                    )
            conn.commit()
            if targets:
                from .services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            return deleted
        except Exception as exc:
            self.logger.error("Error deleting analysis link %s: %s", link_id, exc)
            return False

    # ─── 样本传代与效价批次 (sample_batches) ────────────────────

    @staticmethod
    def _row_to_sample_batch(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "sample_id": row["sample_id"],
            "batch_code": row["batch_code"],
            "passage_number": row["passage_number"],
            "initial_titer": row["initial_titer"],
            "current_titer": row["current_titer"],
            "titer_unit": row["titer_unit"],
            "volume_ul": row["volume_ul"],
            "storage_temp": row["storage_temp"],
            "measured_at": row["measured_at"],
            "expires_at": row["expires_at"],
            "notes": row["notes"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_sample_batches(self, sample_id: str) -> List[Dict[str, Any]]:
        """按样本 ID 查询所有传代与效价批次。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM sample_batches WHERE sample_id = ? ORDER BY passage_number ASC, created_at DESC",
                (sample_id,),
            )
            return [self._row_to_sample_batch(row) for row in cursor.fetchall()]
        except Exception as exc:
            self.logger.error("Error listing sample batches for %s: %s", sample_id, exc)
            return []

    def upsert_sample_batch(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """新增或更新样本传代效价批次记录。"""
        sample_id = str(_pick(data, "sample_id", "sampleId", default="") or "").strip()
        batch_code = str(_pick(data, "batch_code", "batchCode", default="") or "").strip()
        if not sample_id or not batch_code:
            self.logger.warning("upsert_sample_batch 缺少 sample_id 或 batch_code")
            return None

        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            now = datetime.now().isoformat()
            batch_id = str(_pick(data, "id", default="") or "").strip() or f"batch_{uuid.uuid4().hex[:12]}"

            cursor.execute("SELECT created_at FROM sample_batches WHERE id = ?", (batch_id,))
            existing = cursor.fetchone()
            created_at = existing["created_at"] if existing else _pick(data, "created_at", "createdAt", default=now)

            cursor.execute(
                """
                INSERT OR REPLACE INTO sample_batches (
                    id, sample_id, batch_code, passage_number, initial_titer,
                    current_titer, titer_unit, volume_ul, storage_temp,
                    measured_at, expires_at, notes, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    sample_id,
                    batch_code,
                    _to_int_or_default(_pick(data, "passage_number", "passageNumber"), 0),
                    _to_float_or_none(_pick(data, "initial_titer", "initialTiter")),
                    _to_float_or_none(_pick(data, "current_titer", "currentTiter")),
                    str(_pick(data, "titer_unit", "titerUnit", default="PFU/mL") or "PFU/mL"),
                    _to_float_or_none(_pick(data, "volume_ul", "volumeUl")),
                    _pick(data, "storage_temp", "storageTemp"),
                    _pick(data, "measured_at", "measuredAt"),
                    _pick(data, "expires_at", "expiresAt"),
                    _pick(data, "notes"),
                    created_at,
                    now,
                ),
            )
            cursor.execute("SELECT * FROM sample_batches WHERE id = ?", (batch_id,))
            saved = cursor.fetchone()
            targets: List[str] = []
            if saved is not None:
                target = self._resolve_sample_target(cursor, sample_id)
                if target:
                    from .services.cloud_db import write_hooks

                    targets = write_hooks.record_sample_batch_upsert_in_tx(
                        conn, target, dict(saved)
                    )
            conn.commit()
            if targets:
                from .services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            return self._row_to_sample_batch(saved) if saved else None
        except Exception as exc:
            self.logger.error("Error upserting sample batch: %s", exc)
            return None

    def delete_sample_batch(self, batch_id: str) -> bool:
        """删除样本传代效价批次记录。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT sample_id FROM sample_batches WHERE id = ?", (batch_id,))
            old_batch = cursor.fetchone()
            cursor.execute("DELETE FROM sample_batches WHERE id = ?", (batch_id,))
            deleted = cursor.rowcount > 0
            targets: List[str] = []
            if deleted and old_batch is not None:
                target = self._resolve_sample_target(cursor, str(old_batch["sample_id"] or ""))
                if target:
                    from .services.cloud_db import write_hooks

                    targets = write_hooks.record_sample_batch_delete_in_tx(
                        conn, target, batch_id
                    )
            conn.commit()
            if targets:
                from .services.cloud_db import write_hooks

                write_hooks.emit_after_commit(targets)
            return deleted
        except Exception as exc:
            self.logger.error("Error deleting sample batch %s: %s", batch_id, exc)
            return False

    def clear_all(self):
        """清除所有数据（含子表级联清理）。"""
        try:
            conn = self._get_connection()
            cursor = conn.cursor()
            from .services.cloud_db import row_mapper, write_hooks

            touched_targets: set[str] = set()
            old_records = [
                dict(row)
                for row in conn.execute("SELECT * FROM records").fetchall()
            ]
            old_freezers = [
                dict(row)
                for row in conn.execute("SELECT * FROM freezers").fetchall()
            ]
            old_assays = [
                dict(row)
                for row in conn.execute("SELECT * FROM phage_host_assays").fetchall()
            ]
            old_links = [
                dict(row)
                for row in conn.execute("SELECT * FROM sample_analysis_links").fetchall()
            ]
            old_batches = [
                dict(row)
                for row in conn.execute("SELECT * FROM sample_batches").fetchall()
            ]
            target_by_sample = {
                str(rec.get("id") or ""): row_mapper._classify_record_target(rec)
                for rec in old_records
            }
            for rec in old_records:
                for target in write_hooks.record_samples_delete_in_tx(conn, [rec]):
                    touched_targets.add(target)
            for freezer in old_freezers:
                for target in write_hooks.record_freezer_delete_in_tx(
                    conn, str(freezer.get("id") or "")
                ):
                    touched_targets.add(target)
            for assay in old_assays:
                for target in write_hooks.record_assay_delete_in_tx(
                    conn,
                    str(assay.get("id") or ""),
                    assay.get("external_row_key"),
                    has_od_curve=False,
                ):
                    touched_targets.add(target)
            for link in old_links:
                sample_id = str(link.get("sample_id") or "")
                target = target_by_sample.get(sample_id)
                if target is None:
                    continue
                for touched in write_hooks.record_analysis_link_delete_in_tx(
                    conn,
                    target,
                    sample_id,
                    str(link.get("module") or ""),
                    str(link.get("task_id") or ""),
                ):
                    touched_targets.add(touched)
            for batch in old_batches:
                sample_id = str(batch.get("sample_id") or "")
                target = target_by_sample.get(sample_id)
                if target is None:
                    continue
                for touched in write_hooks.record_sample_batch_delete_in_tx(
                    conn, target, str(batch.get("id") or "")
                ):
                    touched_targets.add(touched)
            cursor.execute("DELETE FROM phage_host_assays")
            cursor.execute("DELETE FROM sample_analysis_links")
            cursor.execute("DELETE FROM sample_batches")
            from .services.biobank.schema import clear_biobank_tables
            clear_biobank_tables(cursor)
            cursor.execute("DELETE FROM records")
            cursor.execute("DELETE FROM freezers")
            conn.commit()
            if touched_targets:
                write_hooks.emit_after_commit(touched_targets)
            return True
        except Exception as e:
            self.logger.error(f"Error clearing data: {e}")
            self._close_connection()
            return False

    def cleanup(self):
        """清理数据库连接(在应用关闭时调用)"""
        self._close_connection()
        self.logger.info("StrainDB connection pool cleaned up")


_strain_db_manager = None


def get_strain_db_manager():
    global _strain_db_manager
    if _strain_db_manager is None:
        _strain_db_manager = StrainDBManager()
    return _strain_db_manager
