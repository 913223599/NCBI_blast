# -*- coding: utf-8 -*-
"""
噬菌体 RBP 尾丝蛋白序列同源比对引擎 (`RbpHomologyService`):
- 主引擎：多核本地 NCBI `blastp` + `makeblastdb`（复用 `src.core.bio_runtime.blast_runner` 与 `get_safe_cpu_budget`）；
- 离线降级：无 BLAST+ 或离线测试环境自动切换纯 Python 氨基酸 4-mer Jaccard + C 端局部相似度；
- 嵌合结构域感知：显式拆分 N 端锚定域（前 45%）与 C 端受体结合域（后 55%），若仅 N 端保守则自动降权并标记 `n_term_only`；
- 增量缓存：结果持久化至 `biobank_rbp_homology_cache`，避免重复比对。
"""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from ....core.bio_runtime.blast_runner import prepare_short_db_target, run_blast_cli
from ....core.compat import get_short_path_name
from ....core.resource_guard import get_safe_cpu_budget
from .genomic_features import GenomicFeatureService

logger = logging.getLogger(__name__)

# N 端基板锚定域 vs C 端受体结合域（RBD）划分比例
N_TERM_RATIO = 0.45
C_TERM_MIN_COV_FOR_RECEPTOR = 0.30
N_TERM_ONLY_DISCOUNT = 0.45


def resolve_blastp_binaries() -> Tuple[Optional[str], Optional[str]]:
    """探测本机可用的 blastp 与 makeblastdb 可执行路径。"""
    try:
        from ....workbench.models.tool_config import ToolConfig

        bp = ToolConfig.resolve_bio_tool("blastp")
        mb = ToolConfig.resolve_bio_tool("makeblastdb")
        if bp and mb:
            return str(bp), str(mb)
    except Exception as exc:
        logger.debug("通过 ToolConfig 探测 BLAST+ 失败，回退 PATH 查找: %s", exc)
    bp_w = shutil.which("blastp")
    mb_w = shutil.which("makeblastdb")
    return (bp_w, mb_w) if (bp_w and mb_w) else (None, None)


def _kmer_set(seq: str, k: int = 4) -> Set[str]:
    if len(seq) < k:
        return {seq} if seq else set()
    return {seq[i : i + k] for i in range(len(seq) - k + 1)}


def _seq_segment_similarity(seq_a: str, seq_b: str) -> float:
    """计算两段蛋白序列的综合相似度（4-mer Jaccard + edlib/SequenceMatcher 局部一致率）。"""
    if not seq_a or not seq_b:
        return 0.0
    if seq_a == seq_b:
        return 1.0
    ka = _kmer_set(seq_a, 4)
    kb = _kmer_set(seq_b, 4)
    union = ka | kb
    jacc = (len(ka & kb) / len(union)) if union else 0.0

    align_sim = 0.0
    try:
        import edlib  # type: ignore[import-untyped]

        # 使用全局/中缀编辑距离近似局部一致性（限制长度避免超长耗时）
        sa = seq_a[:1200]
        sb = seq_b[:1200]
        res = edlib.align(sa, sb, mode="NW", task="distance")
        dist = int(res.get("editDistance", -1))
        if dist >= 0:
            align_sim = max(0.0, 1.0 - (dist / max(len(sa), len(sb), 1)))
    except Exception:
        align_sim = SequenceMatcher(None, seq_a[:800], seq_b[:800], autojunk=False).ratio()

    return max(0.0, min(1.0, 0.45 * jacc + 0.55 * align_sim))


