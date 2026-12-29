# -*- coding: utf-8 -*-
"""物种中文名解析、Bio-Station 词典服务联动与项目级缓存。"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, Optional

from . import animal_knowledge as AK
from . import pathogen_kb as PK
from .constants import NO_HIT_RE, has_chinese

logger = logging.getLogger(__name__)

DictLookupFn = Callable[[str], str]

GENUS_ZH: Dict[str, str] = {
    "Aeromonas": "气单胞菌属",
    "Citrobacter": "柠檬酸杆菌属",
    "Plesiomonas": "邻单胞菌属",
    "Kurthia": "库特氏菌属",
    "Pseudomonas": "假单胞菌属",
    "Atlantibacter": "大西洋杆菌属",
    "Aquipseudomonas": "假水单胞菌属",
    "Morganella": "摩根菌属",
    "Comamonas": "丛毛单胞菌属",
    "Bacillus": "芽孢杆菌属",
    "Acinetobacter": "不动杆菌属",
    "Enterobacter": "肠杆菌属",
    "Glutamicibacter": "谷氨酸杆菌属",
    "Exiguobacterium": "微小杆菌属",
    "Sphingobacterium": "鞘氨醇杆菌属",
    "Vibrio": "弧菌属",
    "Staphylococcus": "葡萄球菌属",
    "Shewanella": "希瓦氏菌属",
    "Escherichia": "埃希氏菌属",
    "Klebsiella": "克雷伯氏菌属",
    "Salmonella": "沙门氏菌属",
    "Streptococcus": "链球菌属",
    "Lactobacillus": "乳杆菌属",
    "Enterococcus": "肠球菌属",
    "Serratia": "沙雷氏菌属",
    "Elizabethkingia": "伊丽莎白菌属",
    "Lactococcus": "乳球菌属",
    "Pseudolactococcus": "假乳球菌属",
    "Vagococcus": "游动球菌属",
    "Nocardia": "诺卡氏菌属",
    "Edwardsiella": "爱德华氏菌属",
    "Flavobacterium": "黄杆菌属",
    "Chryseobacterium": "金黄杆菌属",
}

SPECIES_ZH: Dict[str, str] = {
    "Bacillus subtilis": "枯草芽孢杆菌",
    "Bacillus licheniformis": "地衣芽孢杆菌",
    "Bacillus amyloliquefaciens": "解淀粉芽孢杆菌",
    "Bacillus cereus": "蜡样芽胞杆菌",
    "Acinetobacter baumannii": "鲍氏不动杆菌",
    "Acinetobacter lwoffii": "鲁氏不动杆菌",
    "Acinetobacter junii": "琼氏不动杆菌",
    "Exiguobacterium acetylicum": "乙酰微小杆菌",
    "Acinetobacter pittii": "皮特不动杆菌",
    "Bacillus stratosphericus": "同温层芽胞杆菌",
    "Enterobacter sichuanensis": "四川肠杆菌",
    "Glutamicibacter soli": "土壤谷氨酸杆菌",
    "Aeromonas veronii": "维氏气单胞菌",
    "Aeromonas hydrophila": "嗜水气单胞菌",
    "Aeromonas taiwanensis": "台湾气单胞菌",
    "Plesiomonas shigelloides": "类志贺邻单胞菌",
    "Citrobacter freundii": "弗氏柠檬酸杆菌",
    "Pseudomonas fluorescens": "荧光假单胞菌",
    "Pseudomonas entomophila": "昆虫致病假单胞菌",
    "Aquipseudomonas alcaligenes": "产碱假水单胞菌",
    "Kurthia gibsonii": "吉布森氏库特氏菌",
    "Atlantibacter hermannii": "赫尔曼大西洋杆菌",
}


def default_dict_lookup(latin: str) -> str:
    """尝试查询 Bio-Station 本地离线翻译词典（不发起网络 AI 调用）。"""
    term = latin.strip()
    if not term:
        return ""
    try:
        from src.utils.translation.translation_data_manager import get_translation_data_manager

        manager = get_translation_data_manager()
        found = manager.get_translation(term)
        if found and has_chinese(found):
            return str(found).strip()
    except Exception as exc:
        logger.debug("本地词典服务查询失败 (%s): %s", term, exc)
    return ""


def taxa(project: Dict[str, Any]) -> List[str]:
    """提取项目中去重且排序后的有效拉丁学名列表。"""
    return sorted(
        {
            str(r["latin"])
            for r in project.get("rows", [])
            if r.get("latin") and not NO_HIT_RE.search(str(r["latin"]))
        }
    )


class TaxonomyCatalogCache:
    """按项目数据签名缓存中文名映射，避免循环中重复计算形成 O(N^2) 开销。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: Dict[str, tuple[Any, List[Dict[str, Any]]]] = {}

    @staticmethod
    def _build_signature(
        project: Dict[str, Any],
        store: AK.Store,
        taxon_list: List[str],
    ) -> Any:
        host = PK.host_name(project, store=store)
        overrides = tuple(sorted((project.get("taxon_names") or {}).items()))
        originals = tuple(
            (str(r.get("latin", "")), str(r.get("species", "")))
            for r in project.get("rows", [])
            if r.get("latin") and has_chinese(r.get("species", ""))
        )
        local_rev = str(store.read().get("revision") or "")
        return (host, tuple(taxon_list), overrides, originals, local_rev)

    def catalog(
        self,
        project: Dict[str, Any],
        store: Optional[AK.Store] = None,
        dict_lookup: Optional[DictLookupFn] = None,
    ) -> List[Dict[str, Any]]:
        active_store = store or PK.user_store()
        lookup_fn = dict_lookup or default_dict_lookup
        taxon_list = taxa(project)
        pid = str(project.get("project_id") or "__default__")
        sig = self._build_signature(project, active_store, taxon_list)

        with self._lock:
            cached = self._entries.get(pid)
            if cached is not None and cached[0] == sig:
                return cached[1]

        host = PK.host_name(project, store=active_store)
        overrides = project.get("taxon_names") or {}
        first_original: Dict[str, str] = {}
        for r in project.get("rows", []):
            lat = str(r.get("latin") or "")
            sp = str(r.get("species") or "")
            if lat and lat not in first_original and has_chinese(sp):
                first_original[lat] = sp

        result: List[Dict[str, Any]] = []
        for idx, latin in enumerate(taxon_list, 1):
            local = active_store.record(latin, host)
            local_name = str((local or {}).get("chinese_name") or "")
            original = first_original.get(latin, "")
            dict_name = "" if (local_name or original) else str(lookup_fn(latin) or "").strip()
            if dict_name and not has_chinese(dict_name):
                dict_name = ""
            builtin_name = "" if (local_name or original or dict_name) else SPECIES_ZH.get(latin, "")
            default_name = local_name or original or dict_name or builtin_name
            default_source = (
                "本地维护名称"
                if local_name
                else "原始中文名称"
                if original
                else "系统词典名称"
                if dict_name
                else "内置中文名称"
                if builtin_name
                else "中文名待核实"
            )
            override = str(overrides.get(latin) or "").strip()
            name = override or default_name
            result.append(
                {
                    "latin": latin,
                    "name": name,
                    "display": name or f"待核实菌种{idx}",
                    "source": "人工中文名称" if override else default_source,
                    "pending": not bool(name),
                    "default_name": default_name,
                    "default_source": default_source,
                }
            )

        with self._lock:
            self._entries[pid] = (sig, result)
        return result


