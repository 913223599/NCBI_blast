# -*- coding: utf-8 -*-
"""
云端同步后台调度器（准实时防抖推送 + 自适应退避拉取）。

职责边界：
- 接收本地写事件通知，按 push_debounce_sec 合并连续编辑后触发增量推送；
- 空闲轮询无新数据时按 2 倍指数退避延长拉取周期（如 60s -> 120s -> 240s -> 300s），降低 TiDB Serverless RU 消耗；
- 严格执行 auto_sync_enabled、sync_enabled 与 read_only_mode 守卫检查；
- 使用 threading.Event.wait(timeout=...) 等待，禁止忙等空转，支持暂停/恢复与安全停止。
"""

from __future__ import annotations

import importlib
import inspect
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from src.backend.services.cloud_db import outbox_store

logger = logging.getLogger(__name__)

_VALID_TARGETS: Tuple[str, ...] = ("bacterial", "viral")
_RECONCILE_INTERVAL_SEC: float = 24 * 3600.0
_IDLE_POLL_CAP_SEC: float = 2.0

_SINGLETON_LOCK = threading.Lock()
_SCHEDULER_SINGLETON: Optional["CloudDbSyncScheduler"] = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _normalize_target(db_target: str) -> str:
    cleaned = str(db_target or "").strip().lower()
    if cleaned not in _VALID_TARGETS:
        raise ValueError(f"不支持的同步目标库: {db_target!r}，仅支持 {_VALID_TARGETS}")
    return cleaned


def _normalize_profiles(profiles: Sequence[str]) -> Tuple[str, ...]:
    normalized: List[str] = []
    for item in profiles:
        target = _normalize_target(item)
        if target not in normalized:
            normalized.append(target)
    return tuple(normalized) if normalized else _VALID_TARGETS