def _score_rbp_pair_fallback(seq_a: str, seq_b: str) -> Dict[str, Any]:
    """纯 Python 离线降级单对 RBP 蛋白比对，显式区分 N 端与 C 端受体域。"""
    full_sim = _seq_segment_similarity(seq_a, seq_b)
    cut_a = int(len(seq_a) * N_TERM_RATIO)
    cut_b = int(len(seq_b) * N_TERM_RATIO)
    n_sim = _seq_segment_similarity(seq_a[:cut_a], seq_b[:cut_b])
    c_sim = _seq_segment_similarity(seq_a[cut_a:], seq_b[cut_b:])

    # C 端长度比与覆盖估计
    len_c_a = max(1, len(seq_a) - cut_a)
    len_c_b = max(1, len(seq_b) - cut_b)
    len_ratio_c = min(len_c_a, len_c_b) / max(len_c_a, len_c_b)
    c_term_cov = round(c_sim * len_ratio_c, 3)

    n_term_only = bool(n_sim >= 0.65 and c_sim < 0.35)
    c_term_matched = bool(c_sim >= 0.55 and not n_term_only)

    if n_term_only:
        combined = full_sim * N_TERM_ONLY_DISCOUNT
    else:
        combined = 0.35 * full_sim + 0.65 * c_sim

    return {
        "score": round(max(0.0, min(1.0, combined)), 4),
        "pident": round(max(full_sim, c_sim) * 100.0, 1),
        "c_term_cov": c_term_cov,
        "c_term_sim": round(c_sim, 4),
        "c_term_matched": c_term_matched,
        "n_term_only": n_term_only,
    }


def _score_blast_hsp_group(
    hsps: Sequence[Mapping[str, float]],
    qlen: int,
    slen: int,
) -> Dict[str, Any]:
    """将一对 RBP 蛋白的多条 BLASTP HSP 聚合为带 C 端受体域加权的综合同源分。"""
    q_c_start = max(1, int(qlen * N_TERM_RATIO) + 1)
    s_c_start = max(1, int(slen * N_TERM_RATIO) + 1)
    q_c_len = max(1, qlen - q_c_start + 1)
    s_c_len = max(1, slen - s_c_start + 1)

    q_covered: Set[int] = set()
    s_covered: Set[int] = set()
    q_c_covered: Set[int] = set()
    s_c_covered: Set[int] = set()

    weighted_ident_all = 0.0
    total_len_all = 0.0
    weighted_ident_c = 0.0
    total_len_c = 0.0
    best_pident = 0.0

    for hsp in hsps:
        pident = float(hsp["pident"])
        best_pident = max(best_pident, pident)
        qs, qe = int(min(hsp["qstart"], hsp["qend"])), int(max(hsp["qstart"], hsp["qend"]))
        ss, se = int(min(hsp["sstart"], hsp["send"])), int(max(hsp["sstart"], hsp["send"]))
        alen = max(1.0, float(hsp["length"]))

        q_covered.update(range(qs, qe + 1))
        s_covered.update(range(ss, se + 1))
        weighted_ident_all += (pident / 100.0) * alen
        total_len_all += alen

        c_q_lo, c_q_hi = max(qs, q_c_start), qe
        c_s_lo, c_s_hi = max(ss, s_c_start), se
        if c_q_hi >= c_q_lo:
            q_c_covered.update(range(c_q_lo, c_q_hi + 1))
        if c_s_hi >= c_s_lo:
            s_c_covered.update(range(c_s_lo, c_s_hi + 1))
        overlap_c = min(max(0, c_q_hi - c_q_lo + 1), max(0, c_s_hi - c_s_lo + 1))
        if overlap_c > 0:
            weighted_ident_c += (pident / 100.0) * overlap_c
            total_len_c += overlap_c

    full_cov = min(len(q_covered) / max(1, qlen), len(s_covered) / max(1, slen))
    full_ident = (weighted_ident_all / total_len_all) if total_len_all > 0 else 0.0
    full_sim = full_ident * full_cov

    c_cov = min(len(q_c_covered) / q_c_len, len(s_c_covered) / s_c_len)
    c_ident = (weighted_ident_c / total_len_c) if total_len_c > 0 else 0.0
    c_sim = c_ident * c_cov

    n_term_only = bool(full_cov >= 0.25 and c_cov < C_TERM_MIN_COV_FOR_RECEPTOR)
    c_term_matched = bool(c_cov >= C_TERM_MIN_COV_FOR_RECEPTOR and c_sim >= 0.40)

    if n_term_only:
        combined = full_sim * N_TERM_ONLY_DISCOUNT
    else:
        combined = 0.35 * full_sim + 0.65 * c_sim

    return {
        "score": round(max(0.0, min(1.0, combined)), 4),
        "pident": round(best_pident, 1),
        "c_term_cov": round(c_cov, 3),
        "c_term_sim": round(c_sim, 4),
        "c_term_matched": c_term_matched,
        "n_term_only": n_term_only,
    }


