# -*- coding: utf-8 -*-
"""
Biobank 定期远端变更检测与增量同步调度器 (BiobankSyncScheduler)。

职责：
- 启动时执行僵尸任务自愈（重置异常遗留的 `checking` 连接器与 `running` 同步记录）；
- 持久化暂停/恢复状态 (`sys_config.biobank_sync_scheduler_paused`)；
- 通过串行互斥锁调度远端变更检查，避免 Playwright 持久化浏览器目录并发锁定；
- 以确定性 SHA-256 指纹判断远端表格是否有变化：无变化零写入，有变化则复用已拉取数据执行增量提交。
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi.concurrency import run_in_threadpool

from .connectors.tencent_docs_browser import (
    TencentDocsBrowserConnector,
    _sanitize_profile_name,
    is_tencent_docs_profile_busy,
)
from .schema import ensure_biobank_schema
from .strain_sheet_normalizer import (
    ALL_MATCHING_SHEETS_ID,
    ALL_STRAIN_SHEETS_ID,
    compute_normalized_fingerprint,
)
from .sync_pipeline import BiobankSyncPipeline

logger = logging.getLogger(__name__)

_PAUSED_CONFIG_KEY = "biobank_sync_scheduler_paused"
_MULTI_SHEET_PLUGIN_IDS = frozenset({"tencent_docs_browser", "local_file_sync"})

SyncCallback = Callable[[Dict[str, Any]], Awaitable[None]]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class BiobankSyncScheduler:
    """定时查询远端在线表格变更并自动触发增量同步的后台调度器。"""

    def __init__(
        self,
        pipeline: Optional[BiobankSyncPipeline] = None,
        *,
        tick_interval_sec: float = 30.0,
        on_synced: Optional[SyncCallback] = None,
    ) -> None:
        self.pipeline = pipeline or BiobankSyncPipeline()
        self.tick_interval_sec = max(0.02, float(tick_interval_sec))
        self._callbacks: List[SyncCallback] = [on_synced] if on_synced else []
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._loop_locks: Dict[int, asyncio.Lock] = {}
        self._active_connector_id: Optional[str] = None
        self._paused: bool = self._load_paused_flag()

    def register_on_synced(self, callback: SyncCallback) -> None:
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.pipeline.db_path)
        conn.row_factory = sqlite3.Row
        ensure_biobank_schema(conn.cursor())
        conn.commit()
        return conn

    def _load_paused_flag(self) -> bool:
        try:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='sys_config'"
                ).fetchone()
                if cur is None:
                    return False
                row = conn.execute(
                    "SELECT value FROM sys_config WHERE key = ?",
                    (_PAUSED_CONFIG_KEY,),
                ).fetchone()
                return bool(row and str(row["value"]).strip().lower() in {"1", "true", "yes"})
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("读取 Biobank 调度器暂停标记失败，默认启用: %s", exc)
            return False

    def _save_paused_flag(self, paused: bool) -> None:
        try:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sys_config (
                        key TEXT PRIMARY KEY,
                        value TEXT,
                        updated_at TEXT
                    )
                    """
                )
                conn.execute(
                    "INSERT OR REPLACE INTO sys_config (key, value, updated_at) VALUES (?, ?, ?)",
                    (_PAUSED_CONFIG_KEY, "true" if paused else "false", _utc_now_iso()),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("保存 Biobank 调度器暂停状态失败: %s", exc)

    def _get_async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        loop_id = id(loop)
        lock = self._loop_locks.get(loop_id)
        if lock is None:
            lock = asyncio.Lock()
            self._loop_locks[loop_id] = lock
        return lock

    def recover_interrupted_state(self) -> Dict[str, int]:
        """启动自愈：清理上次异常退出遗留的 checking 连接器与 running 同步审计记录。"""
        now_utc = _utc_now_iso()
        now_local = datetime.now().isoformat()
        conn = self._connect()
        try:
            c_cur = conn.execute(
                """
                UPDATE biobank_connectors
                SET last_change_status = 'error',
                    last_error = '上次变更检测因服务异常退出中断，已自动重置状态',
                    updated_at = ?
                WHERE last_change_status = 'checking'
                """,
                (now_local,),
            )
            r_cur = conn.execute(
                """
                UPDATE biobank_sync_runs
                SET status = 'failed',
                    error_message = COALESCE(error_message, '上次同步任务因服务异常退出中断，已自动恢复'),
                    finished_at = COALESCE(finished_at, ?)
                WHERE status IN ('running', 'pending')
                """,
                (now_utc,),
            )
            conn.commit()
            connectors_reset = int(c_cur.rowcount or 0)
            runs_reset = int(r_cur.rowcount or 0)
            if connectors_reset > 0 or runs_reset > 0:
                logger.info(
                    "[BiobankScheduler] 启动自愈完成: 重置连接器=%d, 重置中断运行=%d",
                    connectors_reset,
                    runs_reset,
                )
            return {"connectors_reset": connectors_reset, "runs_reset": runs_reset}
        finally:
            conn.close()

    def pause(self) -> Dict[str, Any]:
        self._paused = True
        self._save_paused_flag(True)
        return self.get_status()

    def resume(self) -> Dict[str, Any]:
        self._paused = False
        self._save_paused_flag(False)
        return self.get_status()

    def _resolve_effective_sheet_id(
        self,
        connector: Dict[str, Any],
        explicit_sheet_id: Optional[str],
    ) -> Optional[str]:
        if explicit_sheet_id:
            return explicit_sheet_id
        if connector.get("auto_sync_sheet_id"):
            return str(connector["auto_sync_sheet_id"])
        mapping_profile = dict(connector.get("mapping_profile") or {})
        if mapping_profile.get("sheet_id"):
            return str(mapping_profile["sheet_id"])
        if (
            connector.get("target_type") == "strain_records"
            and connector.get("plugin_id") in _MULTI_SHEET_PLUGIN_IDS
        ):
            return ALL_STRAIN_SHEETS_ID
        if connector.get("target_type") == "matching_assays":
            if connector.get("plugin_id") in _MULTI_SHEET_PLUGIN_IDS:
                return ALL_MATCHING_SHEETS_ID
            return "配型明细"
        return None

    def _is_connector_due(self, connector: Dict[str, Any], now_dt: datetime) -> bool:
        if not connector.get("enabled") or not connector.get("auto_sync_enabled"):
            return False
        interval_min = max(5, int(connector.get("sync_interval_minutes") or 30))
        last_checked = _parse_iso_dt(connector.get("last_checked_at"))
        if last_checked is None:
            return True
        elapsed_sec = (now_dt - last_checked).total_seconds()
        return elapsed_sec >= interval_min * 60

    async def _emit_synced(self, payload: Dict[str, Any]) -> None:
        for cb in list(self._callbacks):
            try:
                await cb(payload)
            except Exception as exc:
                logger.warning("执行 Biobank 同步后置回调失败: %s", exc)

    async def check_connector_now(
        self,
        connector_id: str,
        *,
        force_refresh: bool = True,
        force_sync: bool = False,
        conflict_strategy: str = "safe_merge",
        sheet_id: Optional[str] = None,
        exclude_client_id: Optional[str] = None,
        skip_if_busy: bool = False,
    ) -> Dict[str, Any]:
        """立即向远端查询一次变更；若指纹变动或本地尚无数据则原子增量提交并触发刷新事件。"""
        lock = self._get_async_lock()
        async with lock:
            self._active_connector_id = connector_id
            try:
                connector = await run_in_threadpool(self.pipeline.get_connector, connector_id)
                if skip_if_busy and connector.get("plugin_id") == "tencent_docs_browser":
                    cfg = dict(connector.get("config") or {})
                    profile_dir = TencentDocsBrowserConnector().get_profile_dir(
                        _sanitize_profile_name(cfg.get("profile_name"))
                    )
                    if is_tencent_docs_profile_busy(profile_dir):
                        logger.info(
                            "检测到前台正在写入或扫码（connector=%s），本轮定时同步让路跳过。",
                            connector_id,
                        )
                        return {
                            "ok": True,
                            "connector_id": connector_id,
                            "status": "skipped_busy",
                            "synced": False,
                            "changed": False,
                            "message": "前台正在执行保藏写入或扫码，已跳过本轮定时同步",
                        }
                effective_sheet_id = self._resolve_effective_sheet_id(connector, sheet_id)
                mapping_profile = dict(connector.get("mapping_profile") or {})
                effective_layout = str(mapping_profile.get("layout_mode") or "long_table")
                effective_panel_id = mapping_profile.get("panel_id") or None
                await run_in_threadpool(
                    self.pipeline.update_connector_check_state,
                    connector_id,
                    last_change_status="checking",
                )

                try:
                    _rec, dataset, resolved_target, normalized, clean_stats = await run_in_threadpool(
                        lambda: self.pipeline._fetch_and_normalize_detailed(  # noqa: SLF001
                            connector_id,
                            sheet_id=effective_sheet_id,
                            target_type=connector.get("target_type"),
                            layout_mode=effective_layout,
                            mapping=None,
                            panel_id=effective_panel_id,
                            raw_text=None,
                            force_refresh=force_refresh,
                        )
                    )
                    new_fingerprint = compute_normalized_fingerprint(
                        normalized,
                        target_type=resolved_target,
                    )
                    local_count = await run_in_threadpool(
                        self.pipeline.get_target_record_count,
                        resolved_target,
                    )
                    checked_at = _utc_now_iso()

                    if (
                        not force_sync
                        and connector.get("last_fingerprint") == new_fingerprint
                        and local_count > 0
                    ):
                        pruned = await run_in_threadpool(
                            self.pipeline.prune_empty_remote_shell_records,
                            connector_id,
                        )
                        await run_in_threadpool(
                            self.pipeline.update_connector_check_state,
                            connector_id,
                            last_change_status="unchanged",
                            last_checked_at=checked_at,
                            clear_error=True,
                        )
                        unchanged_result: Dict[str, Any] = {
                            "ok": True,
                            "connector_id": connector_id,
                            "sheet_id": effective_sheet_id,
                            "changed": False,
                            "status": "unchanged",
                            "fingerprint": new_fingerprint,
                            "total_rows": len(normalized),
                            "cleaned_stats": clean_stats,
                            "checked_at": checked_at,
                            "run": None,
                            "pruned_empty_count": pruned,
                            "target_type": resolved_target,
                            "exclude_client_id": exclude_client_id,
                        }
                        if pruned > 0:
                            await self._emit_synced(unchanged_result)
                        return unchanged_result

                    effective_strategy = (
                        conflict_strategy
                        if conflict_strategy in {"safe_merge", "keep_local", "overwrite_remote", "append_only"}
                        else "safe_merge"
                    )
                    commit_kwargs: Dict[str, Any] = {
                        "sheet_id": effective_sheet_id,
                        "target_type": resolved_target,
                        "layout_mode": effective_layout,
                        "panel_id": effective_panel_id,
                        "conflict_strategy": effective_strategy,
                        "skip_unchanged_rows": True,
                        "delete_missing_mode": "prune_unreferenced",
                        "preloaded": (dataset, resolved_target, normalized, clean_stats),
                    }
                    run = await run_in_threadpool(
                        lambda: self.pipeline.commit_sync(connector_id, **commit_kwargs)
                    )
                    summary = run.get("diff_summary") or {}
                    actual_changes = (
                        int(run.get("inserted_count") or 0)
                        + int(run.get("updated_count") or 0)
                        + int(run.get("deleted_count") or summary.get("deleted_count") or 0)
                        + int(run.get("pruned_empty_count") or summary.get("pruned_empty_count") or 0)
                        + int(run.get("missing_marked_count") or summary.get("missing_marked_count") or 0)
                    )
                    conflict_count = int(run.get("conflict_count") or 0)
                    preserved_local_count = int(
                        run.get("preserved_local_count") or summary.get("preserved_local_count") or 0
                    )
                    conflict_details = list(
                        run.get("conflict_details") or summary.get("conflict_details") or []
                    )
                    is_changed = bool(actual_changes > 0 or connector.get("last_fingerprint") != new_fingerprint)
                    result_status = (
                        "conflict"
                        if conflict_count > 0
                        else ("synced" if actual_changes > 0 else "unchanged")
                    )
                    result = {
                        "ok": True,
                        "connector_id": connector_id,
                        "sheet_id": effective_sheet_id,
                        "changed": is_changed,
                        "status": result_status,
                        "fingerprint": new_fingerprint,
                        "total_rows": len(normalized),
                        "cleaned_stats": clean_stats,
                        "checked_at": run.get("finished_at") or checked_at,
                        "conflict_count": conflict_count,
                        "conflict_details": conflict_details,
                        "preserved_local_count": preserved_local_count,
                        "run": run,
                        "target_type": resolved_target,
                        "exclude_client_id": exclude_client_id,
                    }
                    if is_changed:
                        await self._emit_synced(result)
                    return result
                except Exception as exc:
                    checked_at = _utc_now_iso()
                    await run_in_threadpool(
                        self.pipeline.update_connector_check_state,
                        connector_id,
                        last_change_status="error",
                        last_checked_at=checked_at,
                        last_error=str(exc),
                    )
                    logger.error(
                        "Biobank 远端变更检测失败 (connector=%s): %s",
                        connector_id,
                        exc,
                    )
                    raise
            finally:
                self._active_connector_id = None

    async def run_due_checks_once(self) -> List[Dict[str, Any]]:
        """执行一轮所有已启用且已到期的定时检测任务。"""
        if self._paused:
            return []
        now_dt = datetime.now(timezone.utc)
        connectors = await run_in_threadpool(self.pipeline.list_connectors)
        results: List[Dict[str, Any]] = []
        for conn in connectors:
            if not self._is_connector_due(conn, now_dt):
                continue
            cid = str(conn["id"])
            try:
                res = await self.check_connector_now(cid, force_refresh=True, skip_if_busy=True)
                results.append(res)
            except Exception as exc:
                results.append({"ok": False, "connector_id": cid, "status": "error", "error": str(exc)})
        return results

    async def _poll_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await self.run_due_checks_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Biobank 定时轮询循环异常（将继续下一周期）: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.tick_interval_sec)
            except asyncio.TimeoutError:
                continue

    def start(self) -> None:
        self.recover_interrupted_state()
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._poll_loop())
        logger.info("[INIT] Biobank 定期远端变更检测调度器已启动 (tick=%.1fs, paused=%s)", self.tick_interval_sec, self._paused)

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            if not self._task.done():
                self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Biobank 定期远端变更检测调度器已停止")

    def get_status(self) -> Dict[str, Any]:
        connectors = self.pipeline.list_connectors()
        scheduled = [
            {
                "id": c["id"],
                "name": c["name"],
                "target_type": c["target_type"],
                "auto_sync_enabled": bool(c.get("auto_sync_enabled")),
                "sync_interval_minutes": int(c.get("sync_interval_minutes") or 30),
                "auto_sync_sheet_id": c.get("auto_sync_sheet_id"),
                "last_checked_at": c.get("last_checked_at"),
                "last_change_status": c.get("last_change_status") or "never",
                "last_changed_at": c.get("last_changed_at"),
            }
            for c in connectors
            if c.get("enabled") and c.get("auto_sync_enabled")
        ]
        running = self._task is not None and not self._task.done()
        return {
            "running": running,
            "paused": self._paused,
            "active_connector_id": self._active_connector_id,
            "tick_interval_sec": self.tick_interval_sec,
            "scheduled_connectors": scheduled,
        }


_scheduler_singleton: Optional[BiobankSyncScheduler] = None


def get_biobank_sync_scheduler() -> BiobankSyncScheduler:
    """获取全局 Biobank 定期同步调度器单例。"""
    global _scheduler_singleton
    if _scheduler_singleton is None:
        _scheduler_singleton = BiobankSyncScheduler()
    return _scheduler_singleton
