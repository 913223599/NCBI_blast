# -*- coding: utf-8 -*-
"""批次 5 P1 回归测试：win_no_window_flags、http_guard、archive_guard、serial_queue、BlastManager 恢复与 Pyright __all__。"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import threading
import zipfile
from pathlib import Path

import pytest

from src.core import http_guard
from src.utils import archive_guard

pytestmark = pytest.mark.offline


def test_win_no_window_flags_helper() -> None:
    from src.core.compat import win_no_window_flags

    flags = win_no_window_flags()
    if os.name == "nt":
        assert flags == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        extra = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        assert (win_no_window_flags(extra) & flags) == flags
        assert (win_no_window_flags(extra) & extra) == extra
    else:
        assert flags == 0


def test_http_guard_rejects_control_chars_and_empty_hostname() -> None:
    with pytest.raises(ValueError):
        http_guard.validate_http_url("http://:80/test")
    with pytest.raises(ValueError):
        http_guard.validate_http_url("https://example.com/a\r\nX-Inject: 1")
    with pytest.raises(ValueError):
        http_guard.validate_http_url("https://example.com/a\x00b")


def test_archive_guard_blocks_ntfs_colon_and_zip_bomb(tmp_path: Path) -> None:
    # 1. NTFS 冒号 / 驱动器相对路径拦截
    zpath = tmp_path / "colon.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("C:evil.txt", "bad")
    with pytest.raises(ValueError):
        archive_guard.safe_extract_zip(zpath, tmp_path / "out1")

    # 2. 解压体积配额防 Zip Bomb
    zbig = tmp_path / "big.zip"
    with zipfile.ZipFile(zbig, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("payload.txt", "A" * 1024)
    with pytest.raises(ValueError):
        archive_guard.safe_extract_zip(zbig, tmp_path / "out2", max_total_bytes=128)


def test_blast_manager_resume_paused_task_wakes_existing_engine() -> None:
    from src.blast.manager import BlastManager, BlastTask, TaskStatus

    resumed_calls: list[str] = []
    submitted_calls: list[str] = []

    class FakeEngine:
        def resume(self):
            resumed_calls.append("resumed")

    class FakeStore:
        def save_task(self, _task):
            pass

    class FakeScheduler:
        def submit(self, task):
            submitted_calls.append(task.task_id)

    mgr = object.__new__(BlastManager)
    mgr._lock = threading.RLock()
    mgr.logger = logging.getLogger("test_blast_resume")
    setattr(mgr, "store", FakeStore())
    setattr(mgr, "scheduler", FakeScheduler())
    mgr.results_dir = Path(".")
    task = BlastTask("t_paused_1", {"query": ">a\nATGC\n"})
    task.status = TaskStatus.PAUSED
    task.engine = FakeEngine()
    mgr.tasks = {"t_paused_1": task}

    assert mgr.resume_task("t_paused_1") is True
    assert resumed_calls == ["resumed"], "PAUSED 且原 engine 存活时必须直接唤醒原线程"
    assert submitted_calls == [], "不得重复提交到调度器造成双 worker 写冲突与原线程死锁"
    assert task.status == TaskStatus.RUNNING


def test_pausable_serial_queue_preserves_queued_ids_on_start_workers() -> None:
    from src.core.serial_queue import BasePausableSerialQueue

    excluded_seen: list[list[str]] = []

    class FakeDB:
        def reset_interrupted_tasks(self, exclude_task_ids=None):
            excluded_seen.append(list(exclude_task_ids or []))
            return 0

    class DummyQueue(BasePausableSerialQueue):
        engine_label = "dummy"
        db_name = "dummy_db"

        def _get_db(self):
            return FakeDB()

        async def _broadcast_status(self) -> None:
            pass

    async def _run():
        q = DummyQueue()
        q._init_base_state()
        q._logger = logging.getLogger("dummy_queue")
        q._queued_ids = {"q_task_1", "q_task_2"}
        q._current_task_id = "run_task_0"

        async def _noop(_payload):
            pass

        await q.start_workers(_noop)
        if q._worker_task:
            q._worker_task.cancel()
            try:
                await q._worker_task
            except asyncio.CancelledError:
                pass

    asyncio.run(_run())
    assert excluded_seen, "start_workers 应调用 reset_interrupted_tasks"
    assert set(excluded_seen[0]) >= {"run_task_0", "q_task_1", "q_task_2"}


def test_utils_init_does_not_fallback_import_file_handler_on_unknown_attr() -> None:
    import src.utils as utils_pkg

    with pytest.raises(AttributeError):
        getattr(utils_pkg, "definitely_nonexistent_attr_xyz_123")
