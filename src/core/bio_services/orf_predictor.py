# -*- coding: utf-8 -*-
"""
公共遗传密码表探测与 Pyrodigal ORF 预测底座 (src.core.bio_services.orf_predictor)

下沉自 `phage_structure/genetic_code_selector.py`，供注释流水线、结构预测与前噬菌体发现共用，
彻底消除 Table 4/11 混用告警与硬编码标准终止密码子导致的重编码基因组基因截断。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, cast

try:
    import pyrodigal
except ImportError:
    pyrodigal = None  # type: ignore[assignment]

logger = logging.getLogger("core.bio_services.orf_predictor")

SUPPORTED_GENETIC_CODES = (11, 4, 15)


def _coerce_float(val: Any) -> float:
    resolved: Any = val() if callable(val) else val
    return float(resolved or 0.0)

_STOP_CODONS_BY_TABLE: Dict[int, frozenset[str]] = {
    11: frozenset({"TAA", "TAG", "TGA"}),
    1: frozenset({"TAA", "TAG", "TGA"}),
    4: frozenset({"TAA", "TAG"}),  # UGA -> Trp
    15: frozenset({"TAA", "TGA"}),  # UAG -> Gln
}

METAGENOMIC_BINS_11 = (
    pyrodigal.MetagenomicBins(
        [b for b in pyrodigal.METAGENOMIC_BINS if b.training_info.translation_table == 11]
    )
    if pyrodigal is not None
    else None
)
METAGENOMIC_BINS_4 = (
    pyrodigal.MetagenomicBins(
        [b for b in pyrodigal.METAGENOMIC_BINS if b.training_info.translation_table == 4]
    )
    if pyrodigal is not None
    else None
)


@dataclass(frozen=True)
class GeneticCodeThresholds:
    """遗传密码 11 / 4 / 15 自动判别默认阈值（与 phage_structure.thresholds 保持一致）。"""

    min_seq_bp: int = 1500
    train_window_bp: int = 100_000
    min_orf_bp: int = 75
    low_cov_11_ceiling: float = 0.78
    min_cov_gain_with_low_11: float = 0.08
    min_cov_gain_standalone: float = 0.14
    min_mean_aa_ratio: float = 1.45


DEFAULT_GENETIC_CODE_THRESHOLDS = GeneticCodeThresholds()


def get_stop_codons_for_table(genetic_code: int) -> frozenset[str]:
    """根据遗传密码表代号返回终止密码子集合（支持 11 / 4 / 15）。"""
    return _STOP_CODONS_BY_TABLE.get(int(genetic_code), _STOP_CODONS_BY_TABLE[11])


def _evaluate_table_stats(
    seq_bytes: bytes,
    train_bytes: bytes,
    genetic_code: int,
    *,
    min_orf_bp: int = 75,
) -> Dict[str, Any]:
    if pyrodigal is None:
        raise RuntimeError("pyrodigal 未安装，无法评估遗传密码子统计")
    gf = pyrodigal.GeneFinder(meta=False, mask=True)
    gf.train(train_bytes, translation_table=cast(Any, genetic_code))
    genes = gf.find_genes(seq_bytes)
    n_bp = max(1, len(seq_bytes))

    valid_orfs = [g for g in genes if (g.end - g.begin + 1) >= min_orf_bp]
    covered = bytearray(n_bp)
    for g in valid_orfs:
        s0 = max(0, g.begin - 1)
        e0 = min(n_bp, g.end)
        if e0 > s0:
            covered[s0:e0] = b"\x01" * (e0 - s0)

    cov = sum(covered) / n_bp
    mean_aa = (sum((g.end - g.begin + 1) // 3 for g in valid_orfs) / len(valid_orfs)) if valid_orfs else 0.0
    return {
        "orfs": len(valid_orfs),
        "cov": round(cov, 4),
        "mean_aa": round(mean_aa, 1),
    }


def select_optimal_genetic_code(
    dna_seq: str,
    *,
    default_code: int = 11,
    min_seq_bp: Optional[int] = None,
    thresholds: Any = DEFAULT_GENETIC_CODE_THRESHOLDS,
) -> Tuple[int, bool, Dict[int, Dict[str, Any]]]:
    """
    评估 11 / 4 / 15 号遗传密码表下的 ORF 编码完整性并自动返回最优密码表。
    返回: (selected_code, auto_switched, stats_by_code)
    """
    seq = (dna_seq or "").strip().upper()
    n = len(seq)
    eff_min_bp = int(getattr(thresholds, "min_seq_bp", 1500)) if min_seq_bp is None else min_seq_bp
    if n < eff_min_bp or pyrodigal is None:
        return default_code, False, {}

    seq_bytes = seq.encode("ascii", errors="replace")
    train_win = int(getattr(thresholds, "train_window_bp", 100_000))
    train_bytes = seq_bytes * ((train_win // n) + 1) if n < train_win else seq_bytes

    stats: Dict[int, Dict[str, Any]] = {}
    for code in SUPPORTED_GENETIC_CODES:
        try:
            stats[code] = _evaluate_table_stats(
                seq_bytes,
                train_bytes,
                code,
                min_orf_bp=int(getattr(thresholds, "min_orf_bp", 75)),
            )
        except Exception as exc:
            logger.debug("遗传密码表 %s 预估跳过: %s", code, exc)
            continue

    s11 = stats.get(11)
    if not s11:
        return default_code, False, stats

    best_code = default_code
    best_score = s11["cov"] * s11["mean_aa"]

    low_cov_11_ceiling = float(getattr(thresholds, "low_cov_11_ceiling", 0.78))
    min_cov_gain_with_low_11 = float(getattr(thresholds, "min_cov_gain_with_low_11", 0.08))
    min_cov_gain_standalone = float(getattr(thresholds, "min_cov_gain_standalone", 0.14))
    min_mean_aa_ratio = float(getattr(thresholds, "min_mean_aa_ratio", 1.45))

    for alt in (4, 15):
        sa = stats.get(alt)
        if not sa or sa["orfs"] == 0:
            continue
        cov_gain = sa["cov"] - s11["cov"]
        len_ratio = sa["mean_aa"] / max(1.0, s11["mean_aa"])
        has_truncation_evidence = (
            s11["cov"] < low_cov_11_ceiling and cov_gain >= min_cov_gain_with_low_11
        ) or (cov_gain >= min_cov_gain_standalone)
        if has_truncation_evidence and len_ratio >= min_mean_aa_ratio and sa["orfs"] < s11["orfs"]:
            sc_val = sa["cov"] * sa["mean_aa"]
            if sc_val > best_score:
                best_code = alt
                best_score = sc_val

    return best_code, (best_code != default_code), stats


def predict_orfs_pyrodigal(
    seq_str: str,
    *,
    contig_id: str = "contig_1",
    genetic_code: int = 11,
    min_orf_bp: int = 90,
) -> Optional[List[Dict[str, Any]]]:
    """
    使用本地 Pyrodigal 进行高精度基因预测；未安装 pyrodigal 时返回 None 供上层平滑回退。
    返回格式兼容 BuiltinAnnotator.find_orfs_in_sequence。
    """
    if pyrodigal is None:
        return None
    seq = (seq_str or "").strip().upper()
    n = len(seq)
    if n < max(30, min_orf_bp):
        return None

    seq_bytes = seq.encode("ascii", errors="replace")
    code = int(genetic_code)
    try:
        if n >= 20_000:
            train_bytes = seq_bytes * ((100_000 // n) + 1) if n < 100_000 else seq_bytes
            gf = pyrodigal.GeneFinder(meta=False, mask=True)
            gf.train(train_bytes, translation_table=cast(Any, code))
        elif code == 4 and METAGENOMIC_BINS_4 is not None:
            gf = pyrodigal.GeneFinder(meta=True, mask=True, metagenomic_bins=METAGENOMIC_BINS_4)
        elif code == 11 and METAGENOMIC_BINS_11 is not None:
            gf = pyrodigal.GeneFinder(meta=True, mask=True, metagenomic_bins=METAGENOMIC_BINS_11)
        else:
            train_bytes = seq_bytes * ((100_000 // n) + 1)
            gf = pyrodigal.GeneFinder(meta=False, mask=True)
            gf.train(train_bytes, translation_table=cast(Any, code))
        genes = gf.find_genes(seq_bytes)
    except Exception as exc:
        logger.debug("Pyrodigal ORF 预测回退 (%s): %s", code, exc)
        return None

    from Bio.Seq import Seq

    results: List[Dict[str, Any]] = []
    for g in genes:
        start_bp = int(g.begin)
        end_bp = int(g.end)
        length_bp = end_bp - start_bp + 1
        if length_bp < min_orf_bp:
            continue
        aa_seq = str(g.translate(translation_table=cast(Any, code))).rstrip("*").strip()
        if not aa_seq:
            continue
        strand = "+" if int(g.strand) >= 0 else "-"
        raw_nt = seq[max(0, start_bp - 1) : min(n, end_bp)]
        orf_nt = raw_nt if strand == "+" else str(Seq(raw_nt).reverse_complement())
        rbs_val = _coerce_float(getattr(g, "rbs_score", 0.0))
        conf_val = _coerce_float(getattr(g, "confidence", 0.0))
        score_val = conf_val if conf_val != 0.0 else rbs_val
        results.append(
            {
                "contig": contig_id,
                "start": start_bp,
                "end": end_bp,
                "strand": strand,
                "length_bp": length_bp,
                "nucleotide_seq": orf_nt,
                "translation": aa_seq,
                "length_aa": len(aa_seq),
                "protein_length_aa": len(aa_seq),
                "rbs_score": rbs_val,
                "confidence": conf_val,
                "score": score_val,
            }
        )
    results.sort(key=lambda item: (item["start"], item["end"]))
    return results
