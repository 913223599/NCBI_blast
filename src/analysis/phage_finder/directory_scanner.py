# -*- coding: utf-8 -*-
"""
前噬菌体扫描目录递归发现器

扫描指定本地目录（可选递归子目录）下所有支持的 FASTA / GenBank（含 .gz 压缩）基因组文件，
跳过隐藏目录与非法软链，自动处理不同子目录同名文件的默认任务名冲突。
"""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .model_registry import PROJECT_ROOT, _resolve_user_path

_FASTA_SUFFIXES: Tuple[str, ...] = (
    ".fasta.gz",
    ".fna.gz",
    ".fsa.gz",
    ".fa.gz",
    ".fasta",
    ".fna",
    ".fsa",
    ".fa",
)
_GENBANK_SUFFIXES: Tuple[str, ...] = (
    ".genbank.gz",
    ".gbff.gz",
    ".gbk.gz",
    ".gb.gz",
    ".genbank",
    ".gbff",
    ".gbk",
    ".gb",
)
_ALL_SUFFIXES: Tuple[str, ...] = _GENBANK_SUFFIXES + _FASTA_SUFFIXES
_SKIP_DIR_NAMES = frozenset({"__pycache__", "node_modules", ".git", ".hg", ".svn"})
_NATURAL_TOKEN_RE = re.compile(r"(\d+)")


def _natural_key(text: str) -> List[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in _NATURAL_TOKEN_RE.split(text)]


def _classify_genome_file(file_name: str) -> Optional[Tuple[str, str]]:
    """返回 (format, stem)；非支持扩展名返回 None。"""
    lower = file_name.lower()
    for ext in _GENBANK_SUFFIXES:
        if lower.endswith(ext):
            return "genbank", file_name[: len(file_name) - len(ext)] or file_name
    for ext in _FASTA_SUFFIXES:
        if lower.endswith(ext):
            return "fasta", file_name[: len(file_name) - len(ext)] or file_name
    return None


def _should_skip_dir(dir_name: str) -> bool:
    return not dir_name or dir_name.startswith(".") or dir_name in _SKIP_DIR_NAMES


def _collect_candidate_files(root_dir: Path, recursive: bool, max_files: int) -> Tuple[List[Tuple[Path, str, str, str]], bool]:
    """收集目录内的基因组文件，返回 ([(abs_path, rel_posix, fmt, stem), ...], truncated)。"""
    matched: List[Tuple[Path, str, str, str]] = []
    truncated = False

    if not recursive:
        try:
            entries = sorted(root_dir.iterdir(), key=lambda p: _natural_key(p.name))
        except OSError as exc:
            raise ValueError(f"无法读取目录内容: {exc}") from exc
        for entry in entries:
            if not entry.is_file():
                continue
            info = _classify_genome_file(entry.name)
            if info is None:
                continue
            if len(matched) >= max_files:
                truncated = True
                break
            matched.append((entry, entry.name, info[0], info[1]))
        return matched, truncated

    for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
        dirnames[:] = sorted(
            [d for d in dirnames if not _should_skip_dir(d)],
            key=_natural_key,
        )
        cur_dir = Path(dirpath)
        for fname in sorted(filenames, key=_natural_key):
            if fname.startswith("."):
                continue
            info = _classify_genome_file(fname)
            if info is None:
                continue
            fpath = cur_dir / fname
            if not fpath.is_file():
                continue
            if len(matched) >= max_files:
                truncated = True
                return matched, truncated
            rel_posix = fpath.relative_to(root_dir).as_posix()
            matched.append((fpath, rel_posix, info[0], info[1]))

    matched.sort(key=lambda item: _natural_key(item[1]))
    return matched, truncated


def scan_directory_genome_files(
    directory_path: str,
    *,
    recursive: bool = True,
    max_files: int = 500,
    project_root: Path = PROJECT_ROOT,
) -> Dict[str, Any]:
    """扫描本地目录（默认递归所有子目录）中的 FASTA/GenBank 基因组文件。"""
    cleaned = str(directory_path or "").strip()
    if not cleaned:
        raise ValueError("必须提供待扫描的本地目录路径")

    resolved_dir = _resolve_user_path(cleaned, project_root)
    if resolved_dir is None or not resolved_dir.exists():
        raise FileNotFoundError(f"目录不存在: {cleaned}")
    if not resolved_dir.is_dir():
        raise ValueError(f"目标路径不是有效目录: {resolved_dir}")

    safe_limit = max(1, min(2000, int(max_files)))
    raw_items, truncated = _collect_candidate_files(resolved_dir, recursive=recursive, max_files=safe_limit)

    stem_counts = Counter(stem.lower() for _, _, _, stem in raw_items)
    files_out: List[Dict[str, Any]] = []
    for fpath, rel_posix, fmt, stem in raw_items:
        parent_rel = Path(rel_posix).parent.as_posix()
        parent_label = "" if parent_rel == "." else parent_rel
        if stem_counts[stem.lower()] > 1 and parent_label:
            parent_prefix = parent_label.replace("/", "_")
            suggested_name = f"{parent_prefix}_{stem}_PhageScan"
        else:
            suggested_name = f"{stem}_PhageScan"
        try:
            size_bytes = int(fpath.stat().st_size)
        except OSError:
            size_bytes = 0
        files_out.append(
            {
                "path": str(fpath),
                "relative_path": rel_posix,
                "name": fpath.name,
                "parent_dir": parent_label,
                "size_bytes": size_bytes,
                "format": fmt,
                "suggested_task_name": suggested_name,
            }
        )

    return {
        "directory_path": str(resolved_dir),
        "recursive": bool(recursive),
        "total_files": len(files_out),
        "truncated": truncated,
        "max_files": safe_limit,
        "files": files_out,
    }
