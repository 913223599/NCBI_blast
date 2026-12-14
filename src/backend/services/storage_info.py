# -*- coding: utf-8 -*-
"""本地数据存储诊断：返回当前进程实际使用的 strain.db 路径与关键计数。

用于系统设置页排查「提交后重启数据丢失」这类问题：确认写入的是哪一个数据库文件。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict


def get_local_storage_info() -> Dict[str, Any]:
    from ..strain_db import get_strain_db_manager

    db_path = Path(get_strain_db_manager().db_path).resolve()
    info: Dict[str, Any] = {
        "success": True,
        "db_path": str(db_path),
        "db_exists": db_path.is_file(),
        "db_size_bytes": db_path.stat().st_size if db_path.is_file() else 0,
        "panels": 0,
        "plates": 0,
        "assays_total": 0,
        "assays_with_plate": 0,
        "last_assay_updated_at": None,
    }
    if not db_path.is_file():
        return info

    try:
        from ..db_paths import sqlite_readonly_uri

        conn = sqlite3.connect(sqlite_readonly_uri(db_path), uri=True)
        try:
            info["panels"] = int(conn.execute("SELECT COUNT(*) FROM matching_panels").fetchone()[0])
            info["plates"] = int(conn.execute("SELECT COUNT(*) FROM matching_plates").fetchone()[0])
            row = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       COALESCE(SUM(CASE WHEN plate_id IS NOT NULL THEN 1 ELSE 0 END), 0) AS with_plate,
                       MAX(updated_at) AS last_updated
                FROM phage_host_assays
                """
            ).fetchone()
            if row is not None:
                info["assays_total"] = int(row[0] or 0)
                info["assays_with_plate"] = int(row[1] or 0)
                info["last_assay_updated_at"] = row[2]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        info["success"] = False
        info["error"] = f"读取本地数据库失败: {exc}"
    return info