def _invoke_sync_callable(
    fn: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> Dict[str, Any]:
    """按目标函数签名过滤可选关键字参数，兼容真实引擎与极简测试桩。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        raw = fn(*args)
        return raw if isinstance(raw, dict) else {"ok": bool(raw), "success": bool(raw)}

    accepts_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_var_kw:
        raw = fn(*args, **kwargs)
    else:
        filtered = {
            k: v
            for k, v in kwargs.items()
            if k in sig.parameters and sig.parameters[k].kind != inspect.Parameter.POSITIONAL_ONLY
        }
        raw = fn(*args, **filtered)
    return raw if isinstance(raw, dict) else {"ok": bool(raw), "success": bool(raw)}


def _emit_event(
    notifier: Optional[Callable[..., Any]],
    event_name: str,
    payload: Dict[str, Any],
) -> None:
    if notifier is None:
        return
    try:
        sig = inspect.signature(notifier)
        positional = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(
            p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()
        )
        if has_varargs or len(positional) >= 2:
            notifier(event_name, payload)
        else:
            notifier({"event": event_name, **payload})
    except Exception as exc:
        logger.warning("同步调度器广播事件失败 (%s): %s", event_name, exc)


def _default_push_fn(
    profile_id: str,
    *,
    outbox_db_path: Optional[Union[str, Path]] = None,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    return push_outbox_to_cloud(
        profile_id,
        dry_run=False,
        outbox_db_path=outbox_db_path,
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )


def _default_pull_fn(
    profile_id: str,
    *,
    target_mode: str = "shadow",
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    mode = str(target_mode or "shadow").strip().lower()
    if mode == "shadow":
        from src.backend.services.cloud_db.hash_diff_engine import compare_cloud_with_local_by_hash

        return compare_cloud_with_local_by_hash(
            profile_id,
            strain_db_path=strain_db_path,
            sequences_db_path=sequences_db_path,
        )

    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    return pull_cloud_to_local(
        profile_id,
        target_mode=mode,
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )


def _default_reconcile_fn(
    profile_id: str,
    *,
    target_mode: str = "shadow",
    outbox_db_path: Optional[Union[str, Path]] = None,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    try:
        reconciler_mod = importlib.import_module("src.backend.services.cloud_db.reconciler")
    except ImportError:
        return {
            "success": False,
            "ok": False,
            "skipped": True,
            "error_code": "reconciler_unavailable",
            "error": "reconciler 模块尚未就绪，跳过对账",
        }
    fn = getattr(reconciler_mod, "run_hash_reconciliation", None)
    if not callable(fn):
        return {
            "success": False,
            "ok": False,
            "skipped": True,
            "error_code": "reconciler_unavailable",
            "error": "reconciler.run_hash_reconciliation 不可用",
        }
    return _invoke_sync_callable(
        fn,
        profile_id,
        target_mode=target_mode,
        outbox_db_path=outbox_db_path,
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )


class CloudDbSyncScheduler:
    """云端双库准实时防抖推送与自适应退避拉取后台调度器。"""

    def __init__(
        self,
        *,
        push_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        pull_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        reconcile_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        outbox_db_path: Optional[Union[str, Path]] = None,
        strain_db_path: Optional[Union[str, Path]] = None,
        sequences_db_path: Optional[Union[str, Path]] = None,
        event_notifier: Optional[Callable[..., Any]] = None,
        profiles: Sequence[str] = _VALID_TARGETS,
        pull_on_start: bool = True,
    ) -> None:
        self._push_fn = push_fn if push_fn is not None else _default_push_fn
        self._pull_fn = pull_fn if pull_fn is not None else _default_pull_fn
        self._reconcile_fn = reconcile_fn if reconcile_fn is not None else _default_reconcile_fn
        self._outbox_db_path = outbox_db_path
        self._strain_db_path = strain_db_path
        self._sequences_db_path = sequences_db_path
        self._event_notifier = event_notifier
        self._profiles = _normalize_profiles(profiles)
        self._pull_on_start = bool(pull_on_start)

        self._lock = threading.Lock()
        self._exec_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._running = False
        self._paused = False
        self._pending_debounce: Dict[str, float] = {}
        self._push_attempts: Dict[str, int] = {}
        self._current_pull_interval_sec = float(
            outbox_store.get_auto_sync_policy(db_path=self._outbox_db_path)["pull_min_interval_sec"]
        )
        self._next_pull_monotonic: Optional[float] = None
        self._next_reconcile_monotonic: Optional[float] = None

        self._last_push_at: Optional[str] = None
        self._last_pull_at: Optional[str] = None
        self._last_reconcile_at: Optional[str] = None
        self._last_error = ""

    def set_event_notifier(self, notifier: Optional[Callable[..., Any]]) -> None:
        """设置或替换调度器异步通知回调（如 broadcaster.broadcast_sync）。"""
        with self._lock:
            self._event_notifier = notifier

    def start(self) -> bool:
        """启动后台同步调度线程（幂等）。"""
        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._wake_event.clear()
            self._running = True
            policy = outbox_store.get_auto_sync_policy(db_path=self._outbox_db_path)
            min_sec = float(policy["pull_min_interval_sec"])
            if self._current_pull_interval_sec < min_sec:
                self._current_pull_interval_sec = min_sec
            now = time.monotonic()
            if self._next_pull_monotonic is None:
                self._next_pull_monotonic = now if self._pull_on_start else (now + self._current_pull_interval_sec)
            if self._next_reconcile_monotonic is None:
                self._next_reconcile_monotonic = now + _RECONCILE_INTERVAL_SEC

            thread = threading.Thread(
                target=self._run_loop,
                name="CloudDbSyncScheduler",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def stop(self, timeout_sec: float = 5.0) -> bool:
        """安全停止后台同步线程并等待退出。"""
        with self._lock:
            thread = self._thread
            self._running = False
            self._stop_event.set()
            self._wake_event.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, float(timeout_sec)))
        still_alive = thread is not None and thread.is_alive()
        if not still_alive:
            with self._lock:
                self._thread = None
        return not still_alive

    def pause(self) -> None:
        """暂停自动调度（保留状态与待防抖标记）。"""
        with self._lock:
            self._paused = True
            self._wake_event.set()

    def resume(self) -> None:
        """恢复自动调度并立即唤醒检查。"""
        with self._lock:
            self._paused = False
            self._wake_event.set()

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._running and self._thread is not None and self._thread.is_alive())

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def set_pull_interval_for_test(self, interval_sec: float) -> None:
        """仅用于单元测试调节当前退避拉取间隔。"""
        with self._lock:
            self._current_pull_interval_sec = max(1.0, float(interval_sec))
            self._next_pull_monotonic = time.monotonic() + self._current_pull_interval_sec
            self._wake_event.set()

    def notify_local_write(self, db_target: str) -> None:
        """记录本地写变更，按 push_debounce_sec 防抖合并推送并重置拉取间隔。"""
        target = _normalize_target(db_target)
        policy = outbox_store.get_auto_sync_policy(db_path=self._outbox_db_path)
        debounce_sec = float(policy["push_debounce_sec"])
        min_interval = float(policy["pull_min_interval_sec"])
        now = time.monotonic()
        with self._lock:
            self._pending_debounce[target] = now + debounce_sec
            self._current_pull_interval_sec = min_interval
            if self._next_pull_monotonic is not None:
                self._next_pull_monotonic = min(self._next_pull_monotonic, now + min_interval)
            self._wake_event.set()

    def _read_guards(self) -> Tuple[Dict[str, Any], bool, bool]:
        policy = outbox_store.get_auto_sync_policy(db_path=self._outbox_db_path)
        sync_enabled = outbox_store.get_sync_enabled(db_path=self._outbox_db_path)
        read_only_mode = outbox_store.get_read_only_mode(db_path=self._outbox_db_path)
        return policy, sync_enabled, read_only_mode

    def _execute_push_targets(
        self,
        targets: Sequence[str],
        *,
        sync_enabled: bool,
        read_only_mode: bool,
    ) -> Dict[str, Any]:
        if not sync_enabled:
            msg = "云端同步总开关未开启，已跳过推送"
            with self._lock:
                self._last_error = msg
            self._defer_push_targets(targets)
            return {"ok": False, "skipped_reason": "sync_disabled", "results": {}, "pushed": 0}
        if read_only_mode:
            msg = "当前处于只读保护模式，已阻断云端推送"
            with self._lock:
                self._last_error = msg
            self._defer_push_targets(targets)
            return {"ok": False, "skipped_reason": "read_only_mode", "results": {}, "pushed": 0}

        results: Dict[str, Any] = {}
        total_pushed = 0
        all_ok = True
        last_err = ""
        policy = outbox_store.get_auto_sync_policy(db_path=self._outbox_db_path)
        base_debounce = max(0.2, float(policy.get("push_debounce_sec") or 1.0))
        for pid in targets:
            try:
                res = _invoke_sync_callable(
                    self._push_fn,
                    pid,
                    outbox_db_path=self._outbox_db_path,
                    strain_db_path=self._strain_db_path,
                    sequences_db_path=self._sequences_db_path,
                )
            except Exception as exc:
                logger.warning("同步调度推送异常 (%s): %s", pid, exc)
                res = {"success": False, "ok": False, "profile_id": pid, "error": str(exc)}
            results[pid] = res
            total_pushed += int(res.get("pushed_count") or 0)
            target_ok = bool(res.get("ok", res.get("success", False)))
            if not target_ok:
                all_ok = False
                last_err = str(res.get("error") or res.get("error_code") or f"{pid} push failed")
            with self._lock:
                if target_ok:
                    self._pending_debounce.pop(pid, None)
                    self._push_attempts.pop(pid, None)
                else:
                    attempts = int(self._push_attempts.get(pid, 0)) + 1
                    self._push_attempts[pid] = attempts
                    # 失败或并发锁冲突时保留待推送标记，按指数退避自动重推
                    delay = min(60.0, base_debounce * (2.0 ** min(attempts - 1, 8)))
                    self._pending_debounce[pid] = time.monotonic() + delay

        with self._lock:
            self._last_push_at = _utc_now_iso()
            self._last_error = "" if all_ok else last_err

        if total_pushed > 0:
            _emit_event(
                self._event_notifier,
                "sync_pushed",
                {"targets": list(targets), "pushed_count": total_pushed},
            )
        return {"ok": all_ok, "skipped_reason": "", "results": results, "pushed": total_pushed}

    def _defer_push_targets(self, targets: Sequence[str]) -> None:
        """总开关关闭或只读保护时保留待推送标记，延后检查避免空转。"""
        try:
            policy = outbox_store.get_auto_sync_policy(db_path=self._outbox_db_path)
            base_debounce = max(0.2, float(policy.get("push_debounce_sec") or 1.0))
        except Exception:
            base_debounce = 1.0
        delay = max(5.0, base_debounce)
        with self._lock:
            deadline = time.monotonic() + delay
            for pid in targets:
                if pid in self._pending_debounce:
                    self._pending_debounce[pid] = deadline

    def _update_backoff_after_pull(
        self,
        *,
        total_pulled: int,
        all_ok: bool,
        policy: Dict[str, Any],
    ) -> float:
        min_sec = float(policy["pull_min_interval_sec"])
        max_sec = float(policy["pull_max_interval_sec"])
        now = time.monotonic()
        with self._lock:
            if not all_ok:
                next_interval = min(max_sec, max(min_sec, self._current_pull_interval_sec))
            elif total_pulled > 0:
                next_interval = min_sec
            else:
                base = max(min_sec, self._current_pull_interval_sec)
                next_interval = min(max_sec, base * 2.0)
            self._current_pull_interval_sec = next_interval
            self._next_pull_monotonic = now + next_interval
            return next_interval

    def _execute_pull_targets(
        self,
        targets: Sequence[str],
        *,
        policy: Dict[str, Any],
        sync_enabled: bool,
    ) -> Dict[str, Any]:
        if not sync_enabled:
            return {"ok": False, "skipped_reason": "sync_disabled", "results": {}, "pulled": 0, "deleted": 0}

        target_mode = str(policy.get("target_mode") or "shadow")
        results: Dict[str, Any] = {}
        total_pulled = 0
        total_deleted = 0
        all_ok = True
        last_err = ""
        for pid in targets:
            try:
                res = _invoke_sync_callable(
                    self._pull_fn,
                    pid,
                    target_mode=target_mode,
                    strain_db_path=self._strain_db_path,
                    sequences_db_path=self._sequences_db_path,
                )
            except Exception as exc:
                logger.warning("同步调度拉取异常 (%s): %s", pid, exc)
                res = {"success": False, "ok": False, "profile_id": pid, "error": str(exc)}
            results[pid] = res
            total_pulled += int(res.get("pulled_count") or 0)
            total_deleted += int(res.get("deleted_count") or 0)
            if not bool(res.get("ok", res.get("success", False))):
                all_ok = False
                last_err = str(res.get("error") or res.get("error_code") or f"{pid} pull failed")

        with self._lock:
            self._last_pull_at = _utc_now_iso()
            if not all_ok:
                self._last_error = last_err
            elif not last_err:
                self._last_error = ""

        next_interval = self._update_backoff_after_pull(
            total_pulled=total_pulled,
            all_ok=all_ok,
            policy=policy,
        )
        if total_pulled > 0 or total_deleted > 0:
            if target_mode == "production":
                self._invalidate_strain_cache()
            _emit_event(
                self._event_notifier,
                "data_updated",
                {
                    "module": "strains" if target_mode == "production" else "cloud_db_sync",
                    "profiles": list(targets),
                    "target_mode": target_mode,
                    "pulled_count": total_pulled,
                    "deleted_count": total_deleted,
                },
            )
            if target_mode == "production":
                _emit_event(
                    self._event_notifier,
                    "data_updated",
                    {
                        "module": "biobank_matching",
                        "profiles": list(targets),
                        "target_mode": target_mode,
                        "pulled_count": total_pulled,
                        "deleted_count": total_deleted,
                    },
                )
        return {
            "ok": all_ok,
            "skipped_reason": "",
            "results": results,
            "pulled": total_pulled,
            "deleted": total_deleted,
            "current_pull_interval_sec": next_interval,
        }

    def _execute_reconcile_if_due(self, policy: Dict[str, Any], sync_enabled: bool) -> None:
        if not sync_enabled or not bool(policy.get("daily_reconcile_enabled", False)):
            return
        now = time.monotonic()
        with self._lock:
            due = self._next_reconcile_monotonic is not None and now >= self._next_reconcile_monotonic
        if not due:
            return
        try:
            results: Dict[str, Any] = {}
            for pid in self._profiles:
                results[pid] = _invoke_sync_callable(
                    self._reconcile_fn,
                    pid,
                    target_mode=str(policy.get("target_mode") or "shadow"),
                    outbox_db_path=self._outbox_db_path,
                    strain_db_path=self._strain_db_path,
                    sequences_db_path=self._sequences_db_path,
                )
            reconcile_ok = all(
                bool(item.get("ok", item.get("success", False)))
                for item in results.values()
            )
            with self._lock:
                self._next_reconcile_monotonic = time.monotonic() + _RECONCILE_INTERVAL_SEC
                if reconcile_ok:
                    self._last_reconcile_at = _utc_now_iso()
        except Exception as exc:
            logger.warning("每日哈希对账执行异常: %s", exc)
            with self._lock:
                self._next_reconcile_monotonic = time.monotonic() + _RECONCILE_INTERVAL_SEC
                self._last_error = str(exc)

    def _collect_due_debounce_targets(self, now: float) -> List[str]:
        with self._lock:
            due = [target for target, deadline in self._pending_debounce.items() if deadline <= now]
            due.sort()
            return due

    def _invalidate_strain_cache(self) -> None:
        try:
            from src.backend.routes.strains import invalidate_cache

            invalidate_cache()
        except Exception as exc:
            logger.debug("云端拉取后刷新台账缓存失败（忽略）: %s", exc)

    def _compute_wait_seconds(self, policy: Dict[str, Any]) -> float:
        now = time.monotonic()
        with self._lock:
            if self._stop_event.is_set():
                return 0.0
            if self._paused or not bool(policy.get("auto_sync_enabled", False)):
                return _IDLE_POLL_CAP_SEC
            deadlines: List[float] = list(self._pending_debounce.values())
            if self._next_pull_monotonic is not None:
                deadlines.append(self._next_pull_monotonic)
            if not deadlines:
                return _IDLE_POLL_CAP_SEC
            nearest = min(deadlines)
            if nearest <= now:
                return 0.0
            return min(_IDLE_POLL_CAP_SEC, nearest - now)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            policy, sync_enabled, read_only_mode = self._read_guards()
            if not self._is_paused_internal() and bool(policy.get("auto_sync_enabled", False)):
                self._run_single_tick(policy, sync_enabled=sync_enabled, read_only_mode=read_only_mode)

            wait_sec = self._compute_wait_seconds(policy)
            if wait_sec > 0.0:
                with self._lock:
                    if self._stop_event.is_set():
                        break
                    self._wake_event.clear()
                self._wake_event.wait(timeout=wait_sec)

    def _is_paused_internal(self) -> bool:
        with self._lock:
            return self._paused

    def _run_single_tick(
        self,
        policy: Dict[str, Any],
        *,
        sync_enabled: bool,
        read_only_mode: bool,
    ) -> None:
        now = time.monotonic()
        due_push_targets = self._collect_due_debounce_targets(now)
        with self._lock:
            pull_due = self._next_pull_monotonic is not None and now >= self._next_pull_monotonic

        if not due_push_targets and not pull_due:
            with self._exec_lock:
                self._execute_reconcile_if_due(policy, sync_enabled)
            return

        with self._exec_lock:
            if due_push_targets:
                self._execute_push_targets(
                    due_push_targets,
                    sync_enabled=sync_enabled,
                    read_only_mode=read_only_mode,
                )
            if pull_due:
                self._execute_pull_targets(
                    self._profiles,
                    policy=policy,
                    sync_enabled=sync_enabled,
                )
            self._execute_reconcile_if_due(policy, sync_enabled)

    def trigger_now(
        self,
        direction: str = "both",
        profiles: Sequence[str] = _VALID_TARGETS,
    ) -> Dict[str, Any]:
        """手动立即触发一次指定方向和库列表的同步。"""
        dir_norm = str(direction or "both").strip().lower()
        if dir_norm not in ("push", "pull", "both"):
            raise ValueError(f"不支持的同步方向: {direction!r}")
        target_profiles = _normalize_profiles(profiles)
        policy, sync_enabled, read_only_mode = self._read_guards()

        push_summary: Dict[str, Any] = {"ok": True, "skipped_reason": "", "results": {}, "pushed": 0}
        pull_summary: Dict[str, Any] = {"ok": True, "skipped_reason": "", "results": {}, "pulled": 0, "deleted": 0}

        with self._exec_lock:
            if dir_norm in ("push", "both"):
                push_summary = self._execute_push_targets(
                    target_profiles,
                    sync_enabled=sync_enabled,
                    read_only_mode=read_only_mode,
                )
            if dir_norm in ("pull", "both"):
                pull_summary = self._execute_pull_targets(
                    target_profiles,
                    policy=policy,
                    sync_enabled=sync_enabled,
                )

        overall_ok = self._resolve_trigger_ok(dir_norm, push_summary, pull_summary)
        error_code = self._resolve_trigger_error_code(dir_norm, push_summary, pull_summary)
        status = self.get_runtime_status()
        res: Dict[str, Any] = {
            "success": overall_ok,
            "ok": overall_ok,
            "direction": dir_norm,
            "profiles": list(target_profiles),
            "sync_enabled": sync_enabled,
            "read_only_mode": read_only_mode,
            "push_skipped_reason": push_summary.get("skipped_reason", ""),
            "pull_skipped_reason": pull_summary.get("skipped_reason", ""),
            "push_results": push_summary.get("results", {}),
            "pull_results": pull_summary.get("results", {}),
            "total_pushed": int(push_summary.get("pushed", 0)),
            "total_pulled": int(pull_summary.get("pulled", 0)),
            "total_deleted": int(pull_summary.get("deleted", 0)),
            "current_pull_interval_sec": status["current_pull_interval_sec"],
            "last_error": status["last_error"],
        }
        if error_code:
            res["error_code"] = error_code
        return res

    @staticmethod
    def _resolve_trigger_ok(
        direction: str,
        push_summary: Dict[str, Any],
        pull_summary: Dict[str, Any],
    ) -> bool:
        if direction == "push":
            return bool(push_summary.get("ok", False))
        if direction == "pull":
            return bool(pull_summary.get("ok", False))
        # both 模式下若只读阻断推送但只读拉取成功，视为拉取方向正常完成
        if push_summary.get("skipped_reason") == "read_only_mode":
            return bool(pull_summary.get("ok", False))
        return bool(push_summary.get("ok", False)) and bool(pull_summary.get("ok", False))

    @staticmethod
    def _resolve_trigger_error_code(
        direction: str,
        push_summary: Dict[str, Any],
        pull_summary: Dict[str, Any],
    ) -> str:
        if direction == "push":
            return str(push_summary.get("skipped_reason") or "")
        if direction == "pull":
            return str(pull_summary.get("skipped_reason") or "")
        if pull_summary.get("skipped_reason"):
            return str(pull_summary["skipped_reason"])
        return str(push_summary.get("skipped_reason") or "")

    def get_runtime_status(self) -> Dict[str, Any]:
        """返回调度器当前运行态快照。"""
        policy, sync_enabled, read_only_mode = self._read_guards()
        with self._lock:
            running = bool(self._running and self._thread is not None and self._thread.is_alive())
            return {
                "running": running,
                "paused": self._paused,
                "policy": policy,
                "sync_enabled": sync_enabled,
                "read_only_mode": read_only_mode,
                "current_pull_interval_sec": self._current_pull_interval_sec,
                "last_push_at": self._last_push_at,
                "last_pull_at": self._last_pull_at,
                "last_reconcile_at": self._last_reconcile_at,
                "pending_debounce_targets": sorted(self._pending_debounce.keys()),
                "last_error": self._last_error,
            }


def get_cloud_db_sync_scheduler() -> CloudDbSyncScheduler:
    """获取进程级 CloudDbSyncScheduler 单例。"""
    global _SCHEDULER_SINGLETON
    with _SINGLETON_LOCK:
        if _SCHEDULER_SINGLETON is None:
            _SCHEDULER_SINGLETON = CloudDbSyncScheduler()
        return _SCHEDULER_SINGLETON


__all__ = [
    "CloudDbSyncScheduler",
    "get_cloud_db_sync_scheduler",
]
