# -*- coding: utf-8 -*-
"""
跨模块 GPU 显存租约协调器 (src.core.bio_runtime.gpu_lease)

职责：
1. 允许不同计算队列（如注释 Phold 常驻 Worker、前噬菌体发现 Unified 模型）在队列非空期间保留显存权重；
2. 跨模块申请 GPU 时自动触发前任占用者的释放回调，防止 8GB 级消费卡同时驻留双模型导致 OOM；
3. 纯 core 底层原语，严禁依赖任何上层业务模块。
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Dict, Optional

logger = logging.getLogger("core.bio_runtime.gpu_lease")

_lock = threading.RLock()
_release_callbacks: Dict[str, Callable[[], None]] = {}
_active_owner: Optional[str] = None


def register_gpu_owner(owner: str, release_fn: Callable[[], None]) -> None:
    """注册 GPU 显存常驻占用者及其安全释放回调。"""
    key = str(owner or "").strip()
    if not key:
        return
    with _lock:
        _release_callbacks[key] = release_fn


def get_active_gpu_owner() -> Optional[str]:
    with _lock:
        return _active_owner


def acquire_gpu_owner(owner: str) -> None:
    """
    声明指定模块即将使用 GPU 显存。
    若当前存在其他模块常驻显存，则先安全释放对方权重再切换归属。
    """
    global _active_owner
    key = str(owner or "").strip()
    if not key:
        return

    to_release: list[tuple[str, Callable[[], None]]] = []
    with _lock:
        if _active_owner and _active_owner != key:
            cb = _release_callbacks.get(_active_owner)
            if cb is not None:
                to_release.append((_active_owner, cb))
        _active_owner = key

    for prev_owner, cb in to_release:
        logger.info("GPU 显存跨模块切换 (%s -> %s)，正在释放前序常驻权重...", prev_owner, key)
        try:
            cb()
        except Exception as exc:
            logger.warning("释放前序 GPU 占用者 (%s) 异常: %s", prev_owner, exc)


def release_gpu_owner(owner: str) -> None:
    """主动释放指定占用者的常驻显存。"""
    global _active_owner
    key = str(owner or "").strip()
    if not key:
        return

    cb: Optional[Callable[[], None]] = None
    with _lock:
        cb = _release_callbacks.get(key)
        if _active_owner == key:
            _active_owner = None

    if cb is not None:
        try:
            cb()
        except Exception as exc:
            logger.warning("释放 GPU 占用者 (%s) 异常: %s", key, exc)


def release_all_gpu_owners() -> None:
    """释放全部已注册的常驻 GPU 显存（用于服务关闭与测试清理）。"""
    global _active_owner
    with _lock:
        items = list(_release_callbacks.items())
        _active_owner = None

    for key, cb in items:
        try:
            cb()
        except Exception as exc:
            logger.warning("全局释放 GPU 占用者 (%s) 异常: %s", key, exc)
