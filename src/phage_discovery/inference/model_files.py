# -*- coding: utf-8 -*-
"""
模型权重目录文件解析纯路径工具（零 torch 依赖，供 model_registry 等离线模块安全复用）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence, Tuple


def _first_existing_file(root: Path, names: Sequence[str]) -> Optional[Path]:
    """按候选顺序返回目录中首个存在的文件路径。"""
    for name in names:
        cand = root / name
        if cand.exists():
            return cand
    return None


def resolve_model_dir_files(model_dir: Path) -> Tuple[Optional[Path], Optional[Path], Optional[Path]]:
    """统一解析模型目录中的权重、元信息与评估报告路径（优先识别 Stage 1.2，兼容 V4 命名）。"""
    root = Path(model_dir).resolve()
    weights = _first_existing_file(root, ("stage1_2.pt", "student_v4.pt"))
    meta = _first_existing_file(root, ("stage1_2_meta.json", "student_v4_meta.json"))
    report = _first_existing_file(root, ("stage1_2_report.json", "student_v4_report.json", "student_report.json"))
    return weights, meta, report
