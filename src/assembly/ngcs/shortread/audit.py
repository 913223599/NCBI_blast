# -*- coding: utf-8 -*-
# NGCS Short-Read Package: Intrinsic Physical Concordance & Back-Mapping Audit

import gzip

import numpy as np

from src.assembly.ngcs.utils.edlib_compat import edlib


def reverse_complement(seq: str) -> str:
    tbl = str.maketrans("ACGTNacgtn", "TGCANtgcan")
    return seq.translate(tbl)[::-1]


def audit_shortread_assembly(
    scaffolds: list,
    fq1_path: str,
    fq2_path: str,
    max_check_reads: int = 50000,
) -> dict:
    """
    Performs first-principles physical concordance & back-mapping audit without reference genome.
    """
    if not scaffolds:
        return {"back_map_rate": 0.0, "total_checked": 0}

    primary_seq = scaffolds[0]["sequence"]
    n_checked = 0
    n_mapped = 0
    insert_sizes = []

    open_fn1 = gzip.open if fq1_path.endswith(".gz") else open
    open_fn2 = gzip.open if fq2_path.endswith(".gz") else open

    with (
        open_fn1(fq1_path, "rt", encoding="utf-8", errors="ignore") as f1,
        open_fn2(fq2_path, "rt", encoding="utf-8", errors="ignore") as f2,
    ):
        while n_checked < max_check_reads:
            h1, s1, _, _ = f1.readline(), f1.readline().strip(), f1.readline(), f1.readline()
            h2, s2, _, _ = f2.readline(), f2.readline().strip(), f2.readline(), f2.readline()
            if not h1 or not h2:
                break
            n_checked += 1

            r1 = edlib.align(s1, primary_seq, mode="HW", task="locations")
            if r1["editDistance"] != -1 and r1["editDistance"] <= len(s1) * 0.05:
                n_mapped += 1
                p1 = r1["locations"][0][0]
                rc_s2 = reverse_complement(s2)
                r2 = edlib.align(rc_s2, primary_seq, mode="HW", task="locations")
                if r2["editDistance"] != -1 and r2["editDistance"] <= len(s2) * 0.05:
                    p2 = r2["locations"][0][0]
                    isize = abs(p2 - p1) + len(s2)
                    if 100 <= isize <= 1000:
                        insert_sizes.append(isize)

    map_rate = (n_mapped / max(1, n_checked)) * 100
    mean_is = float(np.mean(insert_sizes)) if insert_sizes else 0.0
    std_is = float(np.std(insert_sizes)) if insert_sizes else 0.0

    return {
        "back_map_rate": map_rate,
        "n_checked": n_checked,
        "n_mapped": n_mapped,
        "mean_insert_size": mean_is,
        "std_insert_size": std_is,
        "concordant_pairs": len(insert_sizes),
    }
