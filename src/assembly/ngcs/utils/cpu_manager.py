# -*- coding: utf-8 -*-
"""NGCS 内部自适应 CPU 核心分配适配器（统一委托宿主 core.resource_guard）。"""
from __future__ import annotations

import os

from src.core.resource_guard import get_safe_cpu_budget, get_total_logical_cores


def get_adaptive_cpu_count(ratio: float = 0.90) -> int:
    """按比例计算安全并发线程数并预留系统核心防止主机卡死。"""
    env_val = os.environ.get("NGCS_CPU_RATIO")
    if env_val:
        try:
            parsed = float(env_val)
            if 0.05 <= parsed <= 1.0:
                ratio = parsed
        except ValueError:
            pass
    total = get_total_logical_cores()
    target = max(1, round(total * ratio))
    return get_safe_cpu_budget(requested=target, reserve_cores=2)
