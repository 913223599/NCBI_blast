# -*- coding: utf-8 -*-
"""
ICTV 病毒分类阈值与 OrthoANI/OrthoAAI 判定标准 (src.core.bio_runtime.ictv_thresholds)

统一收口 VIRIDIC-wgANI 与 OrthoANI/OrthoAAI 共享的国际病毒分类阈值常量及判定函数，
避免多模块硬编码阈值漂移。
"""
from __future__ import annotations

from typing import Any, Dict

# ICTV Caudoviricetes / VIRIDIC 标准阈值 (%)
ICTV_SPECIES_ANI_THRESHOLD: float = 95.0
ICTV_GENUS_ANI_THRESHOLD: float = 70.0
ICTV_GENUS_AMBIGUOUS_MARGIN: float = 5.0
ICTV_MOSAIC_MIN_AF: float = 50.0
ICTV_MOSAIC_ALIGNED_ANI: float = 80.0

# OrthoANI / OrthoAAI 双轨覆盖度与属级阈值 (%)
ORTHO_ANI_SPECIES_AF: float = 85.0
ORTHO_ANI_GENUS_AF: float = 20.0
ORTHO_AAI_GENUS_THRESHOLD: float = 65.0
ORTHO_AAI_SPECIES_AF: float = 80.0
ORTHO_AAI_GENUS_AF: float = 25.0


def classify_ictv_threshold(
    wg_ani: float,
    af_q: float,
    af_r: float,
    aligned_ani: float,
    *,
    species_threshold: float = ICTV_SPECIES_ANI_THRESHOLD,
    genus_threshold: float = ICTV_GENUS_ANI_THRESHOLD,
) -> Dict[str, Any]:
    """
    基于 ICTV Caudoviricetes 标准阈值判定初步分类地位与嵌合警告。

    判定规则：
    - ``wg_ani >= species_threshold`` -> ``same_species``
    - ``abs(wg_ani - genus_threshold) <= ICTV_GENUS_AMBIGUOUS_MARGIN`` -> ``genus_boundary_ambiguous``
    - ``wg_ani >= genus_threshold`` -> ``same_genus_new_species``
    - 其余 -> ``novel_genus_candidate``
    - 若 ``min(af_q, af_r) < 50.0`` 且 ``aligned_ani >= 80.0``，触发嵌合警告 ``mosaic_warning=True``。
    """
    wg_val = float(wg_ani)
    af_q_val = float(af_q)
    af_r_val = float(af_r)
    aligned_val = float(aligned_ani)

    mosaic = min(af_q_val, af_r_val) < ICTV_MOSAIC_MIN_AF and aligned_val >= ICTV_MOSAIC_ALIGNED_ANI

    if wg_val >= species_threshold:
        status = "same_species"
    elif abs(wg_val - genus_threshold) <= ICTV_GENUS_AMBIGUOUS_MARGIN:
        status = "genus_boundary_ambiguous"
    elif wg_val >= genus_threshold:
        status = "same_genus_new_species"
    else:
        status = "novel_genus_candidate"

    return {
        "status": status,
        "classification": status,
        "mosaic_warning": mosaic,
        "is_mosaic": mosaic,
        "wg_ani": wg_val,
        "aligned_ani": aligned_val,
        "af_query": af_q_val,
        "af_ref": af_r_val,
        "min_af": min(af_q_val, af_r_val),
    }


def classify_ortho_pair(
    identity: float,
    af: float,
    *,
    species_threshold: float = ICTV_SPECIES_ANI_THRESHOLD,
    genus_threshold: float = ICTV_GENUS_ANI_THRESHOLD,
    species_af: float = ORTHO_ANI_SPECIES_AF,
    genus_af: float = ORTHO_ANI_GENUS_AF,
) -> str:
    """
    基于 OrthoANI / OrthoAAI 相似度与对齐覆盖度判定噬菌体株系分类标签。
    """
    ident_val = float(identity)
    af_val = float(af)
    if ident_val >= species_threshold and af_val >= species_af:
        return "同种噬菌体株系 (Same Species)"
    if ident_val >= genus_threshold and af_val >= genus_af:
        return "同属噬菌体株系 (Same Genus)"
    return "远缘 / 异属噬菌体 (Distinct Genus)"


__all__ = [
    "ICTV_GENUS_AMBIGUOUS_MARGIN",
    "ICTV_GENUS_ANI_THRESHOLD",
    "ICTV_MOSAIC_ALIGNED_ANI",
    "ICTV_MOSAIC_MIN_AF",
    "ICTV_SPECIES_ANI_THRESHOLD",
    "ORTHO_AAI_GENUS_AF",
    "ORTHO_AAI_GENUS_THRESHOLD",
    "ORTHO_AAI_SPECIES_AF",
    "ORTHO_ANI_GENUS_AF",
    "ORTHO_ANI_SPECIES_AF",
    "classify_ictv_threshold",
    "classify_ortho_pair",
]
