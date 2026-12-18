# -*- coding: utf-8 -*-
"""
噬菌体受体结合蛋白 (RBP) 统一科学判别器 (单一事实源)。

被注释流水线、多样本泛基因组比较与菌株-噬菌体配型谱三方共享，解决以下两类问题：
1. 假阳性排除：阻断内溶素 (endolysin)、尾长标尺 (tape measure)、颈部连接 (neck/completion)、
   主尾管/鞘 (major tail/sheath/tube) 与分子伴侣 (chaperone) 等因短结构域/卷曲螺旋误撞 PhaRBP；
2. 双源融合与覆盖度门控：融合强 RBP 文本证据 (tail fiber / tail spike / baseplate spike / depolymerase)
   与经过覆盖度校验的 PhaRBP 专库同源命中，输出分层置信度 (confirmed / candidate / none)。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Optional, Tuple

RbpTier = Literal["confirmed", "candidate", "none"]

MIN_RBP_AA_LEN = 100
MIN_PHARBP_IDENTITY = 35.0
MIN_PHARBP_COVERAGE_PCT = 40.0
MIN_PHARBP_ALIGN_LEN = 150

# 强 RBP 文本证据（明确指向受体识别、尾丝、尾刺或荚膜解聚酶）
_STRONG_RBP_RULES: Tuple[Tuple[str, float, Tuple[str, ...]], ...] = (
    (
        "Tail Fiber",
        1.0,
        (
            r"\b(?:long|short|side|distal)?\s*tail\s*fib(?:er|re)s?\b",
            r"\btailfiber\b",
            r"\bfib(?:er|re)\s+protein\b",
        ),
    ),
    (
        "Tail Spike",
        1.0,
        (
            r"\btail\s*spikes?\b",
            r"\btailspike\b",
            r"\bbaseplate\s+spikes?\b",
            r"\bspike\s+protein\b",
            r"\bendosialidase\b",
            r"\bexo-?sialidase\b",
            r"\bpectate\s+lyase\b",
            r"\bdepolymerase\b",
            r"\bpolysaccharide\s+lyase\b",
            r"\bhyaluronidase\b",
        ),
    ),
    (
        "RBP",
        1.0,
        (
            r"\breceptor[- ]binding\b",
            r"\brbp\b",
            r"\badsorption\s+protein\b",
            r"\bhost\s+(?:range|specificity)\s+determinant\b",
            r"\btail\s+tip\s+(?:adhesin|protein|j)\b",
            r"\badhesin\b",
        ),
    ),
)

# 明确非 RBP 负类黑名单（即使局部结构域撞上 PhaRBP 也必须拦截）
_NON_RBP_EXCLUSION_PATTERNS: Tuple[str, ...] = (
    r"\bendolysin\b",
    r"\blysozyme\b",
    r"\bmuramidase\b",
    r"\bamidase\b",
    r"\bmurein\s+hydrolase\b",
    r"\bpeptidoglycan\s+hydrolase\b",
    r"\blytic\s+transglycosylase\b",
    r"\bholin\b",
    r"\banti-?holin\b",
    r"\bspanin\b",
    r"\blysis\b",
    r"\btape\s+measure\b",
    r"\btail\s+length\b",
    r"\bneck\d*\b",
    r"\btail\s+completion\b",
    r"\bhead[- ]to[- ]tail\b",
    r"\bhead[- ]tail\b",
    r"\bconnector\b",
    r"\badaptor\b",
    r"\bportal\b",
    r"\bterminase\b",
    r"\bcapsid\b",
    r"\bprohead\b",
    r"\bscaffold(?:ing)?\b",
    r"\bmajor\s+tail\b",
    r"\btail\s+tube\b",
    r"\btail\s+sheath\b",
    r"\btail\s+terminator\b",
    r"\btail\s+assembly\b",
    r"\bchaperone\b",
    r"\bintegrase\b",
    r"\bexcisionase\b",
    r"\brepressor\b",
    r"\btransposase\b",
    r"\bpolymerase\b",
    r"\bhelicase\b",
    r"\bprimase\b",
    r"\bligase\b",
    r"\bnuclease\b",
    r"\bmethyltransferase\b",
    r"\bkinase\b",
    r"\breductase\b",
    r"\banti-?crispr\b",
    r"\btranscriptional\s+regulator\b",
    r"\bsingle[- ]stranded\s+dna\b",
)


@dataclass(frozen=True)
class RbpClassification:
    """单个蛋白的 RBP 统一判别结果。"""

    is_rbp: bool
    confidence_tier: RbpTier
    role: str
    role_weight: float
    evidence_source: str
    reason: str = ""


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def match_strong_rbp_text(product: Optional[str]) -> Tuple[str, float]:
    """检查产物描述是否命中明确的强 RBP 关键词，返回 (role, weight) 或 ('', 0.0)。"""
    text = (product or "").strip().lower().replace("_", " ")
    if not text:
        return "", 0.0
    # 排除明确的组装伴侣（如 "tail fiber assembly protein" / "tail fiber chaperone"）
    if re.search(r"\b(?:assembly|chaperone)\b", text):
        return "", 0.0
    for role, weight, patterns in _STRONG_RBP_RULES:
        if any(re.search(pat, text) for pat in patterns):
            return role, weight
    return "", 0.0


def is_non_rbp_product(product: Optional[str]) -> bool:
    """判断产物描述是否属于明确的非 RBP 蛋白（黑名单）；若同时具强 RBP 复合关键词则放行。"""
    text = (product or "").strip().lower().replace("_", " ")
    if not text:
        return False
    strong_role, _ = match_strong_rbp_text(text)
    if strong_role:
        return False
    return any(re.search(pat, text) for pat in _NON_RBP_EXCLUSION_PATTERNS)


def passes_pharbp_homology_gate(
    pharbp_hit: Optional[Mapping[str, Any]],
    *,
    query_len_aa: int = 0,
) -> bool:
    """
    校验 PhaRBP 专库 BLASTP 命中是否达到科学与覆盖度门槛：
    1. 若已知蛋白长度，须 >= 100 aa（过滤极短片段）；
    2. 序列一致性 >= 35%；
    3. 当具备对齐长度/覆盖度字段时，要求 qcov >= 40% 或 scov >= 40% 或 align_len >= 150 aa，
       防止超长蛋白仅靠局部短卷曲螺旋误撞。
    """
    if not pharbp_hit:
        return False
    if query_len_aa > 0 and query_len_aa < MIN_RBP_AA_LEN:
        return False

    ident = _safe_float(pharbp_hit.get("identity"), 0.0)
    if ident < MIN_PHARBP_IDENTITY:
        return False

    qcov = _safe_float(pharbp_hit.get("qcov"), -1.0)
    scov = _safe_float(pharbp_hit.get("scov"), -1.0)
    align_len = _safe_int(pharbp_hit.get("align_len"), -1)
    qlen = _safe_int(pharbp_hit.get("qlen"), 0) or query_len_aa
    slen = _safe_int(pharbp_hit.get("slen"), 0)

    if qcov < 0 and align_len > 0 and qlen > 0:
        qcov = min(100.0, (align_len / qlen) * 100.0)
    if scov < 0 and align_len > 0 and slen > 0:
        scov = min(100.0, (align_len / slen) * 100.0)

    has_cov_info = qcov >= 0 or scov >= 0 or align_len > 0
    if has_cov_info:
        if (
            qcov < MIN_PHARBP_COVERAGE_PCT
            and scov < MIN_PHARBP_COVERAGE_PCT
            and align_len < MIN_PHARBP_ALIGN_LEN
        ):
            return False

    return True


def classify_rbp_candidate(
    product: Optional[str],
    *,
    length_aa: int = 0,
    pharbp_hit: Optional[Mapping[str, Any]] = None,
) -> RbpClassification:
    """
    综合产物注释文本与 PhaRBP 专库同源命中，给出统一 RBP 判别结论。

    判定优先级：
    1. 命中明确强 RBP 文本（tail fiber / tail spike / baseplate spike / depolymerase / RBP）-> confirmed (1.0)
    2. 命中明确非 RBP 黑名单（endolysin / tape measure / neck / major tail 等）-> none (0.0)
    3. 通过覆盖度门控的 PhaRBP 专库命中（泛称 tail protein / baseplate / hypothetical）-> candidate (0.85)
    4. 其余 -> none (0.0)
    """
    strong_role, strong_weight = match_strong_rbp_text(product)
    pharbp_ok = passes_pharbp_homology_gate(pharbp_hit, query_len_aa=length_aa)

    if strong_role:
        if length_aa > 0 and length_aa < MIN_RBP_AA_LEN:
            return RbpClassification(False, "none", "", 0.0, "", "蛋白长度过短(<100aa)")
        src = "pharbp_plus_text" if pharbp_ok else "text_curated"
        return RbpClassification(
            is_rbp=True,
            confidence_tier="confirmed",
            role=strong_role,
            role_weight=strong_weight,
            evidence_source=src,
            reason=f"明确功能证据 ({strong_role})",
        )

    if is_non_rbp_product(product):
        return RbpClassification(False, "none", "", 0.0, "", "命中非 RBP 排除名单")

    if pharbp_ok:
        return RbpClassification(
            is_rbp=True,
            confidence_tier="candidate",
            role="RBP",
            role_weight=0.85,
            evidence_source="pharbp_homology",
            reason="PhaRBP 专库覆盖度门控同源命中",
        )

    return RbpClassification(False, "none", "", 0.0, "", "未满足 RBP 证据条件")
