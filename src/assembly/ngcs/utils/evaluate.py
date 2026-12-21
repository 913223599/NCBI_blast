# -*- coding: utf-8 -*-
"""NGCS 组装参考比对评估工具（环形移位不变性）。"""
from __future__ import annotations

import glob
import os
import re
from typing import Any, Dict

from src.assembly.ngcs.utils.edlib_compat import edlib


def _safe_get_int(d: Any, key: str, default: int = -1) -> int:
    if isinstance(d, dict):
        val = d.get(key)
        if isinstance(val, int):
            return val
        if isinstance(val, (str, float)):
            try:
                return int(val)
            except (ValueError, TypeError):
                return default
    return default


def _safe_get_str(d: Any, key: str, default: str = "") -> str:
    if isinstance(d, dict):
        val = d.get(key)
        if isinstance(val, str):
            return val
        if val is not None:
            return str(val)
    return default


def reverse_complement(seq: str) -> str:
    trans = str.maketrans("ACGTNacgtn", "TGCANtgcan")
    return seq.translate(trans)[::-1]


def circular_shift_align(query_seq: str, ref_seq: str) -> Dict[str, Any]:
    """在 S^1 环形移位不变性下评估组装序列相对参考序列的一致率。"""
    ref_len = len(ref_seq)
    qry_len = len(query_seq)
    if ref_len == 0 or qry_len == 0:
        return {
            "identity_percent": 0.0,
            "edit_distance": -1,
            "strand": "+",
            "matches": 0,
            "mismatches": 0,
            "insertions": 0,
            "deletions": 0,
            "length_recovery_percent": 0.0,
        }

    ref_double = ref_seq + ref_seq
    k_bound = max(100, int(qry_len * 0.30))
    res_f = edlib.align(query_seq, ref_double, mode="HW", task="path", k=k_bound)
    res_r = edlib.align(reverse_complement(query_seq), ref_double, mode="HW", task="path", k=k_bound)

    ed_f = _safe_get_int(res_f, "editDistance", -1)
    ed_r = _safe_get_int(res_r, "editDistance", -1)
    best_res = res_r if (ed_r != -1 and (ed_f == -1 or ed_r < ed_f)) else res_f
    strand = "-" if best_res is res_r else "+"
    best_ed = _safe_get_int(best_res, "editDistance", -1)
    cigar_str = _safe_get_str(best_res, "cigar", "")

    if best_ed == -1 or not cigar_str:
        if abs(qry_len - ref_len) > 100000:
            diff = abs(qry_len - ref_len)
            return {
                "identity_percent": max(0.0, round((1.0 - diff / max(ref_len, qry_len)) * 100.0, 4)),
                "edit_distance": diff,
                "strand": "+",
                "matches": 0,
                "mismatches": diff,
                "insertions": 0,
                "deletions": 0,
                "length_recovery_percent": round(qry_len / ref_len * 100.0, 2),
            }
        res_direct = edlib.align(query_seq, ref_seq, mode="NW", task="path", k=int(max(ref_len, qry_len) * 0.5))
        dir_ed = _safe_get_int(res_direct, "editDistance", -1)
        ed: int = dir_ed if dir_ed != -1 else max(ref_len, qry_len)
        return {
            "identity_percent": max(0.0, round((1.0 - float(ed) / max(ref_len, qry_len)) * 100.0, 4)),
            "edit_distance": ed,
            "strand": "+",
            "matches": 0,
            "mismatches": ed,
            "insertions": 0,
            "deletions": 0,
            "length_recovery_percent": round(qry_len / ref_len * 100.0, 2),
        }

    ops = re.findall(r"(\d+)([=XIDM])", cigar_str)
    matches = sum(int(cnt) for cnt, op in ops if op in ("=", "M"))
    mismatches = sum(int(cnt) for cnt, op in ops if op == "X")
    insertions = sum(int(cnt) for cnt, op in ops if op == "I")
    deletions = sum(int(cnt) for cnt, op in ops if op == "D")
    total_aligned = matches + mismatches + insertions + deletions
    ident = (matches / max(1, total_aligned)) * 100.0 if total_aligned > 0 else 0.0

    return {
        "identity_percent": round(ident, 4),
        "edit_distance": best_ed,
        "strand": strand,
        "matches": matches,
        "mismatches": mismatches,
        "insertions": insertions,
        "deletions": deletions,
        "length_recovery_percent": round(qry_len / ref_len * 100.0, 2),
    }


def load_gold_standards(gold_path: str) -> Dict[str, Dict[str, str]]:
    records: Dict[str, Dict[str, str]] = {}
    if not os.path.exists(gold_path):
        return records

    if os.path.isfile(gold_path):
        fasta_files = [gold_path]
    else:
        fasta_files = (
            glob.glob(os.path.join(gold_path, "*.fasta"))
            + glob.glob(os.path.join(gold_path, "*.fa"))
            + glob.glob(os.path.join(gold_path, "*.fna"))
        )

    for fpath in fasta_files:
        cur_header = ""
        cur_seq: list[str] = []
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line.startswith(">"):
                    if cur_header and cur_seq:
                        records[cur_header] = {"name": cur_header, "sequence": "".join(cur_seq).upper(), "file": fpath}
                    cur_header = line[1:].split()[0]
                    cur_seq = []
                else:
                    cur_seq.append(line)
            if cur_header and cur_seq:
                records[cur_header] = {"name": cur_header, "sequence": "".join(cur_seq).upper(), "file": fpath}
    return records
