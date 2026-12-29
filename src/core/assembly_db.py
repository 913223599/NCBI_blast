# -*- coding: utf-8 -*-
"""
AssemblyDB - 基因组拼接任务 SQLite 持久化层（继承 src.core.task_db.BaseTaskDB）
"""
from __future__ import annotations

from contextlib import closing
import json
import logging
import math
from pathlib import Path
import sqlite3
import time
from typing import Any, Dict, List, Optional

from .json_encoder import BioJsonEncoder
from .task_db import BaseTaskDB

logger = logging.getLogger("Assembly.DB")


class AssemblyDB(BaseTaskDB):
    """
    AssemblyDB - 负责任务元数据的持久化存储与历史追溯
    单一职责：管理任务在 SQLite 中的状态记录
    """

    # 使用 __file__ 计算绝对路径，避免依赖运行时 CWD；保留类属性以支持测试 monkeypatch
    DB_PATH: Path = Path(__file__).resolve().parents[2] / "database" / "assembly.db"

    table_name = "assembly_tasks"
    id_column = "id"
    json_columns = ("config", "results")
    pop_json_columns = False
    step_column = "last_step"
    cancelled_status = "aborted"

    def _now_value(self) -> float:
        return time.time()

    @property
    def db_path(self) -> Path:
        return Path(self.DB_PATH)

    @db_path.setter
    def db_path(self, value: Path | str) -> None:
        resolved = Path(value)
        if resolved != Path(type(self).DB_PATH):
            self.DB_PATH = resolved
        elif "DB_PATH" in self.__dict__:
            del self.__dict__["DB_PATH"]

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        target = Path(db_path) if db_path is not None else Path(self.DB_PATH)
        super().__init__(target)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        return super()._connect()

    def _init_db(self) -> None:
        """初始化数据库表结构"""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS assembly_tasks (
                    id TEXT PRIMARY KEY,
                    name TEXT,
                    sample_id TEXT,
                    sample_type TEXT,
                    tech TEXT,
                    status TEXT,
                    last_step TEXT,
                    progress REAL DEFAULT 0.0,
                    config TEXT,
                    results TEXT,
                    created_at REAL,
                    updated_at REAL
                )
                """
            )

            # 动态迁移：检查是否存在新列（兼容旧库）
            cursor = conn.execute("PRAGMA table_info(assembly_tasks)")
            columns = [col[1] for col in cursor.fetchall()]
            if "sample_type" not in columns:
                logger.info("[DB] 正在迁移数据库: 添加 sample_type 列...")
                conn.execute("ALTER TABLE assembly_tasks ADD COLUMN sample_type TEXT")
            if "duration_seconds" not in columns:
                logger.info("[DB] 正在迁移数据库: 添加 duration_seconds 列...")
                conn.execute("ALTER TABLE assembly_tasks ADD COLUMN duration_seconds REAL")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_assembly_status ON assembly_tasks(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_assembly_created ON assembly_tasks(created_at)")
            conn.commit()

    def _deserialize_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        for col in self.json_columns:
            raw = data.get(col)
            if raw is None or raw == "":
                data[col] = None
            elif isinstance(raw, str):
                try:
                    data[col] = json.loads(raw)
                except Exception as exc:
                    logger.warning("反序列化组装历史记录 %s JSON 失败: %s", col, exc)
                    data[col] = raw
        return data

    def create_task(
        self,
        task_id: str,
        name: str,
        sample_id: str,
        sample_type: str,
        tech: str,
        config: Dict[str, Any],
    ) -> None:
        """新建任务记录"""
        now = float(self._now_value())
        if isinstance(config, dict):
            config["sample_type"] = sample_type

        with closing(self._connect()) as conn:
            conn.execute(
                (
                    "INSERT OR REPLACE INTO assembly_tasks "
                    "(id, name, sample_id, sample_type, tech, status, last_step, config, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    task_id,
                    name,
                    sample_id,
                    sample_type,
                    tech,
                    "pending",
                    "INITIALIZING",
                    json.dumps(config, cls=BioJsonEncoder),
                    now,
                    now,
                ),
            )
            conn.commit()

    def update_task_progress(
        self,
        task_id: str,
        step: str,
        progress: float,
        status: str = "running",
        error: Optional[str] = None,
    ) -> None:
        """更新任务实时进度与步骤（若状态为 running 且任务已处于终态，拒绝倒退覆盖）。"""
        now = float(self._now_value())
        recorded_step = f"{step}: {error}" if error and step != error else step
        with closing(self._connect()) as conn:
            if status == "running":
                conn.execute(
                    """
                    UPDATE assembly_tasks
                    SET last_step = CASE WHEN status IN ('completed', 'failed', 'aborted', 'cancelled') THEN last_step ELSE ? END,
                        progress = CASE WHEN status IN ('completed', 'failed', 'aborted', 'cancelled') THEN progress ELSE ? END,
                        status = CASE WHEN status IN ('completed', 'failed', 'aborted', 'cancelled') THEN status ELSE ? END,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (recorded_step, progress, status, now, task_id),
                )
            else:
                conn.execute(
                    "UPDATE assembly_tasks SET last_step = ?, progress = ?, status = ?, updated_at = ? WHERE id = ?",
                    (recorded_step, progress, status, now, task_id),
                )
            conn.commit()

    def update_task_duration(self, task_id: str, duration_seconds: float) -> None:
        """回填任务耗时（秒），不修改 updated_at，避免污染历史任务时间戳。"""
        if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, (int, float)):
            return
        val = float(duration_seconds)
        if not math.isfinite(val) or val <= 0.0:
            return
        rounded = round(val, 2) if val >= 0.01 else round(val, 4)
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE assembly_tasks SET duration_seconds = ? WHERE id = ?",
                (rounded, task_id),
            )
            conn.commit()

    def update_task_metrics(
        self,
        task_id: str,
        total_length: int = 0,
        contig_count: int = 0,
        n50: int = 0,
        gc_content: float = 0.0,
        is_circular: bool = False,
        avg_depth: float = 0.0,
        max_contig_length: int = 0,
        duration_seconds: Optional[float] = None,
    ) -> None:
        """记录组装产物的统计指标"""
        now = float(self._now_value())
        effective_max = max_contig_length if max_contig_length > 0 else (n50 if n50 > 0 else total_length)
        results_obj = {
            "total_length": total_length,
            "contigs": contig_count,
            "n50": n50,
            "gc_percent": gc_content,
            "is_circular": is_circular,
            "avg_depth": avg_depth,
            "max_contig_length": effective_max,
        }
        results_str = json.dumps(results_obj, cls=BioJsonEncoder)
        valid_duration: Optional[float] = None
        if (
            duration_seconds is not None
            and not isinstance(duration_seconds, bool)
            and isinstance(duration_seconds, (int, float))
            and math.isfinite(float(duration_seconds))
            and float(duration_seconds) > 0.0
        ):
            raw_d = float(duration_seconds)
            valid_duration = round(raw_d, 2) if raw_d >= 0.01 else round(raw_d, 4)

        with closing(self._connect()) as conn:
            if valid_duration is not None:
                conn.execute(
                    "UPDATE assembly_tasks SET results = ?, duration_seconds = ?, updated_at = ? WHERE id = ?",
                    (results_str, valid_duration, now, task_id),
                )
            else:
                conn.execute(
                    "UPDATE assembly_tasks SET results = ?, updated_at = ? WHERE id = ?",
                    (results_str, now, task_id),
                )
            conn.commit()

    def finalize_task(
        self,
        task_id: str,
        status: str,
        results: Optional[Dict[str, Any]] = None,
        duration_seconds: Optional[float] = None,
        last_step: Optional[str] = None,
    ) -> float:
        """标记任务结束并存储结果摘要，持久化精确耗时统计。"""
        now = float(self._now_value())
        if (
            duration_seconds is not None
            and not isinstance(duration_seconds, bool)
            and isinstance(duration_seconds, (int, float))
            and math.isfinite(float(duration_seconds))
            and float(duration_seconds) >= 0.0
        ):
            raw_dur = float(duration_seconds)
            duration = round(raw_dur, 2) if raw_dur >= 0.01 else round(raw_dur, 4)
        else:
            duration = 0.0
            task = self.get_task(task_id)
            if task and task.get("created_at"):
                raw_dur = max(0.0, now - float(task["created_at"]))
                duration = round(raw_dur, 2) if raw_dur >= 0.01 else round(raw_dur, 4)

        progress_val = 100.0 if status == "completed" else 0.0
        results_str = json.dumps(results, cls=BioJsonEncoder) if results else None
        with closing(self._connect()) as conn:
            if last_step is not None:
                conn.execute(
                    (
                        "UPDATE assembly_tasks "
                        "SET status = ?, last_step = ?, results = ?, updated_at = ?, progress = ?, duration_seconds = ? "
                        "WHERE id = ?"
                    ),
                    (status, last_step, results_str, now, progress_val, duration, task_id),
                )
            else:
                conn.execute(
                    (
                        "UPDATE assembly_tasks "
                        "SET status = ?, results = ?, updated_at = ?, progress = ?, duration_seconds = ? "
                        "WHERE id = ?"
                    ),
                    (status, results_str, now, progress_val, duration, task_id),
                )
            conn.commit()
        return duration

    def get_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        """获取任务历史列表"""
        with closing(self._connect()) as conn:
            cursor = conn.execute(
                "SELECT * FROM assembly_tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
            return [self._deserialize_row(row) for row in cursor.fetchall()]

    def get_incomplete_tasks(self) -> List[Dict[str, Any]]:
        """获取所有未完结的任务 (pending/queued/running)，按创建时间排序"""
        with closing(self._connect()) as conn:
            cursor = conn.execute(
                "SELECT * FROM assembly_tasks WHERE status IN ('pending', 'queued', 'running') ORDER BY created_at ASC"
            )
            return [self._deserialize_row(row) for row in cursor.fetchall()]

    def get_queued_tasks(self) -> List[Dict[str, Any]]:
        """获取所有等待中的任务 (pending / queued)，按创建时间排序"""
        with closing(self._connect()) as conn:
            cursor = conn.execute(
                "SELECT * FROM assembly_tasks WHERE status IN ('pending', 'queued') ORDER BY created_at ASC"
            )
            return [self._deserialize_row(row) for row in cursor.fetchall()]

    def reset_interrupted_tasks(self, exclude_task_ids: Optional[List[str]] = None) -> int:
        """服务重启自愈：将未完结任务（running/pending/queued）重置为 aborted。"""
        return self._reset_interrupted_with_statuses(
            statuses=("running", "pending", "queued"),
            step_label=None,
            exclude_task_ids=exclude_task_ids,
        )


# 单例导出
assembly_db = AssemblyDB()
__all__ = ["AssemblyDB", "BioJsonEncoder", "assembly_db"]
