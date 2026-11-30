# -*- coding: utf-8 -*-
"""
PHROG / Phold 注释字典核心加载与缓存原语 (src.core.bio_runtime.phrog_catalog)

仅接受显式文件路径参数，严禁导入 ToolConfig 或上层业务包。
提供线程安全懒加载、键规范化 (phrog_<id>)、NA 清洗及进程级缓存。
"""
from __future__ import annotations

import csv
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple, Union


def normalize_phrog_key(phrog_id: str) -> str:
    """将任意 PHROG 编号规范化为 ``phrog_<id>`` 形式。"""
    raw = str(phrog_id or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("phrog_"):
        return f"phrog_{raw[6:]}"
    return f"phrog_{raw}"


def _clean_na(text: Optional[str]) -> str:
    cleaned = str(text or "").strip()
    if cleaned.upper() == "NA":
        return ""
    return cleaned


class CorePhrogCatalog:
    """线程安全的本地 PHROG / Phold 注释表懒加载器与查询目录。"""

    def __init__(
        self,
        phrog_tsv: Union[str, Path],
        phold_tsv: Optional[Union[str, Path]] = None,
    ) -> None:
        self.phrog_tsv = Path(phrog_tsv)
        self.phold_tsv = Path(phold_tsv) if phold_tsv is not None else None
        self._lock = threading.Lock()
        self._loaded = False
        self._records: Dict[str, Tuple[str, str]] = {}

    def ensure_loaded(self) -> None:
        """线程安全地按需加载 ``phrog_annot_v4.tsv`` 与可选的 ``phold_annots_updated.tsv``。"""
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            records: Dict[str, Tuple[str, str]] = {}

            if self.phrog_tsv.is_file():
                with self.phrog_tsv.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.DictReader(fh, delimiter="\t"):
                        raw_id = str(row.get("phrog") or "").strip()
                        key = normalize_phrog_key(raw_id)
                        if not key:
                            continue
                        cat = _clean_na(row.get("category"))
                        annot = _clean_na(row.get("annot"))
                        records[key] = (cat, annot)

            if self.phold_tsv is not None and self.phold_tsv.is_file():
                with self.phold_tsv.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.DictReader(fh, delimiter="\t"):
                        raw_id = str(row.get("phrog") or "").strip()
                        key = normalize_phrog_key(raw_id)
                        if not key:
                            continue
                        func = _clean_na(row.get("function"))
                        prod = _clean_na(row.get("product"))
                        existing_cat, existing_ann = records.get(key, ("", ""))
                        if not existing_ann and prod and prod.lower() != "hypothetical protein":
                            records[key] = (existing_cat or func, prod)

            self._records = records
            self._loaded = True

    def get_entry(self, phrog_id: str) -> Tuple[str, str]:
        """根据 PHROG ID 查询 ``(category, annot)``，未命中返回 ``("", "")``。"""
        self.ensure_loaded()
        key = normalize_phrog_key(phrog_id)
        if not key:
            return ("", "")
        return self._records.get(key, ("", ""))

    def find_by_annot_keyword(
        self,
        keyword: str,
        *,
        case_sensitive: bool = False,
    ) -> Dict[str, Tuple[str, str]]:
        """按注释文本关键字检索匹配的 PHROG 条目字典 ``{phrog_id: (category, annot)}``。"""
        self.ensure_loaded()
        kw = str(keyword or "").strip()
        if not kw:
            return {}
        if case_sensitive:
            return {
                pid: pair
                for pid, pair in self._records.items()
                if kw in pair[1]
            }
        kw_lower = kw.lower()
        return {
            pid: pair
            for pid, pair in self._records.items()
            if kw_lower in pair[1].lower()
        }

    def to_tuple_map(self) -> Dict[str, Tuple[str, str]]:
        """导出完整的 ``{'phrog_<id>': (category, annot)}`` 映射副本。"""
        self.ensure_loaded()
        return dict(self._records)


_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_CACHE: Dict[Tuple[str, Optional[str]], CorePhrogCatalog] = {}


def get_core_phrog_catalog(
    phrog_tsv: Union[str, Path],
    phold_tsv: Optional[Union[str, Path]] = None,
) -> CorePhrogCatalog:
    """获取进程级缓存的 ``CorePhrogCatalog`` 实例（按解析后的文件路径元组隔离缓存）。"""
    phrog_key = str(Path(phrog_tsv).resolve())
    phold_key = str(Path(phold_tsv).resolve()) if phold_tsv is not None else None
    cache_key = (phrog_key, phold_key)
    with _CATALOG_CACHE_LOCK:
        cached = _CATALOG_CACHE.get(cache_key)
        if cached is None:
            cached = CorePhrogCatalog(phrog_tsv=phrog_tsv, phold_tsv=phold_tsv)
            _CATALOG_CACHE[cache_key] = cached
        return cached


def clear_core_phrog_catalog_cache() -> None:
    """清空进程级 PHROG 目录缓存。"""
    with _CATALOG_CACHE_LOCK:
        _CATALOG_CACHE.clear()


__all__ = [
    "CorePhrogCatalog",
    "clear_core_phrog_catalog_cache",
    "get_core_phrog_catalog",
    "normalize_phrog_key",
]