_DEFAULT_CACHE = TaxonomyCatalogCache()


def catalog(
    project: Dict[str, Any],
    store: Optional[AK.Store] = None,
    dict_lookup: Optional[DictLookupFn] = None,
) -> List[Dict[str, Any]]:
    return _DEFAULT_CACHE.catalog(project, store=store, dict_lookup=dict_lookup)


def species_map(
    project: Dict[str, Any],
    store: Optional[AK.Store] = None,
) -> Dict[str, str]:
    """返回 {latin: display} 快速字典供批量渲染使用。"""
    return {item["latin"]: item["display"] for item in catalog(project, store=store)}


def species_name(
    project: Dict[str, Any],
    row: Dict[str, Any],
    mapping: Optional[Dict[str, str]] = None,
) -> str:
    latin = str(row.get("latin") or "")
    sp = str(row.get("species") or "")
    if "测序失败" in sp and (not latin or NO_HIT_RE.search(latin)):
        return "测序失败"
    if not latin or NO_HIT_RE.search(latin):
        return "未匹配"
    lookup = mapping if mapping is not None else species_map(project)
    return lookup.get(latin, "未匹配")


def genus_name(project: Dict[str, Any], latin_genus: str) -> str:
    key = str(latin_genus).strip().casefold()
    overrides = project.get("genus_names") or {}
    for k, v in overrides.items():
        if str(k).strip().casefold() == key and v:
            return str(v)
    for k, v in GENUS_ZH.items():
        if k.casefold() == key:
            return v
    return f"{str(latin_genus).strip()}（中文名待补充）"