def _aggregate_phage_pair_rbp_scores(
    rbps_a: Sequence[Mapping[str, Any]],
    rbps_b: Sequence[Mapping[str, Any]],
    pair_scores: Mapping[Tuple[str, str], Dict[str, Any]],
) -> Dict[str, Any]:
    """将两株噬菌体的多条 RBP 蛋白两两比对结果聚合为单对噬菌体 RBP 同源摘要。"""
    if not rbps_a or not rbps_b:
        return {
            "rbp_score": 0.0,
            "best_pident": 0.0,
            "c_term_cov": 0.0,
            "c_term_matched": False,
            "n_term_only": False,
            "matched_pairs": [],
        }

    # 为每条 RBP 寻找对方的最佳匹配，并按 role_weight 加权汇总
    best_matches: List[Dict[str, Any]] = []
    weighted_sum = 0.0
    weight_total = 0.0

    for ra in rbps_a:
        la = str(ra["locus_tag"])
        wa = float(ra.get("role_weight") or 1.0)
        best_b: Optional[Tuple[Dict[str, Any], Mapping[str, Any]]] = None
        for rb in rbps_b:
            lb = str(rb["locus_tag"])
            sc = pair_scores.get((la, lb)) or pair_scores.get((lb, la))
            if not sc:
                continue
            if best_b is None or sc["score"] > best_b[0]["score"]:
                best_b = (sc, rb)
        if best_b is not None and best_b[0]["score"] > 0.0:
            sc_info, rb_hit = best_b
            w = max(wa, float(rb_hit.get("role_weight") or 1.0))
            weighted_sum += w * sc_info["score"]
            weight_total += w
            best_matches.append(
                {
                    "query_locus": la,
                    "subject_locus": str(rb_hit["locus_tag"]),
                    "score": sc_info["score"],
                    "pident": sc_info["pident"],
                    "c_term_cov": sc_info["c_term_cov"],
                    "c_term_matched": sc_info["c_term_matched"],
                    "n_term_only": sc_info["n_term_only"],
                }
            )

    if not best_matches or weight_total <= 0.0:
        return {
            "rbp_score": 0.0,
            "best_pident": 0.0,
            "c_term_cov": 0.0,
            "c_term_matched": False,
            "n_term_only": False,
            "matched_pairs": [],
        }

    best_matches.sort(key=lambda m: (-float(m["score"]), -float(m["pident"])))
    top = best_matches[0]
    agg_score = max(float(top["score"]), weighted_sum / weight_total)
    any_c_matched = any(bool(m["c_term_matched"]) for m in best_matches)
    all_n_only = all(bool(m["n_term_only"]) for m in best_matches)

    return {
        "rbp_score": round(max(0.0, min(1.0, agg_score)), 4),
        "best_pident": round(float(top["pident"]), 1),
        "c_term_cov": round(float(top["c_term_cov"]), 3),
        "c_term_matched": any_c_matched,
        "n_term_only": all_n_only and not any_c_matched,
        "matched_pairs": best_matches[:4],
    }


