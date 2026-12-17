# -*- coding: utf-8 -*-
"""
宿主防御系统 vs 噬菌体抗防御系统家族归一化与对抗评分引擎 (`defense_compatibility`):
- 将 DefenseFinder / dbAPIS / Acranker / PhageScope 原始命中归类至标准免疫防御家族；
- 计算噬菌体携带的抗防御逃逸因子能否精准/泛化抵消宿主防御系统；
- 贯彻「吸附优先、防御门控」原则：仅输出有界修正项与可核查证据标签，绝不凭空制造无受体支持的阳性预测。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

# 宿主防御系统标准家族匹配规则（有序，从特异到泛化）
_HOST_DEFENSE_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("CRISPR-Cas", re.compile(r"(?:crispr|cas\d+[a-z]?|cas[a-z]\b|csm\d|cmr\d|cse\d|csy\d|cpf1)", re.I)),
    ("RM", re.compile(r"(?:\brm[_ -]|restriction|methyltransferase|hsd[rms]\b|mrr\b|mcr[abc]\b|type[_ -]?(?:i|ii|iii|iv)[_ -]rm)", re.I)),
    ("CBASS", re.compile(r"(?:cbass|cd-ntase|cgas|cap[2345v]\b|hor[ma])", re.I)),
    ("Thoeris", re.compile(r"(?:thoeris|ths[ab]\b)", re.I)),
    ("Gabija", re.compile(r"(?:gabija|gaj[ab]\b)", re.I)),
    ("Pycsar", re.compile(r"(?:pycsar|pyc[ct]\b)", re.I)),
    ("Retron", re.compile(r"(?:retron|\brt[_ -])", re.I)),
    ("BREX", re.compile(r"(?:brex|brx[a-z]\b|pgl[xyz]\b)", re.I)),
    ("DISARM", re.compile(r"(?:disarm|drm[a-e]\b)", re.I)),
    ("Wadjet", re.compile(r"(?:wadjet|jet[a-d]\b)", re.I)),
    ("Abi", re.compile(r"(?:\babi[a-z0-9]?\b|abortive[_ -]?infection)", re.I)),
    ("TA", re.compile(r"(?:toxin[-_ ]?antitoxin|\bmaz[ef]\b|\btox[in]\b|\bhok\b|\bsok\b|\brel[be]\b|\bvap[bc]\b)", re.I)),
    ("Zorya", re.compile(r"(?:zorya|zor[a-e]\b)", re.I)),
    ("Hachiman", re.compile(r"(?:hachiman|ham[ab]\b)", re.I)),
    ("Lamassu", re.compile(r"(?:lamassu|lmu[abc]\b)", re.I)),
    ("Druantia", re.compile(r"(?:druantia|dru[a-e]\b)", re.I)),
    ("Shedu", re.compile(r"(?:shedu|sdu[ab]\b)", re.I)),
)

# 噬菌体抗防御因子 -> 目标抵消防御家族映射规则（兼容下划线/连字符后缀，如 Ocr_T7 / ArdA_1 / Acb1_like）
_ANTI_DEFENSE_RULES: Tuple[Tuple[str, str, re.Pattern[str]], ...] = (
    ("Anti-CRISPR", "CRISPR-Cas", re.compile(r"(?:(?<![a-z0-9])acr[ivx0-9a-z-]*|anti[-_ ]?crispr|(?<![a-z0-9])aca\d+)", re.I)),
    ("Anti-RM", "RM", re.compile(r"(?:(?<![a-z0-9])ocr(?![a-z0-9])|(?<![a-z0-9])ard[ab](?![a-z0-9])|(?<![a-z0-9])dar[ab](?![a-z0-9])|(?<![a-z0-9])dam(?![a-z0-9])|anti[-_ ]?rm|anti[-_ ]?restriction|(?<![a-z0-9])klc[ab](?![a-z0-9])|(?<![a-z0-9])ral(?![a-z0-9]))", re.I)),
    ("Anti-CBASS", "CBASS", re.compile(r"(?:(?<![a-z0-9])acb\d+(?![a-z0-9])|anti[-_ ]?cbass|ntase[_ -]?inhibitor)", re.I)),
    ("Anti-Thoeris", "Thoeris", re.compile(r"(?:(?<![a-z0-9])tad\d+(?![a-z0-9])|anti[-_ ]?thoeris)", re.I)),
    ("Anti-Pycsar", "Pycsar", re.compile(r"(?:(?<![a-z0-9])apyc\d+(?![a-z0-9])|anti[-_ ]?pycsar)", re.I)),
    ("Anti-Gabija", "Gabija", re.compile(r"(?:(?<![a-z0-9])gad\d+(?![a-z0-9])|anti[-_ ]?gabija)", re.I)),
    ("Anti-Retron", "Retron", re.compile(r"(?:(?<![a-z0-9])rat\d+(?![a-z0-9])|anti[-_ ]?retron)", re.I)),
    ("Anti-TA", "TA", re.compile(r"(?:(?<![a-z0-9])dmd(?![a-z0-9])|anti[-_ ]?toxin|anti[-_ ]?ta)", re.I)),
)

_SUBTYPE_RE = re.compile(r"(?:type[_ -]?|acr)(vi|iv|v|iii|ii|i)(?:[_ -]?([a-f]))?", re.I)

# 有界修正系数（单套未抵消防御 -7%，封顶 -28%；单套抵消回补 +5%，封顶 +10%；温和噬菌体 -8%）
DEFENSE_PENALTY_PER_SYSTEM = 0.07
MAX_DEFENSE_PENALTY = 0.28
ANTI_DEFENSE_BONUS_PER_MATCH = 0.05
MAX_ANTI_DEFENSE_BONUS = 0.10
TEMPERATE_LIFESTYLE_PENALTY = 0.08


def _extract_subtype(raw_name: str) -> str:
    match = _SUBTYPE_RE.search(raw_name or "")
    if not match:
        return ""
    roman = match.group(1).upper()
    letter = (match.group(2) or "").upper()
    return f"Type-{roman}{letter}" if letter else f"Type-{roman}"


def normalize_defense_family(raw_name: str) -> Dict[str, str]:
    """将原始宿主防御 HMM 名称归类至标准免疫家族与可选亚型。"""
    text = str(raw_name or "").strip()
    subtype = _extract_subtype(text)
    for family, pattern in _HOST_DEFENSE_RULES:
        if pattern.search(text):
            return {"family": family, "subtype": subtype, "raw_name": text}
    # 兜底取前缀主词，避免丢失新型 DefenseFinder 命名
    prefix = re.split(r"[_:\-\s]+", text)[0] if text else "Unknown"
    return {"family": prefix or "Unknown", "subtype": subtype, "raw_name": text}


def normalize_anti_defense_factor(raw_name: str) -> Dict[str, str]:
    """将噬菌体抗防御基因/HMM 名称归类，并映射其对抗的宿主防御家族。"""
    text = str(raw_name or "").strip()
    subtype = _extract_subtype(text)
    for label, target_family, pattern in _ANTI_DEFENSE_RULES:
        if pattern.search(text):
            return {
                "label": label,
                "target_family": target_family,
                "subtype": subtype,
                "raw_name": text,
            }
    return {
        "label": "Anti-Defense",
        "target_family": "Other",
        "subtype": subtype,
        "raw_name": text,
    }


def _collect_host_defense_families(
    host_defenses: Sequence[Mapping[str, Any]],
) -> Dict[str, Set[str]]:
    """按防御家族聚合宿主携带的所有防御亚型集合。"""
    by_family: Dict[str, Set[str]] = {}
    for item in host_defenses:
        fam = str(item.get("family") or "").strip()
        sub = str(item.get("subtype") or "").strip()
        if not fam:
            raw = str(item.get("hmm_name") or item.get("name") or item.get("raw_name") or "").strip()
            if not raw:
                continue
            parsed = normalize_defense_family(raw)
            fam = parsed["family"]
            sub = parsed["subtype"]
        if fam and fam != "Unknown":
            by_family.setdefault(fam, set())
            if sub:
                by_family[fam].add(sub)
    return by_family


def _collect_phage_anti_defenses(
    phage_anti_defenses: Sequence[Mapping[str, Any]],
) -> Dict[str, List[Dict[str, str]]]:
    """按目标防御家族聚合噬菌体抗防御因子。"""
    by_target: Dict[str, List[Dict[str, str]]] = {}
    for item in phage_anti_defenses:
        target = str(item.get("target_family") or "").strip()
        raw = str(item.get("raw_name") or item.get("hmm_name") or item.get("target_id") or "").strip()
        if not target or target == "Other":
            if not raw:
                continue
            parsed = normalize_anti_defense_factor(raw)
            target = parsed["target_family"]
            entry = parsed
        else:
            entry = {
                "label": str(item.get("label") or "Anti-Defense"),
                "target_family": target,
                "subtype": str(item.get("subtype") or ""),
                "raw_name": raw,
            }
        if target and target != "Other":
            by_target.setdefault(target, []).append(entry)
    return by_target


def _is_temperate_lifestyle(lifestyle: Optional[str]) -> bool:
    low = str(lifestyle or "").strip().lower()
    return any(tok in low for tok in ("temperate", "lysogen", "温和", "溶原"))


def evaluate_defense_compatibility(
    *,
    host_defenses: Sequence[Mapping[str, Any]],
    phage_anti_defenses: Sequence[Mapping[str, Any]],
    phage_lifestyle: Optional[str] = None,
    host_defense_scanned: bool = False,
) -> Dict[str, Any]:
    """
    评估噬菌体与宿主在细胞内免疫防御层面的对抗兼容性。

    返回有界修正 `net_modifier`（供吸附/表型基础概率修正，绝不脱离受体匹配单独产阳）及明晰中文证据。
    """
    host_fam_map = _collect_host_defense_families(host_defenses)
    anti_map = _collect_phage_anti_defenses(phage_anti_defenses)
    is_temperate = _is_temperate_lifestyle(phage_lifestyle)

    countered: List[str] = []
    uncountered: List[str] = []
    matched_anti_names: List[str] = []

    if host_defense_scanned or host_fam_map:
        effective_scanned = True
        for fam in sorted(host_fam_map.keys()):
            anti_list = anti_map.get(fam, [])
            if anti_list:
                countered.append(fam)
                first_name = anti_list[0].get("raw_name") or anti_list[0].get("label") or fam
                matched_anti_names.append(f"{first_name}→{fam}")
            else:
                uncountered.append(fam)
    else:
        effective_scanned = False

    defense_penalty = min(MAX_DEFENSE_PENALTY, DEFENSE_PENALTY_PER_SYSTEM * len(uncountered))
    anti_bonus = min(MAX_ANTI_DEFENSE_BONUS, ANTI_DEFENSE_BONUS_PER_MATCH * len(countered))
    lifestyle_penalty = TEMPERATE_LIFESTYLE_PENALTY if is_temperate else 0.0
    net_modifier = round(anti_bonus - defense_penalty - lifestyle_penalty, 4)

    evidence_tags: List[str] = []
    if countered:
        evidence_tags.append(f"已抵消防御：{'、'.join(countered)}")
    if uncountered:
        preview = "、".join(uncountered[:4])
        suffix = f" 等{len(uncountered)}套" if len(uncountered) > 4 else ""
        evidence_tags.append(f"宿主含未抵消防御：{preview}{suffix}")
    elif effective_scanned and not countered:
        evidence_tags.append("宿主未检出已知防御系统")
    if is_temperate:
        evidence_tags.append("注释为温和型噬菌体（溶原风险）")

    return {
        "host_defense_scanned": effective_scanned,
        "host_defense_families": sorted(host_fam_map.keys()),
        "phage_anti_defense_families": sorted(anti_map.keys()),
        "countered_defenses": countered,
        "uncountered_defenses": uncountered,
        "matched_anti_details": matched_anti_names,
        "is_temperate": is_temperate,
        "defense_penalty": round(defense_penalty, 4),
        "anti_defense_bonus": round(anti_bonus, 4),
        "lifestyle_penalty": round(lifestyle_penalty, 4),
        "net_modifier": net_modifier,
        "evidence_tags": evidence_tags,
    }
