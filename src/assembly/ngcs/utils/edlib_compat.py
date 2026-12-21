# -*- coding: utf-8 -*-
"""
NGCS 序列编辑距离统一兼容层（惰性加载 + 真实 Biopython 回退，禁止假返回 0 距离）。
"""
from __future__ import annotations

import importlib
from typing import Any, Dict, List, Optional, Tuple


class _PairwiseAlignerFallback:
    """缺失 C 扩展 edlib 时使用 Biopython PairwiseAligner 计算真实有限窗口编辑距离。"""

    MAX_DP_CELLS = 5_000_000

    def __init__(self) -> None:
        try:
            self._bio_align = importlib.import_module("Bio.Align")
        except (ImportError, ModuleNotFoundError) as exc:
            raise RuntimeError(
                "edlib is required for sequence alignment (Biopython PairwiseAligner fallback unavailable)."
            ) from exc

    @staticmethod
    def _encode_cigar_run(ops: List[str], op: str, count: int) -> None:
        if count > 0:
            ops.append(f"{count}{op}")

    def _make_cigar(self, query: str, target: str, aligned: Any) -> Tuple[str, int, int, int]:
        q_blocks, t_blocks = aligned[0], aligned[1]
        if len(q_blocks) == 0 or len(t_blocks) == 0:
            return "", 0, 0, len(query)
        q_pos = int(q_blocks[0][0])
        t_pos = int(t_blocks[0][0])
        t_start = t_pos
        t_end = int(t_blocks[-1][1]) - 1
        ops: List[str] = []
        ed = 0

        for (qs, qe), (ts, te) in zip(q_blocks, t_blocks):
            qs_i, qe_i, ts_i, te_i = int(qs), int(qe), int(ts), int(te)
            if qs_i > q_pos:
                ins = qs_i - q_pos
                self._encode_cigar_run(ops, "I", ins)
                ed += ins
            if ts_i > t_pos:
                dele = ts_i - t_pos
                self._encode_cigar_run(ops, "D", dele)
                ed += dele
            seg_len = min(qe_i - qs_i, te_i - ts_i)
            ed += self._append_block_matches(ops, query, target, qs_i, ts_i, seg_len)
            q_pos, t_pos = qe_i, te_i

        return "".join(ops), t_start, t_end, ed

    def _append_block_matches(
        self,
        ops: List[str],
        query: str,
        target: str,
        qs_i: int,
        ts_i: int,
        seg_len: int,
    ) -> int:
        ed = 0
        run_op = ""
        run_len = 0
        for offset in range(seg_len):
            is_match = query[qs_i + offset].upper() == target[ts_i + offset].upper()
            op = "=" if is_match else "X"
            if not is_match:
                ed += 1
            if op == run_op:
                run_len += 1
            else:
                self._encode_cigar_run(ops, run_op, run_len)
                run_op, run_len = op, 1
        self._encode_cigar_run(ops, run_op, run_len)
        return ed

    @staticmethod
    def _configure_mode_scores(aligner: Any, mode: str) -> None:
        use_new_api = hasattr(aligner, "left_insertion_score")
        if mode == "HW":
            if use_new_api:
                aligner.left_insertion_score = 0.0
                aligner.right_insertion_score = 0.0
                aligner.left_deletion_score = -1.0
                aligner.right_deletion_score = -1.0
            else:
                aligner.target_left_gap_score = 0.0
                aligner.target_right_gap_score = 0.0
                aligner.query_left_gap_score = -1.0
                aligner.query_right_gap_score = -1.0
        elif mode == "SHW":
            if use_new_api:
                aligner.left_insertion_score = 0.0
                aligner.right_insertion_score = 0.0
                aligner.left_deletion_score = -1.0
                aligner.right_deletion_score = 0.0
            else:
                aligner.target_left_gap_score = 0.0
                aligner.target_right_gap_score = 0.0
                aligner.query_left_gap_score = -1.0
                aligner.query_right_gap_score = 0.0
        else:
            aligner.end_gap_score = -1.0

    @staticmethod
    def _handle_empty_inputs(len_q: int, len_t: int, mode: str, task: str, k: int) -> Optional[Dict[str, Any]]:
        if len_q == 0 and len_t == 0:
            return {
                "editDistance": 0,
                "locations": [(0, -1)] if task != "distance" else None,
                "cigar": "" if task == "path" else None,
            }
        if len_q == 0:
            dist = 0 if mode in ("HW", "SHW") else len_t
            if k >= 0 and dist > k:
                return {"editDistance": -1, "locations": None, "cigar": None}
            return {
                "editDistance": dist,
                "locations": [(0, 0)] if task != "distance" else None,
                "cigar": f"{dist}D" if task == "path" and dist > 0 else ("" if task == "path" else None),
            }
        if len_t == 0:
            if k >= 0 and len_q > k:
                return {"editDistance": -1, "locations": None, "cigar": None}
            return {
                "editDistance": len_q,
                "locations": [(0, 0)] if task != "distance" else None,
                "cigar": f"{len_q}I" if task == "path" else None,
            }
        return None

    def align(
        self,
        query: str,
        target: str,
        mode: str = "NW",
        task: str = "distance",
        k: int = -1,
    ) -> Dict[str, Any]:
        len_q, len_t = len(query), len(target)
        empty_res = self._handle_empty_inputs(len_q, len_t, mode, task, k)
        if empty_res is not None:
            return empty_res
        if len_q * len_t > self.MAX_DP_CELLS:
            raise RuntimeError(
                f"edlib is required for aligning large sequences ({len_q} x {len_t} exceeds fallback limit)."
            )

        aligner = self._bio_align.PairwiseAligner()
        aligner.mode = "global"
        aligner.match_score = 0.0
        aligner.mismatch_score = -1.0
        aligner.open_gap_score = -1.0
        aligner.extend_gap_score = -1.0
        self._configure_mode_scores(aligner, mode)

        q_u, t_u = query.upper(), target.upper()
        if task == "distance":
            dist = max(0, int(round(-float(aligner.score(t_u, q_u)))))
            if k >= 0 and dist > k:
                return {"editDistance": -1, "locations": None, "cigar": None}
            return {"editDistance": dist, "locations": None, "cigar": None}

        alignments = aligner.align(t_u, q_u)
        if len(alignments) == 0:
            return {"editDistance": -1, "locations": None, "cigar": None}
        aln = alignments[0]
        dist = max(0, int(round(-float(aln.score))))
        if k >= 0 and dist > k:
            return {"editDistance": -1, "locations": None, "cigar": None}

        t_blocks, q_blocks = aln.aligned[0], aln.aligned[1]
        if len(t_blocks) == 0:
            t_start, t_end = 0, 0
        else:
            t_start = int(t_blocks[0][0])
            t_end = int(t_blocks[-1][1]) - 1
            if mode == "NW":
                t_start, t_end = 0, len_t - 1
            elif mode == "HW":
                t_start = max(0, t_start - int(q_blocks[0][0]))
                t_end = min(len_t - 1, t_end + (len_q - int(q_blocks[-1][1])))

        cigar: Optional[str] = None
        if task == "path":
            cigar, _, _, _ = self._make_cigar(q_u, t_u, (q_blocks, t_blocks))
        return {"editDistance": dist, "locations": [(t_start, t_end)], "cigar": cigar}


def _load_edlib() -> Any:
    try:
        return importlib.import_module("edlib")
    except (ImportError, ModuleNotFoundError):
        return _PairwiseAlignerFallback()


class _LazyEdlibProxy:
    """惰性代理对象：保证模块导入期零重型依赖失败，首次调用 align 时解析后端。"""

    def __init__(self) -> None:
        self._impl: Optional[Any] = None

    def _get_impl(self) -> Any:
        if self._impl is None:
            self._impl = _load_edlib()
        return self._impl

    def align(
        self,
        query: str,
        target: str,
        mode: str = "NW",
        task: str = "distance",
        k: int = -1,
    ) -> Dict[str, Any]:
        return self._get_impl().align(query, target, mode=mode, task=task, k=k)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get_impl(), name)


edlib = _LazyEdlibProxy()