def _run_blastp_matrix(
    blastp_bin: str,
    makeblastdb_bin: str,
    query_entries: Sequence[Tuple[str, str]],
    subject_entries: Sequence[Tuple[str, str]],
) -> Optional[Dict[Tuple[str, str], Dict[str, Any]]]:
    """执行多核本地 BLASTP 并解析 C 端加权得分；任何系统异常返回 None 以触发离线降级。"""
    if not query_entries or not subject_entries:
        return {}
    threads = get_safe_cpu_budget(reserve_cores=2, max_cap=12)
    qlen_map = {qid: len(seq) for qid, seq in query_entries}
    slen_map = {sid: len(seq) for sid, seq in subject_entries}

    with tempfile.TemporaryDirectory(prefix="biobank_rbp_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        q_faa = tmp_dir / "query.faa"
        s_faa = tmp_dir / "subject.faa"
        db_prefix = tmp_dir / "rbp_db"
        out_tsv = tmp_dir / "hits.tsv"

        q_faa.write_text("".join(f">{qid}\n{seq}\n" for qid, seq in query_entries), encoding="utf-8")
        s_faa.write_text("".join(f">{sid}\n{seq}\n" for sid, seq in subject_entries), encoding="utf-8")

        mk_res = run_blast_cli(
            makeblastdb_bin,
            ["-in", get_short_path_name(str(s_faa)), "-dbtype", "prot", "-out", get_short_path_name(str(db_prefix))],
            cwd=tmp_dir,
            timeout=60.0,
            check=False,
        )
        if mk_res.returncode != 0:
            return None

        short_db_dir, db_name = prepare_short_db_target(db_prefix)
        bp_res = run_blast_cli(
            blastp_bin,
            [
                "-query",
                get_short_path_name(str(q_faa)),
                "-db",
                db_name,
                "-out",
                get_short_path_name(str(out_tsv)),
                "-outfmt",
                "6 qseqid sseqid pident length qstart qend sstart send qlen slen evalue bitscore",
                "-evalue",
                "1e-4",
                "-max_target_seqs",
                "50",
                "-num_threads",
                str(threads),
            ],
            cwd=short_db_dir,
            timeout=180.0,
            check=False,
        )
        if bp_res.returncode != 0 or not out_tsv.is_file():
            return None

        hsp_groups: Dict[Tuple[str, str], List[Dict[str, float]]] = {}
        with out_tsv.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                cols = line.strip().split("\t")
                if len(cols) < 12:
                    continue
                qid, sid = cols[0], cols[1]
                try:
                    hsp_groups.setdefault((qid, sid), []).append(
                        {
                            "pident": float(cols[2]),
                            "length": float(cols[3]),
                            "qstart": float(cols[4]),
                            "qend": float(cols[5]),
                            "sstart": float(cols[6]),
                            "send": float(cols[7]),
                        }
                    )
                except ValueError:
                    continue

    scored: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for (qid, sid), hsps in hsp_groups.items():
        scored[(qid, sid)] = _score_blast_hsp_group(hsps, qlen_map.get(qid, 1), slen_map.get(sid, 1))
    return scored


class RbpHomologyService:
    """噬菌体 RBP 序列同源比对与增量缓存服务。"""

    def __init__(
        self,
        feature_service: Optional[GenomicFeatureService] = None,
        *,
        prefer_blast: bool = True,
    ) -> None:
        self.feature_service = feature_service or GenomicFeatureService()
        self.prefer_blast = prefer_blast

    def detect_engine(self) -> Tuple[str, Optional[str], Optional[str]]:
        if self.prefer_blast:
            bp, mb = resolve_blastp_binaries()
            if bp and mb:
                return "blastp", bp, mb
        return "kmer_fallback", None, None

    @staticmethod
    def _canonical_pair(pid_a: str, pid_b: str) -> Tuple[str, str]:
        return (pid_a, pid_b) if pid_a <= pid_b else (pid_b, pid_a)

    def sync_pairwise_homology(self, *, force_refresh: bool = False) -> Dict[str, Any]:
        """增量计算并缓存全部已提取 RBP 噬菌体之间的两两同源相似度。"""
        all_feats = self.feature_service.get_all_cached_features()
        phage_feats = {sid: f for sid, f in all_feats.items() if f.get("rbp_proteins")}
        engine, bp_bin, mb_bin = self.detect_engine()
        phage_ids = sorted(phage_feats.keys())

        if len(phage_ids) < 2:
            return {
                "engine": engine,
                "phages_with_rbp": len(phage_ids),
                "computed_pairs": 0,
                "reused_cached": 0,
                "homology_pairs_cached": len(self.get_all_cached_pairs()),
            }

        existing = self._load_cached_signatures(engine)
        needed_pairs: List[Tuple[str, str, str]] = []
        reused = 0
        for i in range(len(phage_ids)):
            for j in range(i + 1, len(phage_ids)):
                pa, pb = self._canonical_pair(phage_ids[i], phage_ids[j])
                sig_pair = f"{phage_feats[pa]['source_signature']}|{phage_feats[pb]['source_signature']}"
                if not force_refresh and existing.get((pa, pb)) == sig_pair:
                    reused += 1
                    continue
                needed_pairs.append((pa, pb, sig_pair))

        if not needed_pairs:
            return {
                "engine": engine,
                "phages_with_rbp": len(phage_ids),
                "computed_pairs": 0,
                "reused_cached": reused,
                "homology_pairs_cached": len(self.get_all_cached_pairs()),
            }

        # 收集涉及比对的全部 RBP 蛋白序列
        involved_phages = {pa for pa, _, _ in needed_pairs} | {pb for _, pb, _ in needed_pairs}
        prot_entries: List[Tuple[str, str]] = []
        for pid in sorted(involved_phages):
            for rbp in phage_feats[pid]["rbp_proteins"]:
                prot_entries.append((f"{pid}::{rbp['locus_tag']}", str(rbp["seq_aa"])))

        raw_prot_scores: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None
        actual_engine = engine
        if engine == "blastp" and bp_bin and mb_bin:
            raw_prot_scores = _run_blastp_matrix(bp_bin, mb_bin, prot_entries, prot_entries)
            if raw_prot_scores is None:
                actual_engine = "kmer_fallback"

        now_iso = datetime.now(timezone.utc).isoformat()
        rows_to_save: List[Tuple[Any, ...]] = []
        for pa, pb, sig_pair in needed_pairs:
            rbps_a = phage_feats[pa]["rbp_proteins"]
            rbps_b = phage_feats[pb]["rbp_proteins"]
            pair_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for ra in rbps_a:
                ka = f"{pa}::{ra['locus_tag']}"
                for rb in rbps_b:
                    kb = f"{pb}::{rb['locus_tag']}"
                    if raw_prot_scores is not None:
                        s_ab = raw_prot_scores.get((ka, kb))
                        s_ba = raw_prot_scores.get((kb, ka))
                        best = s_ab if (s_ab and (not s_ba or s_ab["score"] >= s_ba["score"])) else s_ba
                        if best:
                            pair_map[(str(ra["locus_tag"]), str(rb["locus_tag"]))] = best
                    else:
                        pair_map[(str(ra["locus_tag"]), str(rb["locus_tag"]))] = _score_rbp_pair_fallback(
                            str(ra["seq_aa"]), str(rb["seq_aa"])
                        )
            agg = _aggregate_phage_pair_rbp_scores(rbps_a, rbps_b, pair_map)
            rows_to_save.append(
                (
                    pa,
                    pb,
                    actual_engine,
                    sig_pair,
                    agg["rbp_score"],
                    agg["best_pident"],
                    agg["c_term_cov"],
                    1 if agg["c_term_matched"] else 0,
                    1 if agg["n_term_only"] else 0,
                    json.dumps(agg["matched_pairs"], ensure_ascii=False),
                    now_iso,
                )
            )

        with closing(sqlite3.connect(self.feature_service.bridge.strain_db_path)) as conn:
            conn.executemany(
                """
                INSERT INTO biobank_rbp_homology_cache (
                    phage_a_id, phage_b_id, engine, signature_pair, rbp_score,
                    best_pident, c_term_cov, c_term_matched, n_term_only, matched_pairs_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(phage_a_id, phage_b_id, engine) DO UPDATE SET
                    signature_pair = excluded.signature_pair,
                    rbp_score = excluded.rbp_score,
                    best_pident = excluded.best_pident,
                    c_term_cov = excluded.c_term_cov,
                    c_term_matched = excluded.c_term_matched,
                    n_term_only = excluded.n_term_only,
                    matched_pairs_json = excluded.matched_pairs_json,
                    updated_at = excluded.updated_at
                """,
                rows_to_save,
            )
            conn.commit()

        return {
            "engine": actual_engine,
            "phages_with_rbp": len(phage_ids),
            "computed_pairs": len(rows_to_save),
            "reused_cached": reused,
            "homology_pairs_cached": len(self.get_all_cached_pairs()),
        }

    def _load_cached_signatures(self, engine: str) -> Dict[Tuple[str, str], str]:
        rows = self.feature_service.bridge._query_existing_db(
            self.feature_service.bridge.strain_db_path,
            "biobank_rbp_homology_cache",
            "SELECT phage_a_id, phage_b_id, signature_pair FROM biobank_rbp_homology_cache WHERE engine = ?",
            [engine],
        )
        return {(str(r["phage_a_id"]), str(r["phage_b_id"])): str(r["signature_pair"] or "") for r in rows}

    @staticmethod
    def _hydrate_cache_row(row: sqlite3.Row) -> Dict[str, Any]:
        try:
            mp = json.loads(row["matched_pairs_json"] or "[]")
            if not isinstance(mp, list):
                mp = []
        except Exception:
            mp = []
        return {
            "phage_a_id": str(row["phage_a_id"]),
            "phage_b_id": str(row["phage_b_id"]),
            "engine": str(row["engine"]),
            "rbp_score": float(row["rbp_score"] or 0.0),
            "best_pident": float(row["best_pident"] or 0.0),
            "c_term_cov": float(row["c_term_cov"] or 0.0),
            "c_term_matched": bool(row["c_term_matched"]),
            "n_term_only": bool(row["n_term_only"]),
            "matched_pairs": mp,
            "updated_at": row["updated_at"],
        }

    def get_pair_homology(self, phage_a_id: str, phage_b_id: str) -> Optional[Dict[str, Any]]:
        pa, pb = self._canonical_pair(phage_a_id, phage_b_id)
        rows = self.feature_service.bridge._query_existing_db(
            self.feature_service.bridge.strain_db_path,
            "biobank_rbp_homology_cache",
            """
            SELECT * FROM biobank_rbp_homology_cache
            WHERE phage_a_id = ? AND phage_b_id = ?
            ORDER BY CASE WHEN engine = 'blastp' THEN 0 ELSE 1 END, updated_at DESC
            LIMIT 1
            """,
            [pa, pb],
        )
        return self._hydrate_cache_row(rows[0]) if rows else None

    def get_all_cached_pairs(self) -> Dict[Tuple[str, str], Dict[str, Any]]:
        rows = self.feature_service.bridge._query_existing_db(
            self.feature_service.bridge.strain_db_path,
            "biobank_rbp_homology_cache",
            """
            SELECT * FROM biobank_rbp_homology_cache
            ORDER BY CASE WHEN engine = 'blastp' THEN 0 ELSE 1 END, updated_at DESC
            """,
            [],
        )
        out: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for row in rows:
            key = self._canonical_pair(str(row["phage_a_id"]), str(row["phage_b_id"]))
            if key not in out:
                out[key] = self._hydrate_cache_row(row)
        return out

    def compare_query_against_library(
        self,
        query_rbps: Sequence[Mapping[str, Any]],
        reference_features: Mapping[str, Mapping[str, Any]],
        *,
        exclude_sample_id: Optional[str] = None,
    ) -> Tuple[str, Dict[str, Dict[str, Any]]]:
        """将任意查询噬菌体（含未建档新测序任务）的 RBP 序列与库内参考噬菌体批量比对。"""
        if not query_rbps or not reference_features:
            engine, _, _ = self.detect_engine()
            return engine, {}

        engine, bp_bin, mb_bin = self.detect_engine()
        q_entries = [(f"Q::{r['locus_tag']}", str(r["seq_aa"])) for r in query_rbps if r.get("seq_aa")]
        s_entries: List[Tuple[str, str]] = []
        valid_refs: Dict[str, Sequence[Mapping[str, Any]]] = {}
        for rid, feat in reference_features.items():
            if exclude_sample_id and rid == exclude_sample_id:
                continue
            rbps = feat.get("rbp_proteins") or []
            if not rbps:
                continue
            valid_refs[rid] = rbps
            for r in rbps:
                if r.get("seq_aa"):
                    s_entries.append((f"{rid}::{r['locus_tag']}", str(r["seq_aa"])))

        if not q_entries or not s_entries:
            return engine, {}

        raw_scores: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None
        actual_engine = engine
        if engine == "blastp" and bp_bin and mb_bin:
            raw_scores = _run_blastp_matrix(bp_bin, mb_bin, q_entries, s_entries)
            if raw_scores is None:
                actual_engine = "kmer_fallback"

        results: Dict[str, Dict[str, Any]] = {}
        for rid, ref_rbps in valid_refs.items():
            pair_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for qr in query_rbps:
                kq = f"Q::{qr['locus_tag']}"
                for rr in ref_rbps:
                    kr = f"{rid}::{rr['locus_tag']}"
                    if raw_scores is not None:
                        hit = raw_scores.get((kq, kr))
                        if hit:
                            pair_map[(str(qr["locus_tag"]), str(rr["locus_tag"]))] = hit
                    else:
                        pair_map[(str(qr["locus_tag"]), str(rr["locus_tag"]))] = _score_rbp_pair_fallback(
                            str(qr["seq_aa"]), str(rr["seq_aa"])
                        )
            agg = _aggregate_phage_pair_rbp_scores(query_rbps, ref_rbps, pair_map)
            if agg["rbp_score"] > 0.0:
                results[rid] = agg
        return actual_engine, results
