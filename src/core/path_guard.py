# -*- coding: utf-8 -*-
"""统一路径与标识防穿越安全守卫（src/core 零外部依赖）。"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

_FORBIDDEN_ID_CHARS = ("/", "\\", "..", "\x00", ":", "\r", "\n")


def validate_safe_id(raw_id: str, label: str = "ID") -> str:
    """校验单层任务/数据库标识，拒绝路径分隔符、上级目录引用与控制字符。"""
    clean = (raw_id or "").strip()
    if not clean or clean in (".", ".."):
        raise ValueError(f"非法的 {label}: {raw_id!r}")
    if any(token in clean for token in _FORBIDDEN_ID_CHARS):
        raise ValueError(f"非法的 {label}（包含禁用路径字符）: {raw_id!r}")
    return clean


def resolve_safe_child(base_dir: Path, child_name: str, *, allow_nested: bool = False) -> Path:
    """将子路径安全解析在 base_dir 之下，禁止符号或相对路径逃逸。"""
    base_resolved = base_dir.resolve()
    if allow_nested:
        raw = (child_name or "").strip()
        if not raw or "\x00" in raw:
            raise ValueError(f"非法子路径: {child_name!r}")
        raw_path = Path(raw)
        if raw_path.is_absolute():
            raise ValueError(f"禁止传入绝对路径: {child_name!r}")
        candidate = (base_resolved / raw_path).resolve()
    else:
        clean = validate_safe_id(child_name, label="目录/文件标识")
        candidate = (base_resolved / clean).resolve()

    if candidate == base_resolved or not candidate.is_relative_to(base_resolved):
        raise ValueError(f"路径越界拒绝访问: {child_name!r}")
    return candidate


def resolve_allowed_read_file(
    raw_path: str,
    allowed_roots: Sequence[Path],
    *,
    project_root: Optional[Path] = None,
    allowed_exts: Optional[Sequence[str]] = None,
) -> Path:
    """校验待读取文件路径必须落在允许的根目录集合内，且符合可选扩展名白名单。"""
    text = (raw_path or "").strip()
    if not text or "\x00" in text:
        raise ValueError("文件路径为空或包含非法空字符")

    p = Path(text)
    if not p.is_absolute() and project_root is not None:
        p = project_root / p
    resolved = p.resolve()

    allowed_resolved = [root.resolve() for root in allowed_roots]
    if not any(resolved.is_relative_to(root) for root in allowed_resolved):
        raise ValueError(f"拒绝访问受控目录之外的文件: {raw_path}")

    if allowed_exts:
        normalized_exts = {ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in allowed_exts}
        if resolved.suffix.lower() not in normalized_exts:
            raise ValueError(f"不支持读取该扩展名文件: {resolved.suffix}")

    return resolved
