# -*- coding: utf-8 -*-
"""
实验室新规则菌株编号、属码路由、空缺优先冻存盒算号与标签打印契约引擎。

纯计算与协议模块（无 Playwright 副作用），直接服务于保藏工作台、规则页与远端写回器。
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .freezer_binding import parse_tube_slot_labels
from .strain_sheet_normalizer import BUILTIN_GENUS_RULES, BUILTIN_PHAGE_GENUS_RULES

DEFAULT_TUBE_COUNT = 3
MIN_TUBE_COUNT = 1
MAX_TUBE_COUNT = 12
SLOTS_PER_BOX = 100

STANDARD_PRESERVATION_HEADERS: Tuple[str, ...] = (
    "编号",
    "标识",
    "种名",
    "保存位置",
    "入库时间",
    "菌株来源",
    "宿主样本",
    "毒力基因",
    "最适培养温度",
    "选择性平板1菌落特征",
    "选择性平板2菌落特征",
    "氧化酶实验",
    "触媒实验",
    "是否验证",
    "是否测序",
    "是否为扩增宿主",
    "原编号（其他来源需填）",
    "能否被裂解",
    "裂解phage编号",
)

STANDARD_PHAGE_PRESERVATION_HEADERS: Tuple[str, ...] = (
    "编号",
    "标识",
    "保存位置",
    "入库时间",
    "种名",
    "毒株来源",
    "噬菌体原始编号",
    "初始宿主菌编号",
    "最适宿主菌编号",
    "最适扩增温度",
    "最高扩增效价",
    "入库效价",
    "最适培养基条件",
    "生活习性",
    "是否验证",
    "是否测序",
    "是否有解聚环",
    "是否为基础方",
    "原编号（其他来源需填）",
)

_GENUS_CODE_RE = re.compile(r"^([A-Z]{4}|ZJ)$")
_PHAGE_GENUS_CODE_RE = re.compile(r"^[A-Z]{2}P[A-Z]$")


def infer_genus_category(genus_code: str) -> str:
    """根据 4 位实验室属码第 3 位字母推断分类（ZJ / P / B）。"""
    clean = (genus_code or "").strip().upper()
    if clean == "ZJ":
        return "ZJ"
    if _PHAGE_GENUS_CODE_RE.match(clean):
        return "P"
    return "B"


def is_phage_genus_code(genus_code: str) -> bool:
    """判断属码是否属于噬菌体分表（第 3 位为 P）。"""
    return infer_genus_category(genus_code) == "P"


def index_to_box_code(box_index: int) -> str:
    """将 0-based 冻存盒序号转为两位及以上大写字母盒号（0->AA, 25->AZ, 26->BA）。"""
    if box_index < 0:
        raise ValueError(f"box_index 不能为负数: {box_index}")
    high = box_index // 26
    low = box_index % 26
    return f"{chr(65 + high)}{chr(65 + low)}"


def box_code_to_index(box_code: str) -> int:
    """将两位大写字母盒号转换回 0-based 盒序号（AA->0, AB->1, BA->26）。"""
    clean = (box_code or "").strip().upper()
    if len(clean) == 2 and clean.isalpha():
        return (ord(clean[0]) - 65) * 26 + (ord(clean[1]) - 65)
    return 0


def normalize_tube_count(raw_val: Any, default: int = DEFAULT_TUBE_COUNT) -> int:
    """规范化单株保种管数，约束在 1~12 管之间。"""
    if raw_val in (None, ""):
        return default
    try:
        num = int(float(raw_val))
    except (TypeError, ValueError):
        return default
    return max(MIN_TUBE_COUNT, min(MAX_TUBE_COUNT, num))


_PASSAGE_NUM_RE = re.compile(r"^[Pp]?(\d+)$")


def normalize_passage_value(raw_value: Any) -> Tuple[str, Optional[int]]:
    """规范化传代代数为 `(展示标签如 'P1', 整型代数如 1)`；0 或空串返回 `('', None)`。"""
    text = "" if raw_value is None else str(raw_value).strip()
    if not text:
        return "", None
    matched = _PASSAGE_NUM_RE.match(text)
    if matched:
        num = int(matched.group(1))
        if num <= 0:
            return "", None
        return f"P{num}", num
    return text, None


def format_box_position(
    genus_code: str,
    box_index: int,
    start_slot: int,
    tube_count: int,
) -> Dict[str, Any]:
    """根据盒序号、起始孔号与管数生成标准盒位区间与孔位数组。"""
    clean_genus = (genus_code or "").strip().upper()
    count = normalize_tube_count(tube_count)
    box_code = index_to_box_code(box_index)
    box_id = f"{clean_genus}-{box_code}"
    tube_slots = [f"{start_slot + offset:02d}" for offset in range(count)]
    slot_range = tube_slots[0] if count == 1 else f"{tube_slots[0]}~{tube_slots[-1]}"
    return {
        "box_code": box_code,
        "box_id": box_id,
        "slot_range": slot_range,
        "tube_slots": tube_slots,
        "tube_count": count,
        "position": f"{box_id}-{slot_range}",
    }


def serial_to_box_location(
    genus_code: str,
    serial: int,
    *,
    tube_count: int = DEFAULT_TUBE_COUNT,
) -> Dict[str, Any]:
    """根据属码与 1-based 流水号计算标准编号、盒号、连管孔位与完整位置文本。"""
    clean_genus = (genus_code or "").strip().upper()
    if not clean_genus:
        raise ValueError("genus_code 不能为空")
    if serial < 1:
        raise ValueError(f"serial 必须 >= 1，当前为 {serial}")

    count = normalize_tube_count(tube_count)
    if count == DEFAULT_TUBE_COUNT:
        box_index = (serial - 1) // 33
        in_box_index = (serial - 1) % 33
        start_slot = in_box_index * 3 + 1
        tube_slots = [f"{start_slot + offset:02d}" for offset in range(3)]
        slot_range = f"{tube_slots[0]}~{tube_slots[2]}"
        box_code = index_to_box_code(box_index)
        box_id = f"{clean_genus}-{box_code}"
        position = f"{box_id}-{slot_range}"
        sample_code = f"{clean_genus}{serial:04d}"
        return {
            "sample_code": sample_code,
            "genus_code": clean_genus,
            "serial_number": serial,
            "box_code": box_code,
            "box_id": box_id,
            "slot_range": slot_range,
            "tube_slots": tube_slots,
            "position": position,
        }

    per_box = max(1, SLOTS_PER_BOX // count)
    box_index = (serial - 1) // per_box
    in_box_index = (serial - 1) % per_box
    start_slot = in_box_index * count + 1
    loc_info = format_box_position(clean_genus, box_index, start_slot, count)
    return {
        "sample_code": f"{clean_genus}{serial:04d}",
        "genus_code": clean_genus,
        "serial_number": serial,
        **loc_info,
    }


def _extract_chinese_initials_checked(genus_cn: str) -> Tuple[List[str], Optional[str]]:
    """剥离中文属名尾部'属'并提取前 2 个汉字的拼音首字母大写，缺 pypinyin 时返回明确依赖标识。"""
    cleaned = (genus_cn or "").strip()
    if cleaned.endswith("属") and len(cleaned) > 1:
        cleaned = cleaned[:-1].strip()
    hanzi = [ch for ch in cleaned if "\u4e00" <= ch <= "\u9fff"]
    if not hanzi:
        return [], None
    try:
        from pypinyin import Style, lazy_pinyin  # type: ignore[import-untyped]
    except ImportError:
        return [], "pypinyin"

    res = lazy_pinyin("".join(hanzi[:2]), style=Style.FIRST_LETTER)
    initials: List[str] = []
    for item in res:
        token = (item or "").strip()
        if token and token[0].isalpha():
            initials.append(token[0].upper())
    return initials[:2], None


def _extract_chinese_initials(genus_cn: str) -> List[str]:
    initials, _missing = _extract_chinese_initials_checked(genus_cn)
    return initials


def _extract_latin_genus_word(species_latin: str) -> str:
    cleaned = (species_latin or "").strip()
    if not cleaned:
        return ""
    tokens = re.findall(r"[A-Za-z]+", cleaned)
    for tok in tokens:
        if tok.lower() in {"candidatus", "sp", "spp", "cf", "aff", "subsp", "var", "strain"}:
            continue
        return tok.capitalize()
    return tokens[0].capitalize() if tokens else ""


def _invoke_genus_resolver(
    genus_resolver: Optional[Callable[[str, str], Dict[str, Any]]],
    species_cn: str,
    species_latin: str,
) -> Tuple[str, str]:
    if genus_resolver is None:
        return "", ""
    res = genus_resolver((species_cn or "").strip(), (species_latin or "").strip())
    if not isinstance(res, dict):
        return "", ""
    cn = str(res.get("genus_cn") or "").strip()
    latin = _extract_latin_genus_word(str(res.get("genus_latin") or ""))
    return cn, latin


def suggest_genus_code(
    genus_cn: str,
    genus_latin: str,
    existing_codes: Optional[set[str]] = None,
    *,
    genus_resolver: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    species_cn: str = "",
    species_latin: str = "",
    category: str = "B",
) -> Dict[str, Any]:
    """按公式 `[中文属名前2字拼音首字母] + (B|P) + [拉丁属名首字母]` 生成 4 位属码建议。"""
    cat_char = "P" if (category or "").strip().upper() in {"P", "PHAGE", "噬菌体"} else "B"
    raw_genus_cn = (genus_cn or "").strip()
    raw_genus_latin = _extract_latin_genus_word(genus_latin)
    sp_cn = (species_cn or "").strip()
    sp_latin = (species_latin or "").strip()

    res_cn, res_latin = "", ""
    if genus_resolver is not None and (not raw_genus_cn or not raw_genus_latin or sp_cn or sp_latin):
        res_cn, res_latin = _invoke_genus_resolver(
            genus_resolver,
            sp_cn or raw_genus_cn,
            sp_latin or raw_genus_latin,
        )

    effective_cn = raw_genus_cn or res_cn
    latin_word = raw_genus_latin or res_latin or _extract_latin_genus_word(sp_latin)

    if not effective_cn:
        return {
            "suggested_code": "",
            "genus_cn": "",
            "genus_latin": latin_word,
            "conflict": False,
            "formula_note": "未检索到规范中文属名，请人工补全中文属名后自动推导",
            "needs_manual_genus": True,
            "missing_dependency": None,
        }

    cn_initials, missing_dep = _extract_chinese_initials_checked(effective_cn)
    if missing_dep:
        return {
            "suggested_code": "",
            "genus_cn": effective_cn,
            "genus_latin": latin_word,
            "conflict": False,
            "formula_note": f"缺少 {missing_dep} 依赖，无法自动提取中文属名拼音首字母",
            "needs_manual_genus": False,
            "missing_dependency": missing_dep,
        }

    if len(cn_initials) < 2:
        return {
            "suggested_code": "",
            "genus_cn": effective_cn,
            "genus_latin": latin_word,
            "conflict": False,
            "formula_note": "未检索到规范中文属名（至少需要2个汉字），请人工补全中文属名后自动推导",
            "needs_manual_genus": True,
            "missing_dependency": None,
        }

    if not latin_word:
        return {
            "suggested_code": "",
            "genus_cn": effective_cn,
            "genus_latin": "",
            "conflict": False,
            "formula_note": "未检索到规范拉丁属名，请补全拉丁属名后自动推导",
            "needs_manual_genus": True,
            "missing_dependency": None,
        }

    latin_initial = latin_word[0].upper()
    candidate = f"{cn_initials[0]}{cn_initials[1]}{cat_char}{latin_initial}"
    existing = {c.upper() for c in (existing_codes or set())}
    conflict = candidate in existing
    return {
        "suggested_code": candidate,
        "genus_cn": effective_cn,
        "genus_latin": latin_word,
        "conflict": conflict,
        "formula_note": f"{cn_initials[0]}{cn_initials[1]}(中文首字母) + {cat_char} + {latin_initial}(拉丁首字母)",
        "needs_manual_genus": False,
        "missing_dependency": None,
    }


def resolve_species_to_genus(
    species_cn: str,
    species_latin: str,
    rules: Sequence[Dict[str, Any]],
    *,
    genus_resolver: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    sample_type: str = "Bacteria",
) -> Dict[str, Any]:
    """双路（词典解析属名 -> 拉丁属名优先 -> 中文属名关键词）将细菌/噬菌体种名映射至对应属码分表。"""
    cn_text = (species_cn or "").strip()
    latin_raw = (species_latin or "").strip()
    is_phage = (
        (sample_type or "").strip().lower() in {"phage", "bacteriophage", "p", "噬菌体"}
        or "噬菌体" in cn_text
        or "phage" in latin_raw.lower()
    )
    scoped_rules = [
        rule
        for rule in rules
        if (
            is_phage_genus_code(str(rule.get("genus_code") or ""))
            if is_phage
            else not is_phage_genus_code(str(rule.get("genus_code") or ""))
        )
    ]

    res_cn, res_latin = _invoke_genus_resolver(genus_resolver, cn_text, latin_raw)

    effective_latin = res_latin or _extract_latin_genus_word(latin_raw)
    latin_word = effective_latin.lower()
    existing_codes = {str(r.get("genus_code") or "").upper() for r in rules}

    if latin_word:
        for rule in scoped_rules:
            rule_latin = str(rule.get("genus_latin") or "").strip().lower()
            if rule_latin and rule_latin == latin_word:
                return {
                    "matched": True,
                    "genus_code": str(rule["genus_code"]),
                    "genus_cn": str(rule.get("genus_cn") or ""),
                    "genus_latin": str(rule.get("genus_latin") or ""),
                    "sheet_name": str(rule.get("sheet_name") or rule["genus_code"]),
                    "match_basis": "latin",
                    "suggested_rule": None,
                }

    cn_candidates: List[str] = []
    if res_cn:
        cn_candidates.append(res_cn)
    if cn_text and cn_text not in cn_candidates:
        cn_candidates.append(cn_text)

    if cn_candidates:
        sorted_rules = sorted(
            scoped_rules,
            key=lambda item: len(str(item.get("genus_cn") or "").rstrip("属")),
            reverse=True,
        )
        for cand_cn in cn_candidates:
            cand_stem = cand_cn.rstrip("属")
            for rule in sorted_rules:
                code = str(rule.get("genus_code") or "")
                if code == "ZJ":
                    continue
                cn_stem = str(rule.get("genus_cn") or "").strip().rstrip("属")
                if not cn_stem:
                    continue
                if cn_stem == cand_stem or cn_stem in cand_cn:
                    return {
                        "matched": True,
                        "genus_code": code,
                        "genus_cn": str(rule.get("genus_cn") or ""),
                        "genus_latin": str(rule.get("genus_latin") or ""),
                        "sheet_name": str(rule.get("sheet_name") or code),
                        "match_basis": "chinese",
                        "suggested_rule": None,
                    }

    # 仅当词典解析出规范中文属名，或输入本身明确以“属”结尾时才自动推导 4 位属码；
    # 严禁截完整物种中文名去凑前两个字。
    resolved_genus_cn = res_cn or (cn_text if cn_text.endswith("属") and len(cn_text) > 1 else "")
    suggested = suggest_genus_code(
        resolved_genus_cn,
        effective_latin,
        existing_codes=existing_codes,
        category="P" if is_phage else "B",
    )
    if is_phage:
        return {
            "matched": False,
            "genus_code": "",
            "genus_cn": resolved_genus_cn or "",
            "genus_latin": effective_latin,
            "sheet_name": "",
            "match_basis": "unmatched_phage",
            "category": "P",
            "suggested_rule": suggested,
        }
    return {
        "matched": False,
        "genus_code": "ZJ",
        "genus_cn": "杂菌",
        "genus_latin": effective_latin,
        "sheet_name": "杂菌",
        "match_basis": "fallback_zj",
        "category": "B",
        "suggested_rule": suggested,
    }


def _build_box_occupancy_from_records(
    genus_code: str,
    used_serials: set[int],
    explicit_occupied: Optional[Dict[int, set[int]]],
) -> Dict[int, set[int]]:
    """合并既有精确占孔或默认流水号推算孔位。"""
    occupied_by_box: Dict[int, set[int]] = {}
    if explicit_occupied:
        for b_idx, slots in explicit_occupied.items():
            occupied_by_box[b_idx] = set(slots)
        return occupied_by_box

    for serial in used_serials:
        std = serial_to_box_location(genus_code, serial)
        b_idx = box_code_to_index(std["box_code"])
        s_nums = {int(s) for s in std["tube_slots"] if str(s).isdigit()}
        occupied_by_box.setdefault(b_idx, set()).update(s_nums)
    return occupied_by_box


def _allocate_contiguous_slots(
    occupied_by_box: Dict[int, set[int]],
    tube_count: int,
    *,
    preferred_box: Optional[int] = None,
    preferred_start: Optional[int] = None,
) -> Tuple[int, int]:
    """按空缺优先且不跨盒拆管原则分配连续 tube_count 个孔位，并标记占用。"""
    count = normalize_tube_count(tube_count)
    if (
        preferred_box is not None
        and preferred_start is not None
        and preferred_start >= 1
        and preferred_start + count - 1 <= SLOTS_PER_BOX
    ):
        occ = occupied_by_box.setdefault(preferred_box, set())
        needed = range(preferred_start, preferred_start + count)
        if all(slot not in occ for slot in needed):
            occ.update(needed)
            return preferred_box, preferred_start

    max_box = max(occupied_by_box.keys(), default=0)
    for b_idx in range(0, max_box + 2):
        occ = occupied_by_box.setdefault(b_idx, set())
        limit = SLOTS_PER_BOX - count + 1
        for start in range(1, limit + 1):
            needed = range(start, start + count)
            if all(slot not in occ for slot in needed):
                occ.update(needed)
                return b_idx, start

    next_box = max_box + 2
    occupied_by_box.setdefault(next_box, set()).update(range(1, 1 + count))
    return next_box, 1


def _resolve_item_genus_and_type(
    raw_item: Dict[str, Any],
    *,
    resolved_rules: Sequence[Dict[str, Any]],
    rule_by_code: Mapping[str, Dict[str, Any]],
    genus_resolver: Optional[Callable[[str, str], Dict[str, Any]]],
) -> Tuple[str, str, bool, str, str, Dict[str, Any]]:
    species_cn = str(raw_item.get("species_cn") or raw_item.get("species") or "").strip()
    species_latin = str(raw_item.get("species_latin") or "").strip()
    explicit_genus = str(raw_item.get("genus_code") or "").strip().upper()
    raw_sample_type = str(raw_item.get("sample_type") or "").strip()
    is_phage_item = (
        raw_sample_type.lower() in {"phage", "bacteriophage", "噬菌体"}
        or (bool(explicit_genus) and is_phage_genus_code(explicit_genus))
        or "噬菌体" in species_cn
        or "phage" in species_latin.lower()
    )
    effective_sample_type = raw_sample_type or ("Phage" if is_phage_item else "Bacteria")
    if effective_sample_type.lower() in {"phage", "bacteriophage", "噬菌体"}:
        effective_sample_type = "Phage"

    resolution = resolve_species_to_genus(
        species_cn,
        species_latin,
        resolved_rules,
        genus_resolver=genus_resolver,
        sample_type=effective_sample_type,
    )

    if explicit_genus and explicit_genus in rule_by_code:
        chosen_rule = rule_by_code[explicit_genus]
        genus_code = explicit_genus
        sheet_name = str(chosen_rule.get("sheet_name") or genus_code)
        matched = genus_code != "ZJ" or bool(resolution["matched"])
        match_basis = "manual"
    elif explicit_genus and _GENUS_CODE_RE.match(explicit_genus):
        genus_code = explicit_genus
        sheet_name = str(raw_item.get("sheet_name") or ("杂菌" if explicit_genus == "ZJ" else explicit_genus))
        matched = explicit_genus != "ZJ"
        match_basis = "manual"
    else:
        genus_code = str(resolution["genus_code"])
        sheet_name = str(resolution["sheet_name"])
        matched = bool(resolution["matched"])
        match_basis = str(resolution["match_basis"])

    if is_phage_genus_code(genus_code):
        effective_sample_type = "Phage"

    return genus_code, sheet_name, matched, match_basis, effective_sample_type, resolution


def allocate_slots_gap_first(
    existing_serials_by_genus: Dict[str, set[int]],
    items: Sequence[Dict[str, Any]],
    *,
    rules: Optional[Sequence[Dict[str, Any]]] = None,
    row_locator_by_sheet: Optional[Dict[str, Dict[str, int]]] = None,
    default_date: Optional[str] = None,
    genus_resolver: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    existing_occupied_slots_by_genus: Optional[Dict[str, Dict[int, set[int]]]] = None,
    nonstandard_genera: Optional[set[str]] = None,
) -> List[Dict[str, Any]]:
    """
    按「优先填补中间空缺流水号与对应预铺孔位，无空缺再向后顺延」分配批量保藏槽位。
    支持每株自定义保种管数（1~12 管，默认 3 管）并自动跨盒不拆管顺延。
    """
    resolved_rules: List[Dict[str, Any]] = list(rules or [])
    if not resolved_rules:
        resolved_rules = [
            {"genus_code": c, "genus_cn": cn, "genus_latin": lat, "sheet_name": sh}
            for c, cn, lat, sh in (*BUILTIN_GENUS_RULES, *BUILTIN_PHAGE_GENUS_RULES)
        ]
    rule_by_code = {str(r["genus_code"]).upper(): r for r in resolved_rules}

    used_map: Dict[str, set[int]] = {
        k.upper(): set(v) for k, v in existing_serials_by_genus.items()
    }
    initial_max_map: Dict[str, int] = {
        k: (max(v) if v else 0) for k, v in used_map.items()
    }
    loc_map = row_locator_by_sheet or {}
    today_str = default_date or datetime.now().strftime("%Y-%m-%d")
    nonstd_set = {g.strip().upper() for g in (nonstandard_genera or set()) if g.strip()}

    pre_resolved = [
        _resolve_item_genus_and_type(
            dict(raw_item),
            resolved_rules=resolved_rules,
            rule_by_code=rule_by_code,
            genus_resolver=genus_resolver,
        )
        for raw_item in items
    ]
    genus_has_custom: Dict[str, bool] = {}
    for raw_item, resolved in zip(items, pre_resolved):
        g_code = resolved[0]
        if not g_code:
            continue
        t_cnt = normalize_tube_count(raw_item.get("tube_count"), DEFAULT_TUBE_COUNT)
        has_explicit_nonstd = bool(existing_occupied_slots_by_genus and g_code in existing_occupied_slots_by_genus)
        if t_cnt != DEFAULT_TUBE_COUNT or g_code in nonstd_set or has_explicit_nonstd:
            genus_has_custom[g_code] = True
        else:
            genus_has_custom.setdefault(g_code, False)

    occupied_cache: Dict[str, Dict[int, set[int]]] = {}
    for g_code, is_custom in genus_has_custom.items():
        if not is_custom:
            continue
        explicit_occ = existing_occupied_slots_by_genus.get(g_code) if existing_occupied_slots_by_genus else None
        occupied_cache[g_code] = _build_box_occupancy_from_records(
            g_code,
            used_map.get(g_code, set()),
            explicit_occ,
        )

    allocated: List[Dict[str, Any]] = []
    for idx, (raw_item, resolved) in enumerate(zip(items, pre_resolved)):
        genus_code, sheet_name, matched, match_basis, effective_sample_type, resolution = resolved
        species_cn = str(raw_item.get("species_cn") or raw_item.get("species") or "").strip()
        species_latin = str(raw_item.get("species_latin") or "").strip()
        tube_count = normalize_tube_count(raw_item.get("tube_count"), DEFAULT_TUBE_COUNT)
        use_custom_layout = genus_has_custom.get(genus_code, False)

        slot_info: Dict[str, Any]
        if genus_code:
            used = used_map.setdefault(genus_code, set())
            initial_max = initial_max_map.get(genus_code, 0)
            serial = 1
            while serial in used:
                serial += 1
            used.add(serial)

            std_slot_info = serial_to_box_location(genus_code, serial)
            if not use_custom_layout:
                slot_info = std_slot_info
            else:
                pref_box = box_code_to_index(std_slot_info["box_code"])
                pref_start = int(std_slot_info["tube_slots"][0])
                b_idx, s_slot = _allocate_contiguous_slots(
                    occupied_cache[genus_code],
                    tube_count,
                    preferred_box=pref_box,
                    preferred_start=pref_start if serial < initial_max else None,
                )
                box_pos = format_box_position(genus_code, b_idx, s_slot, tube_count)
                slot_info = {
                    "sample_code": f"{genus_code}{serial:04d}",
                    "genus_code": genus_code,
                    "serial_number": serial,
                    **box_pos,
                }
            is_gap_fill = serial < initial_max
            sheet_loc = loc_map.get(sheet_name) or {}
            pos_key = str(slot_info.get("position") or "")
            target_excel_row = sheet_loc.get(pos_key)
            if target_excel_row is None and not use_custom_layout:
                target_excel_row = 2 + serial
            elif target_excel_row is None:
                std_pos_key = str(std_slot_info.get("position") or "")
                target_excel_row = sheet_loc.get(std_pos_key) or (2 + serial)
        else:
            serial = 0
            slot_info = {
                "sample_code": "",
                "genus_code": "",
                "serial_number": 0,
                "box_code": "",
                "box_id": "",
                "slot_range": "",
                "tube_slots": [],
                "position": "",
            }
            is_gap_fill = False
            target_excel_row = 0

        sequence_text = str(raw_item.get("sequence") or "").strip()
        is_sequenced = str(raw_item.get("is_sequenced") or "").strip()
        storage_date = str(raw_item.get("storage_date") or today_str).strip()
        source_flag = str(raw_item.get("source_flag") or "-").strip() or "-"
        display_species = species_cn or species_latin or str(raw_item.get("name") or slot_info["sample_code"])
        country_val = str(raw_item.get("country") or "").strip()
        source_val = str(raw_item.get("source") or "").strip()
        host_val = str(raw_item.get("host") or "").strip()
        host_sample_val = str(raw_item.get("host_sample") or "").strip()
        original_code_val = str(raw_item.get("original_code") or raw_item.get("strain") or "").strip()
        raw_meta_obj = raw_item.get("metadata")
        raw_meta_dict = dict(raw_meta_obj) if isinstance(raw_meta_obj, dict) else {}
        is_phage_row = (
            effective_sample_type.lower() in {"phage", "bacteriophage", "噬菌体"}
            or is_phage_genus_code(genus_code)
        )
        optimal_host_val = _resolve_explicit_or_meta(raw_item, raw_meta_dict, "optimal_host_code", "optimalHostCode")
        initial_host_val = _resolve_explicit_or_meta(raw_item, raw_meta_dict, "initial_host_code", "initialHostCode")
        if is_phage_row:
            if not optimal_host_val and "optimal_host_code" not in raw_item:
                optimal_host_val = host_val
            host_val = optimal_host_val or host_val or initial_host_val
            if raw_meta_dict:
                if optimal_host_val:
                    raw_meta_dict["optimalHostCode"] = optimal_host_val
                elif "optimal_host_code" in raw_item:
                    raw_meta_dict.pop("optimalHostCode", None)
                if initial_host_val:
                    raw_meta_dict["initialHostCode"] = initial_host_val
                elif "initial_host_code" in raw_item:
                    raw_meta_dict.pop("initialHostCode", None)
        passage_cand = (
            raw_item.get("passage")
            or raw_item.get("passage_number")
            or raw_item.get("passageNumber")
            or raw_item.get("code_passage")
            or raw_meta_dict.get("passageNumber")
            or raw_meta_dict.get("passage")
        )
        passage_label, _ = normalize_passage_value(passage_cand)

        entry = dict(raw_item)
        if raw_meta_obj is not None and isinstance(raw_meta_obj, dict):
            entry["metadata"] = raw_meta_dict
        slot_tube_slots: List[str] = (
            list(slot_info["tube_slots"]) if isinstance(slot_info.get("tube_slots"), list) else []
        )
        entry.update(
            {
                "index": idx,
                "matched": matched,
                "match_basis": match_basis,
                "suggested_rule": resolution.get("suggested_rule"),
                "sample_type": effective_sample_type,
                "genus_code": genus_code,
                "sheet_name": sheet_name,
                "serial_number": serial,
                "sample_code": slot_info["sample_code"],
                "source_flag": source_flag,
                "box_code": slot_info["box_code"],
                "box_id": slot_info["box_id"],
                "slot_range": slot_info["slot_range"],
                "tube_slots": slot_tube_slots,
                "tube_count": len(slot_tube_slots) if genus_code else tube_count,
                "custom_tube_layout": use_custom_layout,
                "position": slot_info["position"],
                "is_gap_fill": is_gap_fill,
                "target_excel_row": target_excel_row,
                "species_cn": species_cn,
                "species_latin": species_latin,
                "species": display_species,
                "storage_date": storage_date,
                "country": country_val,
                "source": source_val,
                "host": host_val,
                "host_sample": host_sample_val,
                "original_code": original_code_val,
                "passage": passage_label,
                "is_verified": str(raw_item.get("is_verified") or ""),
                "is_sequenced": is_sequenced,
                "sequence": sequence_text,
            }
        )
        if is_phage_row:
            entry["optimal_host_code"] = optimal_host_val
            entry["initial_host_code"] = initial_host_val
        allocated.append(entry)
    return allocated


def _meta_val(item: Dict[str, Any], meta: Dict[str, Any], snake_key: str, camel_key: str) -> str:
    top = str(item.get(snake_key) or "").strip()
    if top:
        return top
    return str(meta.get(camel_key) or "").strip()


def _resolve_explicit_or_meta(
    item: Dict[str, Any],
    meta: Dict[str, Any],
    snake_key: str,
    camel_key: str,
) -> str:
    """顶层显式传入键（含空串）时以顶层为准，防止旧 metadata 反向覆盖用户最新修改。"""
    if snake_key in item and item.get(snake_key) is not None:
        return str(item.get(snake_key) or "").strip()
    return str(meta.get(camel_key) or "").strip()


_VALID_SOURCE_FLAGS = frozenset({"-", "B", "G", "P", "T"})
_SAMPLE_CODE_FMT_RE = re.compile(r"^([A-Z]{4}|ZJ)\d{4}$")
_POSITION_FMT_RE = re.compile(r"^([A-Z]{4}|ZJ)-[A-Z]{2,3}-(\d{2,3})~(\d{2,3})$")
_POSITION_SINGLE_FMT_RE = re.compile(r"^([A-Z]{4}|ZJ)-[A-Z]{2,3}-(\d{2,3})$")
_DATE_FMT_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
_STRICT_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_VALID_BOOL_CN_TEXTS = frozenset({"", "是", "否", "-"})

_FIELD_UPDATE_CANONICAL: Dict[str, str] = {
    "标识": "标识",
    "source_flag": "标识",
    "sourceFlag": "标识",
    "种名": "种名",
    "species": "种名",
    "species_cn": "种名",
    "speciesCn": "种名",
    "保存位置": "保存位置",
    "position": "保存位置",
    "入库时间": "入库时间",
    "storage_date": "入库时间",
    "storageDate": "入库时间",
    "collection_date": "入库时间",
    "collectionDate": "入库时间",
    "是否验证": "是否验证",
    "is_verified": "是否验证",
    "isVerified": "是否验证",
    "是否测序": "是否测序",
    "is_sequenced": "是否测序",
    "isSequenced": "是否测序",
    "是否为扩增宿主": "是否为扩增宿主",
    "is_amplification_host": "是否为扩增宿主",
    "isAmplificationHost": "是否为扩增宿主",
    "是否有解聚环": "是否有解聚环",
    "has_depolymerase_halo": "是否有解聚环",
    "hasDepolymeraseHalo": "是否有解聚环",
    "是否为基础方": "是否为基础方",
    "is_base_formula": "是否为基础方",
    "isBaseFormula": "是否为基础方",
}


def _validate_position_text(
    position: str,
    *,
    genus_code: str = "",
    label_prefix: str = "",
    tube_count: Optional[int] = None,
    allow_custom_layout: bool = False,
) -> List[str]:
    """校验保存位置格式、属码一致性与一株连续孔位约束。"""
    pos_upper = (position or "").strip().upper()
    clean_genus = (genus_code or "").strip().upper()
    prefix = f"{label_prefix}: " if label_prefix else ""

    pos_match = _POSITION_FMT_RE.match(pos_upper)
    single_match = _POSITION_SINGLE_FMT_RE.match(pos_upper) if not pos_match else None
    if pos_match:
        pos_genus, start_s, end_s = (
            pos_match.group(1),
            int(pos_match.group(2)),
            int(pos_match.group(3)),
        )
    elif single_match:
        pos_genus, start_s = single_match.group(1), int(single_match.group(2))
        end_s = start_s
    else:
        return [f"{prefix}保存位置格式非法 {pos_upper!r}（须如 HJBV-AA-01~03）"]

    errors: List[str] = []
    if clean_genus and pos_genus != clean_genus:
        errors.append(f"{prefix}保存位置属码 {pos_genus} 与属码 {clean_genus} 不一致")

    span = end_s - start_s + 1
    is_custom = allow_custom_layout or (tube_count is not None and tube_count != DEFAULT_TUBE_COUNT)
    if not is_custom:
        if single_match is not None or start_s < 1 or start_s > 97 or end_s - start_s != 2 or (start_s - 1) % 3 != 0:
            errors.append(
                f"{prefix}孔位 {pos_upper} 违反一株三管制（须为每盒 01~03 到 97~99 的连续 3 孔）"
            )
        return errors

    if start_s < 1 or end_s > SLOTS_PER_BOX or start_s > end_s or span > MAX_TUBE_COUNT:
        errors.append(f"{prefix}孔位 {pos_upper} 越界（单株须为同盒 01~100 内连续 1~{MAX_TUBE_COUNT} 孔）")
    elif tube_count is not None and span != tube_count:
        errors.append(f"{prefix}孔位 {pos_upper} 孔数 ({span}) 与设定管数 ({tube_count}) 不一致")
    return errors


def _validate_strict_iso_date(date_text: str) -> Optional[str]:
    """严格校验入库时间非空且满足 YYYY-MM-DD 合法日历日期。"""
    val = (date_text or "").strip()
    if not val:
        return "入库时间不能为空"
    m = _STRICT_ISO_DATE_RE.match(val)
    if not m:
        return f"入库时间格式非法 {val!r}（须为 YYYY-MM-DD）"
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1900 <= year <= 2100):
        return f"入库时间年份越界 {val!r}（须在 1900~2100 之间）"
    try:
        datetime(year, month, day)
    except ValueError:
        return f"入库时间日期无效 {val!r}（须为有效 YYYY-MM-DD）"
    return None


def validate_preservation_field_updates(
    updates: Dict[str, str],
    *,
    genus_code: str = "",
) -> Dict[str, Any]:
    """对单字段远端更新载荷中的受约束关键列执行实验室编码与格式规范校验。"""
    errors: List[str] = []
    clean_genus = (genus_code or "").strip().upper()
    for raw_k, raw_v in (updates or {}).items():
        clean_k = (raw_k or "").strip()
        canonical = _FIELD_UPDATE_CANONICAL.get(clean_k)
        if not canonical:
            continue
        val = "" if raw_v is None else raw_v.strip()
        if canonical == "标识":
            if val not in _VALID_SOURCE_FLAGS:
                errors.append(f"来源标识 {val!r} 非法，仅允许 -/B/G/P/T")
        elif canonical == "种名":
            if not val or val.startswith("示例"):
                errors.append("种名不能为空且不能以'示例'开头")
        elif canonical == "保存位置":
            errors.extend(_validate_position_text(val, genus_code=clean_genus))
        elif canonical == "入库时间":
            date_err = _validate_strict_iso_date(val)
            if date_err:
                errors.append(date_err)
        elif canonical in {"是否验证", "是否测序", "是否为扩增宿主", "是否有解聚环", "是否为基础方"}:
            if val not in _VALID_BOOL_CN_TEXTS:
                errors.append(f"{canonical} 取值 {val!r} 非法，仅允许 是/否/-")
    return {"ok": len(errors) == 0, "errors": errors}


def validate_preservation_row_format(
    item: Dict[str, Any],
    headers: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """依据实验室菌株编码与冻存排布规范校验单条待写入数据的格式合法性。"""
    errors: List[str] = []
    warnings: List[str] = []
    raw_meta = item.get("metadata")
    meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}

    genus_code = str(item.get("genus_code") or "").strip().upper()
    sample_code = str(item.get("sample_code") or "").strip().upper()
    source_flag = str(item.get("source_flag") or "-").strip() or "-"
    species_val = str(
        item.get("species_cn") or item.get("species") or item.get("species_latin") or ""
    ).strip()
    position = str(item.get("position") or "").strip().upper()
    storage_date = str(item.get("storage_date") or "").strip()
    original_code = str(
        item.get("original_code") or item.get("strain") or meta.get("originalCode") or ""
    ).strip()

    code_match = _SAMPLE_CODE_FMT_RE.match(sample_code)
    if not code_match:
        errors.append(f"菌株编号格式非法: {sample_code!r}（须为 <4位属码或ZJ><4位数字>，如 HJBV0127）")
    elif genus_code and code_match.group(1) != genus_code:
        errors.append(f"菌株编号前缀 {code_match.group(1)} 与所属属码 {genus_code} 不一致")

    if source_flag not in _VALID_SOURCE_FLAGS:
        errors.append(f"来源标识 {source_flag!r} 非法，仅允许 -/B/G/P/T")
    elif source_flag != "-" and not original_code:
        warnings.append(f"{sample_code}: 来源标识为 {source_flag}，建议补充「原编号（其他来源需填）」")

    if not species_val or species_val.startswith("示例"):
        errors.append(f"{sample_code or '(空)'}: 必须提供有效种名（且不能以'示例'开头）")

    raw_tube_count = item.get("tube_count") if item.get("tube_count") not in (None, "") else meta.get("tubeCount")
    explicit_tube_count: Optional[int] = None
    if raw_tube_count not in (None, ""):
        explicit_tube_count = normalize_tube_count(raw_tube_count)
    allow_custom_layout = bool(item.get("custom_tube_layout")) or (
        explicit_tube_count is not None and explicit_tube_count != DEFAULT_TUBE_COUNT
    )
    errors.extend(
        _validate_position_text(
            position,
            genus_code=genus_code,
            label_prefix=sample_code or "(空)",
            tube_count=explicit_tube_count,
            allow_custom_layout=allow_custom_layout,
        )
    )

    if not storage_date:
        errors.append(f"{sample_code or '(空)'}: 入库时间不能为空")
    else:
        dm = _DATE_FMT_RE.match(storage_date)
        if not dm or not (1900 <= int(dm.group(1)) <= 2100 and 1 <= int(dm.group(2)) <= 12 and 1 <= int(dm.group(3)) <= 31):
            errors.append(f"{sample_code or '(空)'}: 入库时间格式非法 {storage_date!r}（须为 YYYY-MM-DD）")

    for label, snake_k, camel_k in (
        ("是否验证", "is_verified", "isVerified"),
        ("是否测序", "is_sequenced", "isSequenced"),
        ("是否为扩增宿主", "is_amplification_host", "isAmplificationHost"),
        ("是否有解聚环", "has_depolymerase_halo", "hasDepolymeraseHalo"),
        ("是否为基础方", "is_base_formula", "isBaseFormula"),
    ):
        flag_val = _meta_val(item, meta, snake_k, camel_k)
        if flag_val not in _VALID_BOOL_CN_TEXTS:
            errors.append(f"{sample_code}: {label} 取值 {flag_val!r} 非法，仅允许 是/否/-")

    row_values = build_standard_row_values(item, headers)
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "row_values": row_values,
    }


def validate_preservation_items_format(
    items: Sequence[Dict[str, Any]],
    headers: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """批量校验待写入远程表格的菌株保藏条目是否符合实验室编码与表头规范。"""
    all_errors: List[str] = []
    all_warnings: List[str] = []
    for item in items:
        res = validate_preservation_row_format(item, headers=headers)
        all_errors.extend(res["errors"])
        all_warnings.extend(res["warnings"])
    return {"ok": len(all_errors) == 0, "errors": all_errors, "warnings": all_warnings}


_REQUIRED_PRESERVATION_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("original_code", "原编号"),
    ("country", "采集地区"),
    ("source", "分离来源"),
    ("host", "宿主样本"),
)


def validate_preservation_required_fields(
    items: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """校验批量保藏提交的必填业务字段（含传代代数：细菌 5 项 / 噬菌体 4 项）。"""
    errors: List[str] = []
    for idx, item in enumerate(items, start=1):
        raw_meta = item.get("metadata")
        meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        label = str(item.get("sample_code") or "").strip().upper() or f"第 {idx} 行"
        genus_code = str(item.get("genus_code") or "").strip().upper()
        raw_sample_type = str(item.get("sample_type") or "").strip().lower()
        is_phage = raw_sample_type in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(genus_code)

        missing_labels: List[str] = []
        if is_phage:
            orig_val = (
                item.get("original_code")
                or item.get("phage_original_code")
                or item.get("strain")
                or meta.get("phageOriginalCode")
                or meta.get("originalCode")
                or ""
            )
            if not str(orig_val).strip():
                missing_labels.append("噬菌体原编号")

            origin_val = (
                item.get("country")
                or item.get("source")
                or meta.get("rawOrigin")
                or ""
            )
            if not str(origin_val).strip():
                missing_labels.append("毒株来源")

            host_val = (
                item.get("optimal_host_code")
                or item.get("initial_host_code")
                or item.get("host")
                or meta.get("optimalHostCode")
                or meta.get("initialHostCode")
                or meta.get("hostStrain")
                or ""
            )
            if not str(host_val).strip():
                missing_labels.append("宿主菌编号")
        else:
            for key, cn_label in _REQUIRED_PRESERVATION_FIELDS:
                if key == "original_code":
                    raw_val = (
                        item.get("original_code")
                        or item.get("strain")
                        or meta.get("originalCode")
                        or ""
                    )
                else:
                    raw_val = item.get(key) or ""
                if not str(raw_val).strip():
                    missing_labels.append(cn_label)

        passage_cand = (
            item.get("passage")
            or item.get("passage_number")
            or item.get("passageNumber")
            or item.get("code_passage")
            or item.get("codePassage")
            or meta.get("passageNumber")
            or meta.get("passage")
        )
        passage_label, _ = normalize_passage_value(passage_cand)
        if not passage_label:
            missing_labels.append("传代代数")

        if missing_labels:
            errors.append(f"{label}: 请填写必填项（{'、'.join(missing_labels)}）")
    return {"ok": len(errors) == 0, "errors": errors}


def build_standard_row_values(
    item: Dict[str, Any],
    headers: Optional[Sequence[str]] = None,
) -> List[str]:
    """将保藏明细转换为标准 19 列（或含可选第 20 列）行列表。"""
    species_val = str(item.get("species_cn") or item.get("species") or item.get("species_latin") or "").strip()
    raw_meta = item.get("metadata")
    meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    is_seq = _meta_val(item, meta, "is_sequenced", "isSequenced")

    country_val = str(item.get("country") or "").strip()
    source_val = str(item.get("source") or "").strip()
    host_val = str(item.get("host") or "").strip()
    host_sample_val = str(item.get("host_sample") or meta.get("hostSample") or "").strip()
    raw_origin = str(meta.get("rawOrigin") or "").strip()
    source_channel = str(meta.get("sourceChannel") or "").strip()
    original_code_val = str(
        item.get("original_code") or item.get("strain") or meta.get("originalCode") or ""
    ).strip()

    if country_val:
        if raw_origin and country_val in raw_origin:
            origin_col = raw_origin
        elif source_channel and source_channel != country_val and source_channel not in country_val:
            origin_col = f"{country_val} / {source_channel}"
        else:
            origin_col = country_val
    elif raw_origin:
        origin_col = raw_origin
    else:
        origin_col = source_channel or source_val

    if country_val and source_val:
        if country_val in source_val:
            phage_origin_col = source_val
        elif source_val in country_val:
            phage_origin_col = country_val
        else:
            phage_origin_col = f"{country_val} / {source_val}"
    elif raw_origin:
        phage_origin_col = raw_origin
    else:
        phage_origin_col = origin_col

    host_col = host_val or host_sample_val or (
        source_val if source_val and source_val != country_val else ""
    )

    phage_original_val = _meta_val(item, meta, "phage_original_code", "phageOriginalCode") or original_code_val
    optimal_host_explicit = _resolve_explicit_or_meta(item, meta, "optimal_host_code", "optimalHostCode")
    initial_host_explicit = _resolve_explicit_or_meta(item, meta, "initial_host_code", "initialHostCode")
    is_phage_item = (
        str(item.get("sample_type") or "").strip().lower() in {"phage", "bacteriophage", "噬菌体"}
        or is_phage_genus_code(str(item.get("genus_code") or item.get("sample_code") or "")[:4])
    )
    if is_phage_item:
        optimal_host_val = optimal_host_explicit or host_val
        initial_host_val = initial_host_explicit or optimal_host_val or host_sample_val
        host_col = optimal_host_val or initial_host_val or host_col
    else:
        initial_host_val = initial_host_explicit or host_col
        optimal_host_val = optimal_host_explicit or host_col
    growth_temp_val = _meta_val(item, meta, "growth_temp", "growthTemp")
    max_titer_val = _meta_val(item, meta, "max_titer", "maxTiter")
    storage_titer_val = _meta_val(item, meta, "storage_titer", "storageTiter") or _meta_val(item, meta, "titer", "titer")
    optimal_medium_val = _meta_val(item, meta, "optimal_medium", "optimalMedium")
    lifestyle_val = _meta_val(item, meta, "lifestyle", "lifestyle")

    core_map: Dict[str, str] = {
        "编号": str(item.get("sample_code") or "").strip(),
        "标识": str(item.get("source_flag") or "-").strip() or "-",
        "种名": species_val,
        "保存位置": str(item.get("position") or "").strip(),
        "入库时间": str(item.get("storage_date") or "").strip(),
        "菌株来源": origin_col,
        "毒株来源": phage_origin_col,
        "宿主样本": host_col,
        "噬菌体原始编号": phage_original_val,
        "初始宿主菌编号": initial_host_val,
        "最适宿主菌编号": optimal_host_val,
        "毒力基因": _meta_val(item, meta, "virulence_genes", "virulenceGenes"),
        "最适培养温度": growth_temp_val,
        "最适扩增温度": growth_temp_val,
        "最高扩增效价": max_titer_val,
        "入库效价": storage_titer_val,
        "最适培养基条件": optimal_medium_val,
        "生活习性": lifestyle_val,
        "选择性平板1菌落特征": _meta_val(item, meta, "selective_plate1", "selectivePlate1"),
        "选择性平板2菌落特征": _meta_val(item, meta, "selective_plate2", "selectivePlate2"),
        "氧化酶实验": _meta_val(item, meta, "oxidase_test", "oxidaseTest"),
        "触媒实验": _meta_val(item, meta, "catalase_test", "catalaseTest"),
        "是否验证": _meta_val(item, meta, "is_verified", "isVerified"),
        "是否测序": is_seq,
        "是否为扩增宿主": _meta_val(item, meta, "is_amplification_host", "isAmplificationHost"),
        "是否有解聚环": _meta_val(item, meta, "has_depolymerase_halo", "hasDepolymeraseHalo"),
        "是否为基础方": _meta_val(item, meta, "is_base_formula", "isBaseFormula"),
        "原编号（其他来源需填）": original_code_val,
        "能否被裂解": _meta_val(item, meta, "can_be_lysed", "canBeLysed"),
        "裂解phage编号": _meta_val(item, meta, "lytic_phage_ids", "lyticPhageIds"),
    }
    default_headers = STANDARD_PHAGE_PRESERVATION_HEADERS if is_phage_item else STANDARD_PRESERVATION_HEADERS
    target_headers = list(headers or default_headers)
    out: List[str] = []
    for hdr in target_headers:
        clean_h = hdr.strip()
        if clean_h in core_map:
            out.append(core_map[clean_h])
        elif "产品裂解测试" in clean_h:
            out.append(_meta_val(item, meta, "commercial_product_lysis_test", "commercialProductLysisTest"))
        else:
            out.append("")
    return out


def build_tsv_by_sheet(items: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    """按目标分表名称分组生成可直接 Ctrl+V 粘贴到在线表格的标准 19 列 TSV。"""
    grouped: Dict[str, List[str]] = {}
    for item in items:
        sheet = str(item.get("sheet_name") or item.get("genus_code") or "杂菌").strip()
        row_vals = [v.replace("\t", " ").replace("\n", " ") for v in build_standard_row_values(item)]
        grouped.setdefault(sheet, []).append("\t".join(row_vals))
    return {sheet: "\n".join(lines) for sheet, lines in grouped.items()}


class LabelPrinterAdapter(ABC):
    """预留菌株冻存管标签打印适配器抽象协议（后续由独立打印项目实现接入）。"""

    @abstractmethod
    def enqueue_print_job(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """接收标准 3 管打印任务载荷并返回回执。"""


class NoopLabelPrinterAdapter(LabelPrinterAdapter):
    """当前阶段默认空实现：仅返回 pending 状态与完整打印载荷供后续对接。"""

    def enqueue_print_job(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        jobs = payload.get("jobs") or []
        return {
            "ok": True,
            "adapter": "noop_reserved",
            "print_status": "pending",
            "job_count": len(jobs),
            "message": "标签打印接口已预留，当前暂不驱动硬件打印；已生成标准打印载荷。",
        }


def build_label_print_payload(
    batch: Dict[str, Any],
    items: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """构建标准一株三管标签打印载荷 JSON（供后续外部打印服务直接消费）。"""
    jobs: List[Dict[str, Any]] = []
    for item in items:
        raw_meta = item.get("metadata")
        meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        genus_code = str(item.get("genus_code") or "").strip().upper()
        raw_type = str(item.get("sample_type") or "").strip()
        is_phage = raw_type.lower() in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(genus_code)
        sample_type = "Phage" if is_phage else (raw_type or "Bacteria")

        raw_tube_slots = item.get("tube_slots")
        if isinstance(raw_tube_slots, list) and len(raw_tube_slots) > 0:
            tube_slots = [str(s).strip() for s in raw_tube_slots if str(s).strip()]
        else:
            tube_slots = parse_tube_slot_labels(item.get("position"), meta)
        if not tube_slots:
            req_cnt = normalize_tube_count(item.get("tube_count") or meta.get("tubeCount"), DEFAULT_TUBE_COUNT)
            slot_info = serial_to_box_location(genus_code, int(item["serial_number"]), tube_count=req_cnt)
            tube_slots = slot_info["tube_slots"]

        phage_orig = _meta_val(item, meta, "phage_original_code", "phageOriginalCode")
        initial_host = _meta_val(item, meta, "initial_host_code", "initialHostCode")
        optimal_host = _meta_val(item, meta, "optimal_host_code", "optimalHostCode")
        max_titer = _meta_val(item, meta, "max_titer", "maxTiter")
        storage_titer = _meta_val(item, meta, "storage_titer", "storageTiter") or _meta_val(item, meta, "titer", "titer")
        lifestyle = _meta_val(item, meta, "lifestyle", "lifestyle")
        storage_medium = _meta_val(item, meta, "storage_medium", "storageMedium")
        optimal_medium = _meta_val(item, meta, "optimal_medium", "optimalMedium")
        halo = _meta_val(item, meta, "has_depolymerase_halo", "hasDepolymeraseHalo")
        base_formula = _meta_val(item, meta, "is_base_formula", "isBaseFormula")
        raw_passage, _ = normalize_passage_value(
            _meta_val(item, meta, "passage", "passage")
            or _meta_val(item, meta, "passage_number", "passageNumber")
            or _meta_val(item, meta, "code_passage", "codePassage")
        )
        host_val = str(item.get("host") or optimal_host or initial_host or "").strip()

        jobs.append(
            {
                "item_id": item.get("id"),
                "sample_code": item.get("sample_code"),
                "sample_type": sample_type,
                "source_flag": item.get("source_flag") or "-",
                "species_cn": item.get("species_cn") or "",
                "species_latin": item.get("species_latin") or "",
                "box_id": item.get("box_id"),
                "position": item.get("position"),
                "tube_slots": tube_slots,
                "tube_count": len(tube_slots),
                "storage_date": item.get("storage_date") or "",
                "original_code": item.get("original_code") or phage_orig or "",
                "passage": raw_passage,
                "host": host_val,
                "phage_original_code": phage_orig,
                "initial_host_code": initial_host,
                "optimal_host_code": optimal_host,
                "max_titer": max_titer,
                "storage_titer": storage_titer,
                "lifestyle": lifestyle,
                "storage_medium": storage_medium,
                "optimal_medium": optimal_medium,
                "has_depolymerase_halo": halo,
                "is_base_formula": base_formula,
            }
        )
    return {
        "schema_version": "biobank.label_print.v1",
        "batch_id": batch.get("id"),
        "source_module": batch.get("source_module"),
        "created_at": batch.get("created_at"),
        "print_status": batch.get("print_status") or "pending",
        "jobs": jobs,
    }
