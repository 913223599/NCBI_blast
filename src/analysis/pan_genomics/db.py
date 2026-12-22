# -*- coding: utf-8 -*-
"""
泛基因组比较分析任务 SQLite 持久化层（继承 src.core.task_db.BaseTaskDB，WAL 模式）
"""
from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

from ...core.task_db import BaseTaskDB

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class PanGenomicsDB(BaseTaskDB):
    """持久化管理泛基因组比较分析任务元信息、队列状态与产物索引。"""

    table_name = "pan_genomics_tasks"
    id_column = "task_id"
    json_columns = ("params_json", "summary_json", "files_json")
    pop_json_columns = True

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        resolved = Path(db_path) if db_path is not None else (PROJECT_ROOT / "database" / "pan_genomics.db")
        super().__init__(resolved)

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pan_genomics_tasks (
                    task_id TEXT PRIMARY KEY,
                    task_name TEXT,
                    sample_count INTEGER DEFAULT 0,
                    status TEXT,
                    progress INTEGER DEFAULT 0,
                    current_step TEXT,
                    error_msg TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    params_json TEXT,
                    summary_json TEXT,
                    files_json TEXT,
                    result_path TEXT
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pan_genomics_status ON pan_genomics_tasks(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pan_genomics_created ON pan_genomics_tasks(created_at)")
            conn.commit()

    def create_task(
        self,
        task_id: str,
        task_name: str,
        sample_count: int,
        params: Optional[Dict[str, Any]] = None,
        status: str = "queued",
    ) -> bool:
        now_str = self._now_str()
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO pan_genomics_tasks (
                    task_id, task_name, sample_count, status, progress, current_step,
                    created_at, updated_at, params_json, summary_json, files_json, result_path
                )
                VALUES (?, ?, ?, ?, 0, '已加入泛基因组分析队列...', ?, ?, ?, '{}', '{}', '')
                """,
                (
                    task_id,
                    task_name,
                    int(sample_count),
                    status,
                    now_str,
                    now_str,
                    json.dumps(params or {}, ensure_ascii=False),
                ),
            )
            conn.commit()
        return True

    def mark_completed(
        self,
        task_id: str,
        summary: Dict[str, Any],
        files: Dict[str, str],
        result_path: str = "",
    ) -> None:
        now_str = self._now_str()
        with closing(self._connect()) as conn:
            conn.execute(
                """
                UPDATE pan_genomics_tasks
                SET status = 'completed',
                    progress = 100,
                    current_step = '泛基因组比较分析已完成',
                    summary_json = ?,
                    files_json = ?,
                    result_path = ?,
                    updated_at = ?
                WHERE task_id = ?
                """,
                (
                    json.dumps(summary, ensure_ascii=False),
                    json.dumps(files, ensure_ascii=False),
                    result_path,
                    now_str,
                    task_id,
                ),
            )
            conn.commit()

    def mark_failed(self, task_id: str, error_msg: str) -> None:
        self._mark_failed_with_step(task_id, error_msg, "泛基因组分析失败")

    def mark_cancelled(self, task_id: str) -> None:
        self._mark_cancelled_with_step(task_id, "已取消")

    def rename_task(self, task_id: str, task_name: str) -> bool:
        """更新指定泛基因组分析任务的显示名称。"""
        now_str = self._now_str()
        with closing(self._connect()) as conn:
            cur = conn.execute(
                """
                UPDATE pan_genomics_tasks
                SET task_name = ?,
                    updated_at = ?
                WHERE task_id = ?
                """,
                (task_name, now_str, task_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_tasks(self, limit: int = 200) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT task_id, task_name, sample_count, status, progress, current_step,
                       error_msg, created_at, updated_at, params_json, summary_json,
                       files_json, result_path
                FROM pan_genomics_tasks
                ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [self._deserialize_row(r) for r in rows]

    def get_incomplete_tasks(self) -> List[Dict[str, Any]]:
        """获取所有未完成的任务（用于队列快照与自愈恢复）。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT task_id, task_name, sample_count, status, progress,
                       current_step, created_at, updated_at
                FROM pan_genomics_tasks
                WHERE status IN ('running', 'queued', 'pending')
                ORDER BY created_at ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def reset_interrupted_tasks(self, exclude_task_ids: Optional[List[str]] = None) -> int:
        """服务重启安全自愈：将此前处于 running/queued/pending 的遗留任务标记为 cancelled。"""
        return self._reset_interrupted_with_statuses(
            statuses=("running", "queued", "pending"),
            step_label="服务重启导致中断，已重置",
            exclude_task_ids=exclude_task_ids,
        )


pan_genomics_db = PanGenomicsDB()
__all__ = ["PanGenomicsDB", "pan_genomics_db"]
