# -*- coding: utf-8 -*-
"""
统一噬菌体生活史（溶原 / 烈性 / 疑似 / 未知）与治疗生物安全分类器

设计原则（三层证据分级 + 四途径融合）：
1. 单一可信源：供泛基因组比较分析 (Pan-Genomics) 与噬菌体结构预测 (Phage Structure) 共同调用。
2. 三层证据分级：
   - Tier 1 (core)：强溶原核心催化基因（完整经典整合酶/位点特异性重组酶、MuA/MuB/DDE 转座酶、TelN 端粒酶、ParA+ParB/质粒维持配对、多阻遏开关/阻遏+切除协同）。满足即判 Temperate。
   - Tier 2 (suspect / fragment)：疑似溶原核心或残片（孤立完整转座蛋白如 DNA transposition protein、孤立溶原阻遏开关 CI/CII/CIII/Arc/Cro/Imm、孤立 ParA/质粒维持、>=220 aa 未分型重组酶、截短整合酶/转座酶残片）。触发 Uncertain 提醒复核。
   - Tier 3 (auxiliary)：仅作协同加权、绝不单独把烈性株打为 Uncertain 的辅助基因：
     * 孤立 ParB-like partition protein（PHROG #1033，常见于烈性基因组 DNA 代谢）
     * 孤立 anti-repressor Ant（PHROG #63）
     * 孤立小型 excisionase / Xis / RDF（PHROG #66 等）
     * < 220 aa 短裸未分型 recombinase（如 PHROG #10357，130 aa）
     同时显式屏蔽 T5 Cor/SieA/SieB 超感染排除蛋白及尾丝相变 DNA invertase，避免误杀严格烈性对照株。
3. 联合生物安全门控：
   - 仅当生活史为明确 Lytic 且 AMR=0、VF=0 时才判定为治疗安全 (is_safe_for_therapy=True, safety_status="safe")。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple, TypedDict

LifestyleCode = Literal["Lytic", "Temperate", "Uncertain", "Unknown"]
SafetyStatus = Literal["safe", "caution", "risk"]

# 通用占位词：仅当字段完全属于未知占位时忽略，不参与匹配
_PLACEHOLDER_PRODUCTS = frozenset({
    "",
    "-",
    "na",
    "n/a",
    "none",
    "unknown",
    "unknown function",
    "hypothetical protein",
    "uncharacterized protein",
    "conserved hypothetical protein",
})

# 截短或假基因语义词
_TRUNCATED_TEXT_RE = re.compile(
    r"\b(?:fragment|partial|truncated|pseudogene|remnant|incomplete|n-?terminal\s+fragment|c-?terminal\s+fragment)\b",
    re.I,
)

# 非溶原性的烈性重组/DNA 修复/核酸酶排除规则（必须优先隔离）
_LYTIC_RECOMBINASE_EXCLUDE_RE = re.compile(
    r"\b(?:"
    r"exonuclease|endonuclease|nuclease|helicase|polymerase|primase|"
    r"holliday\s+junction|crossover\s+junction|branch\s+migration|"
    r"homologous\s+recombination|double[- ]strand\s+break\s+repair|"
    r"single[- ]strand(?:ed)?\s+(?:dna\s+)?annealing|ssap|"
    r"dna\s+(?:repair|replication)|"
    r"recombination\s+(?:mediator|repair|nuclease|endonuclease|exonuclease|helicase|protein\s+u)|"
    r"rusa|ruvc|rec[abcdefgortu]|uvs[xy]|rad5[12]|red[- ]?(?:alpha|beta)|exo|bet|erf|sak4?|"
    r"yqaj(?:[- ]like)?|recombinase\s+a"
    r")\b",
    re.I,
)

# 抗整合酶/负调控描述排除（避免将抑制词当成整合酶）
_ANTI_INTEGRASE_RE = re.compile(
    r"\b(?:anti[- ]?integrase|integrase\s+(?:inhibitor|regulator))\b",
    re.I,
)

# 途径 1：经典整合酶与位点特异性重组酶（不含尾丝相变 DNA invertase）
_INTEGRASE_CORE_RE = re.compile(
    r"\b(?:"
    r"(?:tyrosine[- ]type\s+|serine[- ]type\s+|phage\s+|prophage\s+|putative\s+)?integrase|"
    r"site[- ]specific\s+(?:tyrosine\s+|serine\s+)?recombinase|"
    r"(?:tyrosine|serine)\s+(?:site[- ]specific\s+)?recombinase|"
    r"xer[cd]"
    r")\b",
    re.I,
)
_GENERIC_RECOMBINASE_RE = re.compile(r"\brecombinase\b", re.I)
_SPECIFIC_PHAGE_RECOMB_HINT_RE = re.compile(
    r"\b(?:phage|prophage|lysogen\w*|site[- ]specific|tyrosine|serine|resolvase|xer[cd])\b",
    re.I,
)

# 途径 2：溶原阻遏开关（移除 Cor/Sie 超感染排除；补全 CII/CIII/Arc-like/Cox-like/HflD）
_REPRESSOR_SWITCH_RE = re.compile(
    r"\b(?:"
    r"(?:ci(?:[- ]like)?|c1|cii|ciii|cro/ci|ci/cro|cro/c1|c1/cro|cro|imm|immunity|lysogen\w*|prophage|temperate|lytic|arc[- ]like)"
    r"(?:[- ]type|\s+family|\s+domain|\s+superfamily)?\s+"
    r"(?:transcriptional\s+)?repressor|"
    r"(?:transcriptional\s+)?repressor\s+(?:protein\s+)?(?:ci|c1|cii|ciii|cro)|"
    r"cro/c[i1][- ]type(?:\s+(?:hth|helix[- ]turn[- ]helix))?(?:\s+(?:dna[- ]binding|transcriptional\s+regulator|repressor|protein))?|"
    r"cro[- ]like\s+(?:protein|regulator|repressor)|"
    r"ci[- ]like\s+protein|"
    r"cii[- ]like\s+(?:transcriptional\s+activator|regulator)|"
    r"cii\s+regulator|"
    r"ciii\s+anti[- ]?termination|"
    r"ciii[- ]like\s+(?:protein|regulator)|"
    r"arc[- ]like\s+transcriptional\s+regulator|"
    r"cox[- ]like\s+excisionase\s+and\s+repressor|"
    r"high\s+frequency\s+lysogenization\s+protein(?:\s+hfld)?|"
    r"\bhfld\b|"
    r"lysogeny\s+(?:regulator|switch|control|maintenance(?:\s+protein)?)"
    r")\b",
    re.I,
)
_EXCISION_AUX_RE = re.compile(
    r"\b(?:excisionase|xis(?:\s+(?:protein|family))?|recombination\s+directionality\s+factor|anti[- ]?repressor)\b",
    re.I,
)

# 途径 3：Mu-like 转座整合途径
_ANTI_TRANSPOSASE_RE = re.compile(
    r"\b(?:anti[- ]?transposase|transposase\s+inhibitor)\b",
    re.I,
)
_TRANSPOSITION_CORE_RE = re.compile(
    r"\b(?:"
    r"(?:phage\s+|bacteriophage\s+|mu[- ]like\s+)?mua|"
    r"(?:phage\s+|bacteriophage\s+|mu[- ]like\s+)?mub|"
    r"mu\s+transposase|"
    r"(?:phage|prophage|transposable\s+phage)\s+transposase|"
    r"dde\s+(?:type\s+|family\s+)?transposase|"
    r"transposase\s+(?:mua|mub|a|b)"
    r")\b",
    re.I,
)
_TRANSPOSITION_PUTATIVE_RE = re.compile(
    r"\b(?:"
    r"dna\s+transposition\s+protein|"
    r"transposition\s+protein|"
    r"(?:putative\s+)?transposase(?:[- ]like\s+protein)?|"
    r"insertion\s+(?:sequence|element)\s+transposase|"
    r"is\d+\s+family\s+transposase"
    r")\b",
    re.I,
)
_TRANSPOSASE_LIKE_ONLY_RE = re.compile(r"\btransposase[- ]like\b", re.I)

# 途径 4：质粒型前噬菌体维持途径
_TELOMERASE_CORE_RE = re.compile(r"\b(?:protelomerase|teln)\b", re.I)
_PARB_NUCLEASE_EXCLUDE_RE = re.compile(
    r"\b(?:nuclease|endonuclease|exonuclease|sulfiredoxin)\b",
    re.I,
)
_PARA_RE = re.compile(
    r"\b(?:para|para[- ]like\s+partition\s+protein|partition(?:ing)?\s+protein\s+(?:para|a)|plasmid\s+partition(?:ing)?\s+atpase)\b",
    re.I,
)
_PARB_RE = re.compile(
    r"\b(?:parb|parb[- ]like\s+partition\s+protein|parb\s+c-?terminal\s+domain|partition(?:ing)?\s+protein\s+(?:parb|b)|plasmid\s+partition(?:ing)?\s+protein\s+parb)\b",
    re.I,
)
_PLASMID_MAINT_RE = re.compile(
    r"\b(?:plasmid\s+(?:partition\w*|segregation|replication\s+initiator|repa)|par[ms])\b",
    re.I,
)
_PLASMID_STABILITY_AUX_RE = re.compile(
    r"\bplasmid\s+(?:stability|maintenance)\b",
    re.I,
)

MIN_INTACT_INTEGRASE_AA = 120
MIN_INTACT_TRANSPOSASE_AA = 120
MIN_SUSPECT_GENERIC_RECOMB_AA = 220
SHORT_FRAGMENT_MAX_BP = 8000
SHORT_FRAGMENT_MAX_CDS = 10


class LifestyleMarker(TypedDict):
    """单条溶原/维持/可疑基因证据条目"""

    type: str
    pathway: str
    tier: str
    locus_tag: str
    product: str
    length_aa: int
    matched_field: str
    reason: str


@dataclass(frozen=True)
class LifestyleAssessment:
    """统一的噬菌体生活史与治疗生物安全评估结论"""

    lifestyle: LifestyleCode
    confidence: float
    is_safe_for_therapy: bool
    safety_status: SafetyStatus
    integrase_count: int
    repressor_count: int
    transposase_count: int
    plasmid_marker_count: int
    amr_count: int
    vf_count: int
    markers: List[LifestyleMarker] = field(default_factory=list)
    risk_reasons: List[str] = field(default_factory=list)
    explanation: str = ""


def _normalize_notes_value(raw_notes: Any) -> str:
    """将多种形式的 notes 字段标准化为可检索文本。"""
    if raw_notes is None:
        return ""
    if isinstance(raw_notes, str):
        return raw_notes.strip()
    if isinstance(raw_notes, (list, tuple, set)):
        parts = [str(item).strip() for item in raw_notes if item is not None and str(item).strip()]
        return "; ".join(parts)
    if isinstance(raw_notes, Mapping):
        parts = [f"{k}: {v}" for k, v in raw_notes.items() if v is not None and str(v).strip()]
        return "; ".join(parts)
    return str(raw_notes).strip()


def _extract_feature_texts(feat: Mapping[str, Any]) -> List[Tuple[str, str]]:
    """按优先级提取可用于功能匹配的字段文本 [(field_name, text), ...]。"""
    candidates = [
        ("product", str(feat.get("product") or "").strip()),
        ("function", str(feat.get("function") or "").strip()),
        ("notes", _normalize_notes_value(feat.get("notes"))),
    ]
    extracted: List[Tuple[str, str]] = []
    for field_name, val in candidates:
        if not val or val.lower() in _PLACEHOLDER_PRODUCTS:
            continue
        extracted.append((field_name, val))
    return extracted


def _compute_effective_aa(feat: Mapping[str, Any]) -> int:
    """结合翻译序列、length_aa 与核酸起止坐标估算蛋白有效氨基酸长度。"""
    translation = str(feat.get("translation") or "").strip()
    seq_len = len(translation)
    raw_aa = int(feat.get("length_aa") or 0)
    start = int(feat.get("start") or 0)
    end = int(feat.get("end") or 0)
    coord_aa = ((abs(end - start) + 1) // 3) if (start > 0 and end >= start) else 0
    return max(seq_len, raw_aa, coord_aa)


def _is_truncated_marker(text: str, effective_aa: int, min_aa: int) -> bool:
    """判定该基因注释是否为截短残片或假基因。"""
    if _TRUNCATED_TEXT_RE.search(text):
        return True
    return 0 < effective_aa < min_aa


def _build_marker(
    *,
    marker_type: str,
    pathway: str,
    tier: str,
    locus_tag: str,
    product: str,
    length_aa: int,
    matched_field: str,
    reason: str,
) -> LifestyleMarker:
    return LifestyleMarker(
        type=marker_type,
        pathway=pathway,
        tier=tier,
        locus_tag=locus_tag,
        product=product,
        length_aa=length_aa,
        matched_field=matched_field,
        reason=reason,
    )


def _match_pathway1_integrase(
    text: str, *, locus_tag: str, product: str, length_aa: int, matched_field: str
) -> Optional[LifestyleMarker]:
    """Pathway 1: 经典整合酶与位点特异性重组酶（排除烈性 SSAP 与短未分型重组酶降级）。"""
    if _ANTI_INTEGRASE_RE.search(text):
        return None
    if _INTEGRASE_CORE_RE.search(text):
        is_frag = _is_truncated_marker(text, length_aa, MIN_INTACT_INTEGRASE_AA)
        return _build_marker(
            marker_type="Integrase Fragment" if is_frag else "Essential Integrase",
            pathway="integrase_fragment" if is_frag else "integrase_core",
            tier="fragment" if is_frag else "core",
            locus_tag=locus_tag,
            product=product,
            length_aa=length_aa,
            matched_field=matched_field,
            reason=(
                f"疑似截短整合酶残片 ({length_aa} aa < {MIN_INTACT_INTEGRASE_AA} aa 或含碎片描述)"
                if is_frag
                else "检测到完整位点特异性整合酶/重组酶 (Pathway 1)"
            ),
        )
    if _GENERIC_RECOMBINASE_RE.search(text) and not _LYTIC_RECOMBINASE_EXCLUDE_RE.search(text):
        if _SPECIFIC_PHAGE_RECOMB_HINT_RE.search(text):
            is_frag = _is_truncated_marker(text, length_aa, MIN_INTACT_INTEGRASE_AA)
            return _build_marker(
                marker_type="Integrase Fragment" if is_frag else "Essential Integrase",
                pathway="integrase_fragment" if is_frag else "integrase_core",
                tier="fragment" if is_frag else "core",
                locus_tag=locus_tag,
                product=product,
                length_aa=length_aa,
                matched_field=matched_field,
                reason="检测到噬菌体特异型重组酶 (Pathway 1)",
            )
        return _build_marker(
            marker_type="Unclassified Recombinase",
            pathway="recombinase_aux",
            tier="auxiliary",
            locus_tag=locus_tag,
            product=product,
            length_aa=length_aa,
            matched_field=matched_field,
            reason="检测到未明确域型重组酶（非已知烈性 SSAP），孤立存在不触发疑似，与切除酶共现时触发核查",
        )
    return None


def _match_pathway3_transposition(
    text: str, *, locus_tag: str, product: str, length_aa: int, matched_field: str
) -> Optional[LifestyleMarker]:
    """Pathway 3: Mu-like 转座整合途径，对通用转座蛋白施加有效长度碎片门控。"""
    if _ANTI_TRANSPOSASE_RE.search(text):
        return None
    if _TRANSPOSITION_CORE_RE.search(text):
        is_frag = _is_truncated_marker(text, length_aa, MIN_INTACT_TRANSPOSASE_AA)
        return _build_marker(
            marker_type="Transposase Fragment" if is_frag else "Transposition Core",
            pathway="transposition_fragment" if is_frag else "transposition_core",
            tier="fragment" if is_frag else "core",
            locus_tag=locus_tag,
            product=product,
            length_aa=length_aa,
            matched_field=matched_field,
            reason=(
                "检测到截短噬菌体转座酶片段，需核查转座前噬菌体可能 (Pathway 3)"
                if is_frag
                else "检测到 Mu-like / DDE 噬菌体转座整合核心蛋白 (Pathway 3)"
            ),
        )
    if _TRANSPOSITION_PUTATIVE_RE.search(text):
        if _TRANSPOSASE_LIKE_ONLY_RE.search(text) and (0 < length_aa < MIN_INTACT_TRANSPOSASE_AA):
            return None
        is_frag = _is_truncated_marker(text, length_aa, MIN_INTACT_TRANSPOSASE_AA)
        return _build_marker(
            marker_type="Transposase Fragment" if is_frag else "Putative Transposase",
            pathway="transposition_fragment" if is_frag else "transposition_putative",
            tier="fragment" if is_frag else "suspect",
            locus_tag=locus_tag,
            product=product,
            length_aa=length_aa,
            matched_field=matched_field,
            reason=(
                f"检测到截短转座酶残片 ({length_aa} aa < {MIN_INTACT_TRANSPOSASE_AA} aa)，不升级确证温和 (Pathway 3)"
                if is_frag
                else "检测到完整 DNA 转座蛋白 / 转座酶，疑似转座型前噬菌体或 IS 元件 (Pathway 3)"
            ),
        )
    return None


def _match_pathway4_plasmid(
    text: str, *, locus_tag: str, product: str, length_aa: int, matched_field: str
) -> Optional[Tuple[LifestyleMarker, Optional[str]]]:
    """Pathway 4: 质粒型前噬菌体维持途径，隔离孤立 ParB-like 与 ParB nuclease。"""
    if _TELOMERASE_CORE_RE.search(text):
        return (
            _build_marker(
                marker_type="Plasmid Prophage Core",
                pathway="plasmid_prophage",
                tier="core",
                locus_tag=locus_tag,
                product=product,
                length_aa=length_aa,
                matched_field=matched_field,
                reason="检测到线性质粒前噬菌体端粒酶 TelN / Protelomerase (Pathway 4)",
            ),
            None,
        )
    if _PARB_NUCLEASE_EXCLUDE_RE.search(text):
        return None
    if _PARA_RE.search(text):
        return (
            _build_marker(
                marker_type="Plasmid Partition ParA",
                pathway="plasmid_maint",
                tier="suspect",
                locus_tag=locus_tag,
                product=product,
                length_aa=length_aa,
                matched_field=matched_field,
                reason="检测到质粒前噬菌体分配 ATPase ParA (Pathway 4)",
            ),
            "ParA",
        )
    if _PARB_RE.search(text):
        return (
            _build_marker(
                marker_type="Plasmid Partition ParB",
                pathway="plasmid_parb_aux",
                tier="auxiliary",
                locus_tag=locus_tag,
                product=product,
                length_aa=length_aa,
                matched_field=matched_field,
                reason="检测到孤立 ParB-like 分配蛋白，仅当与 ParA/质粒维持因子共现时构成质粒前噬菌体",
            ),
            "ParB",
        )
    if _PLASMID_MAINT_RE.search(text):
        return (
            _build_marker(
                marker_type="Plasmid Maintenance",
                pathway="plasmid_maint",
                tier="suspect",
                locus_tag=locus_tag,
                product=product,
                length_aa=length_aa,
                matched_field=matched_field,
                reason="检测到质粒型前噬菌体分配/复制起始蛋白 (Pathway 4)",
            ),
            "Maint",
        )
    if _PLASMID_STABILITY_AUX_RE.search(text):
        return (
            _build_marker(
                marker_type="Plasmid Stability Aux",
                pathway="plasmid_stab_aux",
                tier="auxiliary",
                locus_tag=locus_tag,
                product=product,
                length_aa=length_aa,
                matched_field=matched_field,
                reason="检测到孤立 plasmid stability/maintenance，仅当与 ParA 共现时构成质粒前噬菌体",
            ),
            "Stab",
        )
    return None


def _match_pathway2_switch(
    text: str, *, locus_tag: str, product: str, length_aa: int, matched_field: str
) -> Optional[LifestyleMarker]:
    """Pathway 2: 溶原调控开关 (Tier 2 suspect) 与切除/抗阻遏辅助 (Tier 3 auxiliary)。"""
    if _REPRESSOR_SWITCH_RE.search(text):
        return _build_marker(
            marker_type="Lysogeny Repressor",
            pathway="repressor_switch",
            tier="suspect",
            locus_tag=locus_tag,
            product=product,
            length_aa=length_aa,
            matched_field=matched_field,
            reason="检测到噬菌体溶原阻遏开关因子 CI/CII/CIII/Arc/Cro/HflD (Pathway 2)",
        )
    if _EXCISION_AUX_RE.search(text):
        return _build_marker(
            marker_type="Excision / Antirepressor",
            pathway="excision_aux",
            tier="auxiliary",
            locus_tag=locus_tag,
            product=product,
            length_aa=length_aa,
            matched_field=matched_field,
            reason="检测到伴随调控辅助因子 Excisionase/RDF/Antirepressor（孤立存在不足以建立溶原）",
        )
    return None


def _classify_single_feature(feat: Mapping[str, Any]) -> Optional[Tuple[LifestyleMarker, Optional[str]]]:
    """评估单个编码基因是否命中四条溶原/质粒前噬菌体途径及其层级。"""
    ftype = str(feat.get("feature_type") or "CDS").strip().upper()
    if ftype and ftype not in ("CDS", "GENE", ""):
        return None

    texts = _extract_feature_texts(feat)
    if not texts:
        return None

    locus_tag = str(feat.get("locus_tag") or feat.get("id") or "CDS_UNKNOWN").strip()
    display_product = str(feat.get("product") or "").strip() or texts[0][1]
    effective_aa = _compute_effective_aa(feat)

    for field_name, text in texts:
        m1 = _match_pathway1_integrase(
            text, locus_tag=locus_tag, product=display_product, length_aa=effective_aa, matched_field=field_name
        )
        if m1 is not None:
            return m1, None

        m3 = _match_pathway3_transposition(
            text, locus_tag=locus_tag, product=display_product, length_aa=effective_aa, matched_field=field_name
        )
        if m3 is not None:
            return m3, None

        m4 = _match_pathway4_plasmid(
            text, locus_tag=locus_tag, product=display_product, length_aa=effective_aa, matched_field=field_name
        )
        if m4 is not None:
            return m4

        m2 = _match_pathway2_switch(
            text, locus_tag=locus_tag, product=display_product, length_aa=effective_aa, matched_field=field_name
        )
        if m2 is not None:
            return m2, None

    return None


def _count_cds_features(features: Sequence[Mapping[str, Any]]) -> int:
    """统计参与基因组完整性判断的蛋白编码基因数量。"""
    return sum(
        1
        for feat in features
        if str(feat.get("feature_type") or "CDS").strip().upper() in ("CDS", "")
    )


def _resolve_lifestyle_code(
    markers: Sequence[LifestyleMarker],
    has_plasmid_system: bool,
    *,
    cds_count: int,
    dna_length_bp: int,
    is_incomplete: bool,
    min_cds_for_lytic: Optional[int],
) -> Tuple[LifestyleCode, float]:
    """依据三层分级证据矩阵与基因组完整性计算四态生活史与置信度。"""
    pathway_counts: Dict[str, int] = {}
    core_or_suspect_cnt = 0
    long_recomb_aux = 0
    for m in markers:
        p = m["pathway"]
        pathway_counts[p] = pathway_counts.get(p, 0) + 1
        if m["tier"] in ("core", "suspect", "fragment"):
            core_or_suspect_cnt += 1
        if p == "recombinase_aux" and m["length_aa"] >= MIN_SUSPECT_GENERIC_RECOMB_AA:
            long_recomb_aux += 1

    int_core = pathway_counts.get("integrase_core", 0)
    trans_core = pathway_counts.get("transposition_core", 0)
    trans_put = pathway_counts.get("transposition_putative", 0)
    plasmid_core = pathway_counts.get("plasmid_prophage", 0)
    rep_cnt = pathway_counts.get("repressor_switch", 0)
    exc_cnt = pathway_counts.get("excision_aux", 0)

    has_transposable_pair = trans_put >= 2 or (trans_put >= 1 and (rep_cnt >= 1 or exc_cnt >= 1))
    has_switch_pair = (rep_cnt >= 1 and exc_cnt >= 1) or rep_cnt >= 2
    has_recomb_exc_pair = long_recomb_aux >= 1 and exc_cnt >= 1

    if (
        int_core >= 1
        or trans_core >= 1
        or plasmid_core >= 1
        or has_plasmid_system
        or has_transposable_pair
        or has_switch_pair
    ):
        conf = 0.96 if (int_core >= 1 or trans_core >= 1 or plasmid_core >= 1 or has_plasmid_system) else 0.88
        return "Temperate", conf

    if core_or_suspect_cnt > 0 or has_recomb_exc_pair:
        return "Uncertain", 0.72

    short_dna = 0 < dna_length_bp < SHORT_FRAGMENT_MAX_BP and cds_count < SHORT_FRAGMENT_MAX_CDS
    below_cds_floor = min_cds_for_lytic is not None and cds_count < min_cds_for_lytic
    if cds_count == 0 or is_incomplete or short_dna or below_cds_floor:
        return "Unknown", 0.45

    return "Lytic", 0.98


def _format_marker_brief(m: LifestyleMarker) -> str:
    """格式化单条基因证据简介用于 explanation 展示。"""
    len_txt = f" ({m['length_aa']} aa)" if m["length_aa"] > 0 else ""
    return f"{m['locus_tag']}: {m['product']}{len_txt}"


def _build_risk_and_explanation(
    lifestyle: LifestyleCode,
    exposed_markers: Sequence[LifestyleMarker],
    aux_markers: Sequence[LifestyleMarker],
    amr_count: int,
    vf_count: int,
) -> Tuple[bool, SafetyStatus, List[str], str]:
    """综合生活史与 AMR/VF 检出，生成治疗安全状态、风险清单和可解释综述。"""
    risk_reasons: List[str] = []
    marker_brief = "；".join(_format_marker_brief(m) for m in exposed_markers[:3])
    if len(exposed_markers) > 3:
        marker_brief += f" 等共 {len(exposed_markers)} 项"

    if lifestyle == "Temperate":
        risk_reasons.append(f"确证温和/可整合溶原特征 ({marker_brief})")
    elif lifestyle == "Uncertain":
        risk_reasons.append(f"检出疑似溶原或转座整合元件 ({marker_brief})，需人工核查")
    elif lifestyle == "Unknown":
        risk_reasons.append("基因组序列片段过短或功能不完整，尚不足以确认专性烈性生活史")

    if amr_count > 0:
        risk_reasons.append(f"检出 {amr_count} 个耐药基因 (AMR)")
    if vf_count > 0:
        risk_reasons.append(f"检出 {vf_count} 个毒力因子/毒素基因 (VFDB)")

    aux_note = ""
    if lifestyle in ("Lytic", "Unknown") and aux_markers:
        aux_brief = "；".join(_format_marker_brief(m) for m in aux_markers[:2])
        aux_note = f"（附注：检出孤立非充分辅助基因 [{aux_brief}]，因缺失核心整合酶、溶原阻遏开关及完整质粒分配系统，不具备溶原整合能力。）"

    is_safe = lifestyle == "Lytic" and amr_count == 0 and vf_count == 0
    if is_safe:
        base_msg = "未检测到四大溶原/质粒维持途径关键标志物，且耐药 (AMR) 与毒力因子 (VF) 均为 0，符合临床治疗级专性烈性标准。"
        return True, "safe", [], base_msg + aux_note

    safety_status: SafetyStatus = (
        "risk" if (lifestyle == "Temperate" or amr_count > 0 or vf_count > 0) else "caution"
    )

    if lifestyle == "Temperate":
        prefix = f"判定为温和型 (Temperate)：检出溶原关键元件 [{marker_brief}]，存在溶原整合风险。"
    elif lifestyle == "Uncertain":
        prefix = f"判定为疑似温和/待核查 (Uncertain)：检出可疑标志物 [{marker_brief}]，不能直接按安全烈性株放行。"
    elif lifestyle == "Unknown":
        prefix = f"判定为未知 (Unknown)：当前基因组片段或注释覆盖度不足，无法排除缺失区段潜在溶原基因。{aux_note}"
    else:
        prefix = f"未检出溶原特征（生活史为 Lytic），但存在生物安全高危基因。{aux_note}"

    if amr_count > 0 or vf_count > 0:
        prefix += f" 生物安全审计发现 AMR={amr_count}、VF={vf_count}，严禁未经改造用于治疗。"

    return False, safety_status, risk_reasons, prefix


def classify_phage_lifestyle(
    features: Sequence[Mapping[str, Any]],
    *,
    dna_length_bp: int = 0,
    amr_genes: Optional[Sequence[Any]] = None,
    vf_genes: Optional[Sequence[Any]] = None,
    is_incomplete: bool = False,
    min_cds_for_lytic: Optional[int] = None,
) -> LifestyleAssessment:
    """对单个噬菌体基因组/Contig 进行统一的生活史四态判定与治疗生物安全门控。"""
    all_markers: List[LifestyleMarker] = []
    plasmid_roles: set[str] = set()

    for feat in features:
        classified = _classify_single_feature(feat)
        if classified is None:
            continue
        marker, p_role = classified
        all_markers.append(marker)
        if p_role:
            plasmid_roles.add(p_role)

    has_plasmid_system = (
        "ParA" in plasmid_roles and bool(plasmid_roles & {"ParB", "Maint", "Stab"})
    ) or ("ParB" in plasmid_roles and "Maint" in plasmid_roles)
    cds_count = _count_cds_features(features)

    lifestyle, conf = _resolve_lifestyle_code(
        all_markers,
        has_plasmid_system,
        cds_count=cds_count,
        dna_length_bp=dna_length_bp,
        is_incomplete=is_incomplete,
        min_cds_for_lytic=min_cds_for_lytic,
    )

    # 烈性 / 未知判定下隐藏不构成溶原能力的孤立 Tier 3 辅助基因计数，保持报告自洽
    exposed_markers = list(all_markers) if lifestyle in ("Temperate", "Uncertain") else []
    aux_markers = [m for m in all_markers if m["tier"] == "auxiliary"]

    amr_count = len(amr_genes) if amr_genes else 0
    vf_count = len(vf_genes) if vf_genes else 0
    is_safe, safety_status, risk_reasons, explanation = _build_risk_and_explanation(
        lifestyle, exposed_markers, aux_markers, amr_count, vf_count
    )

    integrase_count = sum(
        1 for m in exposed_markers if m["pathway"] in ("integrase_core", "integrase_fragment")
    )
    repressor_count = sum(
        1 for m in exposed_markers if m["pathway"] in ("repressor_switch", "excision_aux")
    )
    transposase_count = sum(
        1
        for m in exposed_markers
        if m["pathway"] in ("transposition_core", "transposition_putative", "transposition_fragment")
    )
    plasmid_marker_count = sum(
        1
        for m in exposed_markers
        if m["pathway"] in ("plasmid_prophage", "plasmid_maint", "plasmid_parb_aux", "plasmid_stab_aux")
    )

    return LifestyleAssessment(
        lifestyle=lifestyle,
        confidence=conf,
        is_safe_for_therapy=is_safe,
        safety_status=safety_status,
        integrase_count=integrase_count,
        repressor_count=repressor_count,
        transposase_count=transposase_count,
        plasmid_marker_count=plasmid_marker_count,
        amr_count=amr_count,
        vf_count=vf_count,
        markers=exposed_markers,
        risk_reasons=risk_reasons,
        explanation=explanation,
    )
