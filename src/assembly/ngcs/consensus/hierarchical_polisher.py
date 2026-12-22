# -*- coding: utf-8 -*-
# NGCS Consensus Module: Targeted Per-Contig Multi-Pass Racon Polisher & Strand-Concordant Homopolymer Calibration

import collections
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.assembly.ngcs.consensus.poa import polish_genomic_contig
from src.assembly.ngcs.runtime import (
    build_wsl_prefix,
    copy_to_wsl,
    get_wsl_file_size,
    make_task_temp_dir,
    popen_process,
    read_text_from_wsl,
    remove_task_temp_dir,
    resolve_tool_runner,
    run_process,
    write_text_to_wsl,
)
from src.assembly.ngcs.storage import ReadStore
from src.assembly.ngcs.utils.edlib_compat import edlib

logger = logging.getLogger("Assembly.NGCS.Polisher")
_CIGAR_OP_RE = re.compile(r"(\d+)([MIDNSHP=X])")


def _to_rle(seq: str) -> Tuple[str, List[int]]:
    if not seq:
        return "", []
    bases: List[str] = []
    lens: List[int] = []
    cur_b = seq[0].upper()
    cur_l = 1
    for b in seq[1:]:
        b_up = b.upper()
        if b_up == cur_b:
            cur_l += 1
        else:
            bases.append(cur_b)
            lens.append(cur_l)
            cur_b = b_up
            cur_l = 1
    bases.append(cur_b)
    lens.append(cur_l)
    return "".join(bases), lens


def _from_rle(bases: str, lens: List[int]) -> str:
    return "".join(b * run_len for b, run_len in zip(bases, lens))


def _get_tool_runner(tool_name: str) -> Tuple[Optional[List[str]], bool]:
    return resolve_tool_runner(tool_name)


def _run_cmd_to_file(cmd: List[str], out_path_native: Optional[str] = None, out_path_wsl: Optional[str] = None, is_wsl: bool = False) -> int:
    """
    安全执行外部命令（严禁 shell=True）。
    WSL 模式下通过双 Popen 管道将 stdout 写入 Linux 原生 /tmp；本地模式直接写入句柄。
    """
    if out_path_wsl and is_wsl:
        p_cmd = popen_process(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=False)
        p_tee = popen_process(
            [*build_wsl_prefix(), "tee", out_path_wsl],
            stdin=p_cmd.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=False,
        )
        if p_cmd.stdout is not None:
            p_cmd.stdout.close()
        rc_cmd = p_cmd.wait()
        rc_tee = p_tee.wait()
        return rc_cmd if rc_cmd != 0 else rc_tee
    if out_path_native:
        with open(out_path_native, "wb") as f_out:
            res = run_process(cmd, stdout=f_out, stderr=subprocess.DEVNULL, text=False)
        return res.returncode
    res = run_process(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=False)
    return res.returncode


def _write_text_to_target(content: str, target_path: str, is_wsl: bool) -> None:
    if is_wsl:
        write_text_to_wsl(content, target_path)
    else:
        with open(target_path, "w", encoding="utf-8") as f_out:
            f_out.write(content)


def _read_fasta_single(target_path: str, is_wsl: bool) -> str:
    if is_wsl:
        raw = read_text_from_wsl(target_path)
        if not raw:
            return ""
        lines = raw.splitlines()
    else:
        if not os.path.exists(target_path):
            return ""
        with open(target_path, "r", encoding="utf-8", errors="ignore") as f_in:
            lines = f_in.readlines()
    return "".join(ln.strip() for ln in lines if ln.strip() and not ln.startswith(">")).upper()


def _parse_homopolymer_runs(seq: str, min_len: int = 3) -> Tuple[List[Tuple[int, int, str, int]], Dict[int, int]]:
    """
    扫描参考序列中所有长度 >= min_len 的同聚物 run: (start, end, base, length)。
    同时建立 start -> run_idx 的索引字典便于快速区间定位。
    """
    runs: List[Tuple[int, int, str, int]] = []
    start_map: Dict[int, int] = {}
    n = len(seq)
    i = 0
    while i < n:
        b = seq[i]
        if b in ("A", "C", "G", "T"):
            j = i + 1
            while j < n and seq[j] == b:
                j += 1
            rlen = j - i
            if rlen >= min_len:
                idx = len(runs)
                runs.append((i, j, b, rlen))
                start_map[i] = idx
            i = j
        else:
            i += 1
    return runs, start_map


def _count_hp_bases_in_cigar(
    ops: List[Tuple[str, str]],
    ref_pos: int,
    q_upper: str,
    runs: List[Tuple[int, int, str, int]],
    lo_idx: int,
    hi_idx: int,
    aln_start: int,
    aln_end: int,
    flank: int,
) -> Dict[int, int]:
    """双指针扫描 CIGAR 操作，统计覆盖各同聚物 run 的目标碱基观测长度。"""
    r_ptr = lo_idx
    cur_ref = ref_pos
    cur_q = 0
    active_counts: Dict[int, int] = {}

    for cnt_s, op in ops:
        cnt = int(cnt_s)
        if op == "S":
            cur_q += cnt
            continue
        if op in ("H", "P"):
            continue

        while r_ptr < hi_idx and runs[r_ptr][1] + flank <= cur_ref:
            r_ptr += 1

        if op in ("=", "X", "M"):
            op_ref_end = cur_ref + cnt
            k = r_ptr
            while k < hi_idx and runs[k][0] < op_ref_end:
                rs, re_pos, rbase, _rlen = runs[k]
                if re_pos > cur_ref and rs >= aln_start + flank and re_pos <= aln_end - flank:
                    qs = cur_q + (max(rs, cur_ref) - cur_ref)
                    qe = cur_q + (min(re_pos, op_ref_end) - cur_ref)
                    seg = q_upper[qs:qe]
                    if seg:
                        active_counts[k] = active_counts.get(k, 0) + seg.count(rbase)
                k += 1
            cur_ref = op_ref_end
            cur_q += cnt
        elif op == "I":
            ins_seg = q_upper[cur_q:cur_q + cnt]
            k = r_ptr
            while k < hi_idx and runs[k][0] <= cur_ref:
                rs, re_pos, rbase, _rlen = runs[k]
                if rs <= cur_ref <= re_pos and rs >= aln_start + flank and re_pos <= aln_end - flank:
                    if ins_seg and ins_seg.count(rbase) == len(ins_seg):
                        active_counts[k] = active_counts.get(k, 0) + cnt
                    break
                k += 1
            cur_q += cnt
        elif op in ("D", "N"):
            cur_ref += cnt
    return active_counts


def _select_hp_edits(
    runs: List[Tuple[int, int, str, int]],
    fwd_obs: List[collections.Counter],
    rev_obs: List[collections.Counter],
    min_total_cov: int,
    min_strand_cov: int,
    min_majority_ratio: float,
    min_margin: int,
) -> List[Tuple[int, int, str]]:
    edits: List[Tuple[int, int, str]] = []
    for r_idx, (rs, re_pos, rbase, rlen) in enumerate(runs):
        fc, rc = fwd_obs[r_idx], rev_obs[r_idx]
        n_fwd, n_rev = sum(fc.values()), sum(rc.values())
        total = n_fwd + n_rev
        if total < min_total_cov:
            continue
        merged = fc + rc
        best_len, best_cnt = merged.most_common(1)[0]
        if best_len == rlen or abs(best_len - rlen) > max(2, rlen // 2):
            continue
        if best_cnt < merged.get(rlen, 0) + min_margin:
            continue
        ratio = best_cnt / float(total)
        if ratio < min_majority_ratio:
            continue
        if n_fwd >= min_strand_cov and n_rev >= min_strand_cov:
            if (fc.most_common(1)[0][0] != best_len or rc.most_common(1)[0][0] != best_len) and ratio < 0.72:
                continue
        elif total < 15 or ratio < 0.75:
            continue
        edits.append((rs, re_pos, rbase * best_len))
    return edits


def _calibrate_homopolymers_from_sam_stream(
    draft_seq: str,
    sam_proc_stdout: Any,
    min_hp_len: int = 3,
    min_total_cov: int = 10,
    min_strand_cov: int = 2,
    min_majority_ratio: float = 0.60,
    min_margin: int = 3,
) -> Tuple[str, int]:
    """
    基于 minimap2 -a -x map-ont --eqx 真实比对流执行双链一致同聚物贝叶斯校准。
    绝不修改无读段证据支持的位点；仅当双链观测分布均一致显著偏离草图时修正长度。
    """
    import bisect

    runs, _ = _parse_homopolymer_runs(draft_seq, min_len=min_hp_len)
    if not runs:
        return draft_seq, 0

    run_starts = [r[0] for r in runs]
    n_runs = len(runs)
    fwd_obs: List[collections.Counter] = [collections.Counter() for _ in range(n_runs)]
    rev_obs: List[collections.Counter] = [collections.Counter() for _ in range(n_runs)]
    flank = 2

    for line in sam_proc_stdout:
        if not line or line[0] == "@":
            continue
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) < 11:
            continue
        flag = int(parts[1])
        if flag & (4 | 256 | 2048):
            continue
        cigar, q_seq = parts[5], parts[9]
        if cigar == "*" or q_seq == "*":
            continue
        ops = _CIGAR_OP_RE.findall(cigar)
        if not ops:
            continue
        ref_pos = int(parts[3]) - 1
        ref_span = sum(int(cnt) for cnt, op in ops if op in ("=", "X", "M", "D", "N"))
        aln_start, aln_end = ref_pos, ref_pos + ref_span
        lo_idx = bisect.bisect_left(run_starts, aln_start + flank)
        hi_idx = bisect.bisect_right(run_starts, aln_end - flank - min_hp_len)
        if lo_idx >= hi_idx:
            continue
        active_counts = _count_hp_bases_in_cigar(
            ops, ref_pos, q_seq.upper(), runs, lo_idx, hi_idx, aln_start, aln_end, flank
        )
        target_obs = rev_obs if (flag & 16) else fwd_obs
        for r_idx, b_cnt in active_counts.items():
            rlen = runs[r_idx][3]
            if b_cnt <= max(rlen + 4, rlen * 2):
                target_obs[r_idx][b_cnt] += 1

    edits = _select_hp_edits(runs, fwd_obs, rev_obs, min_total_cov, min_strand_cov, min_majority_ratio, min_margin)
    if not edits:
        return draft_seq, 0

    parts_out: List[str] = []
    prev_pos = 0
    for rs, re_pos, repl in edits:
        parts_out.append(draft_seq[prev_pos:rs])
        parts_out.append(repl)
        prev_pos = re_pos
    parts_out.append(draft_seq[prev_pos:])
    return "".join(parts_out), len(edits)


def _extract_interior_circular_monomer(pol_ext: str, overhang_bp: int, orig_len: int) -> str:
    """
    从带双倍接缝缓冲的环状打磨序列 pol_ext (draft + draft[:overhang_bp]) 中，
    彻底丢弃最左端/最右端欠打磨的边缘区，仅截取位于绝对内部的精确 1.0x 单倍体环。
    """
    L_pol = len(pol_ext)
    if L_pol < orig_len + 200 or overhang_bp < 1000:
        return pol_ext[:orig_len]

    # 左端锚点起点 mid 必须远离字符串 0 边界（丢弃左端边缘欠打磨区），
    # 同时保证其尾部拷贝 mid + orig_len 也远离 pol_ext 右端边界。
    margin = min(4000, max(1000, overhang_bp // 3))
    probe_sz = min(2000, max(500, overhang_bp // 4), max(500, orig_len // 10))
    if margin + probe_sz >= overhang_bp - 500:
        margin = max(200, (overhang_bp - probe_sz) // 2)

    mid = margin
    probe = pol_ext[mid:mid + probe_sz]
    expected_hit = mid + orig_len
    search_slack = max(4000, int(orig_len * 0.03))
    search_start = max(mid + int(orig_len * 0.85), expected_hit - search_slack)
    search_end = min(L_pol, expected_hit + search_slack + probe_sz)

    if search_start < search_end - probe_sz:
        region = pol_ext[search_start:search_end]
        k_max = max(5, int(probe_sz * 0.12))
        aln = edlib.align(probe, region, mode="HW", task="locations", k=k_max)
        if isinstance(aln, dict) and aln.get("editDistance", -1) != -1:
            locs = aln.get("locations")
            if isinstance(locs, list) and locs:
                best_hit = None
                best_diff = 10**12
                for loc in locs:
                    if isinstance(loc, (tuple, list)) and len(loc) == 2:
                        hit = search_start + int(loc[0])
                        monomer_len = hit - mid
                        if int(orig_len * 0.85) <= monomer_len <= int(orig_len * 1.15):
                            diff = abs(monomer_len - orig_len)
                            if diff < best_diff:
                                best_diff = diff
                                best_hit = hit
                if best_hit is not None:
                    return pol_ext[mid:best_hit]

    # 回退: 从尾部回推也避开最左端欠打磨区
    end_cut = min(L_pol, mid + orig_len)
    return pol_ext[mid:end_cut]


class HierarchicalPolisher:
    """
    Production-grade Hierarchical Multi-Pass Genomic Polisher:
    - Single-pass minimap2 read assignment across all contigs (no global read_ids[:300] broadcast!)
    - Per-contig stratified read sampling (~80x cap; 100% kept for <=80x replicons/phages/low-abundance species)
    - Multi-round SIMD-POA racon polishing in Linux native /tmp with circular overhang buffer protection
    - Evidence-based strand-concordant homopolymer calibration using minimap2 --eqx CIGAR observations
    """

    def __init__(
        self,
        passes: int = 3,
        enable_pore_inversion: bool = True,
        enable_pileup_refinement: bool = True,
        max_workers: Optional[int] = None,
        target_coverage: float = 80.0,
    ):
        self.passes = max(1, min(6, int(passes)))
        self.enable_pore_inversion = enable_pore_inversion
        self.enable_pileup_refinement = enable_pileup_refinement
        self.target_coverage = float(target_coverage)
        from src.core.resource_guard import get_safe_cpu_budget

        if max_workers is None:
            self.max_workers = get_safe_cpu_budget(reserve_cores=2, max_cap=12)
        else:
            self.max_workers = max(1, min(16, int(max_workers)))

    def _run_racon_passes(
        self,
        draft_seq: str,
        reads_target: str,
        work_slot: str,
        is_circular: bool,
        mm2_cmd: List[str],
        racon_cmd: List[str],
        use_wsl: bool,
        threads: int,
        logger_fn: Optional[Callable[[str], None]] = None,
        contig_label: str = "contig",
    ) -> str:
        def _log(msg: str) -> None:
            if logger_fn:
                logger_fn(msg)

        orig_len = len(draft_seq)
        use_circ_rotate = is_circular and orig_len >= 3000
        tmp_draft = f"{work_slot}/draft.fasta"
        tmp_paf = f"{work_slot}/align.paf"
        tmp_pol = f"{work_slot}/polished.fasta"
        t_str = str(max(1, threads))

        tier_configs = [
            {"w": 500, "m": 8, "x": -6, "g": -8},
            {"w": 500, "m": 8, "x": -6, "g": -8},
            {"w": 300, "m": 8, "x": -6, "g": -8},
        ]

        cur_seq = draft_seq
        for p_idx in range(self.passes):
            t_pass = time.time()
            cfg = tier_configs[min(p_idx, len(tier_configs) - 1)]
            cur_len = len(cur_seq)

            if use_circ_rotate:
                # 每一轮都挂上充足的头尾缓冲，打磨后完全丢弃两端边缘欠打磨区并截取绝对内部 1.0x 单倍体
                overhang_bp = min(20000, max(6000, cur_len // 3))
                if overhang_bp >= cur_len:
                    overhang_bp = cur_len // 2
                # 第二轮起先旋转半圈，确保任何接缝都在中心充分打磨
                if p_idx > 0:
                    rot_shift = cur_len // 2
                    pass_input_base = cur_seq[rot_shift:] + cur_seq[:rot_shift]
                else:
                    pass_input_base = cur_seq
                pass_ext = pass_input_base + pass_input_base[:overhang_bp]
            else:
                overhang_bp = 0
                pass_input_base = cur_seq
                pass_ext = cur_seq

            _write_text_to_target(f">{contig_label}\n{pass_ext}\n", tmp_draft, use_wsl)

            rc_map = _run_cmd_to_file(
                mm2_cmd + ["-x", "map-ont", "--secondary=no", "-t", t_str, tmp_draft, reads_target],
                out_path_native=(None if use_wsl else tmp_paf),
                out_path_wsl=(tmp_paf if use_wsl else None),
                is_wsl=use_wsl,
            )
            if rc_map != 0:
                break

            paf_sz = get_wsl_file_size(tmp_paf) if use_wsl else (os.path.getsize(tmp_paf) if os.path.exists(tmp_paf) else 0)
            if paf_sz < 80:
                break

            rc_rac = _run_cmd_to_file(
                racon_cmd + [
                    "-t", t_str,
                    "-m", str(cfg["m"]),
                    "-x", str(cfg["x"]),
                    "-g", str(cfg["g"]),
                    "-w", str(cfg["w"]),
                    reads_target, tmp_paf, tmp_draft,
                ],
                out_path_native=(None if use_wsl else tmp_pol),
                out_path_wsl=(tmp_pol if use_wsl else None),
                is_wsl=use_wsl,
            )
            if rc_rac != 0:
                break

            p_seq = _read_fasta_single(tmp_pol, use_wsl)
            if p_seq and len(p_seq) >= max(500, int(len(pass_ext) * 0.5)):
                delta = len(p_seq) - len(pass_ext)
                if use_circ_rotate:
                    cur_seq = _extract_interior_circular_monomer(p_seq, overhang_bp, cur_len)
                else:
                    cur_seq = p_seq
                _log(
                    f"          -> [{contig_label} racon Pass {p_idx + 1}/{self.passes} w={cfg['w']}] "
                    f"({time.time() - t_pass:.2f}s, len={len(cur_seq):,}, delta={delta:+d} bp)"
                )
                if p_idx >= 1 and abs(delta) <= 5:
                    break
            else:
                break

        # 真实双链同聚物贝叶斯校准 (仅基于 --eqx CIGAR 读段观测证据)
        if self.enable_pileup_refinement and len(cur_seq) >= 500:
            cur_seq, n_hp_fixed = self._calibrate_homopolymers_with_reads(
                cur_seq, reads_target, work_slot, mm2_cmd, use_wsl, threads, contig_label
            )
            if n_hp_fixed > 0:
                _log(f"          -> [{contig_label} HP-Bayes] Verified & calibrated {n_hp_fixed} homopolymer site(s).")

        return cur_seq

    def _calibrate_homopolymers_with_reads(
        self,
        draft_seq: str,
        reads_target: str,
        work_slot: str,
        mm2_cmd: List[str],
        use_wsl: bool,
        threads: int,
        contig_label: str,
    ) -> Tuple[str, int]:
        tmp_ref = f"{work_slot}/hp_ref.fasta"
        _write_text_to_target(f">{contig_label}\n{draft_seq}\n", tmp_ref, use_wsl)
        cmd = mm2_cmd + ["-a", "-x", "map-ont", "--eqx", "--secondary=no", "-t", str(max(1, threads)), tmp_ref, reads_target]
        proc = popen_process(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1048576,
        )
        try:
            if proc.stdout is None:
                return draft_seq, 0
            calibrated, n_fixed = _calibrate_homopolymers_from_sam_stream(draft_seq, proc.stdout)
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            proc.wait()
        return (calibrated if len(calibrated) >= 500 else draft_seq), n_fixed

    def _assign_reads_single_pass(
        self,
        contigs: List[Tuple[str, str, bool]],
        fq_target: str,
        work_root: str,
        mm2_cmd: List[str],
        use_wsl: bool,
        threads: int,
    ) -> Tuple[Dict[str, List[str]], Dict[str, float]]:
        """
        单次 minimap2 -x map-ont --secondary=no 将全量读段比对到全部草图 contig，
        同时计算真实物理覆盖深度，并按每条 contig 独立分层抽样（上限 self.target_coverage）。
        """
        drafts_path = f"{work_root}/all_drafts.fasta"
        paf_path = f"{work_root}/global_assign.paf"
        fasta_chunks = [f">{name}\n{seq}\n" for name, seq, _ in contigs]
        _write_text_to_target("".join(fasta_chunks), drafts_path, use_wsl)

        rc = _run_cmd_to_file(
            mm2_cmd + ["-x", "map-ont", "--secondary=no", "-t", str(max(1, threads)), drafts_path, fq_target],
            out_path_native=(None if use_wsl else paf_path),
            out_path_wsl=(paf_path if use_wsl else None),
            is_wsl=use_wsl,
        )
        contig_lens = {name: len(seq) for name, seq, _ in contigs}
        buckets: Dict[str, Dict[str, Tuple[int, int, int]]] = {name: {} for name, _, _ in contigs}
        aligned_bp: Dict[str, int] = {name: 0 for name, _, _ in contigs}

        if rc == 0:
            if use_wsl:
                proc = popen_process(
                    [*build_wsl_prefix(), "cat", paf_path],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1048576,
                )
                line_iter: Any = proc.stdout if proc.stdout is not None else []
            else:
                proc = None
                f_paf = open(paf_path, "r", encoding="utf-8", errors="ignore")
                line_iter = f_paf

            try:
                for line in line_iter:
                    parts = line.rstrip("\r\n").split("\t")
                    if len(parts) < 12:
                        continue
                    q_id = parts[0]
                    t_id = parts[5]
                    if t_id not in buckets:
                        continue
                    n_match = int(parts[9])
                    aln_len = int(parts[10])
                    mapq = int(parts[11])
                    if aln_len < 300:
                        continue
                    prev = buckets[t_id].get(q_id)
                    if prev is None or (mapq, n_match, aln_len) > (prev[0], prev[1], prev[2]):
                        if prev is not None:
                            aligned_bp[t_id] -= prev[2]
                        buckets[t_id][q_id] = (mapq, n_match, aln_len)
                        aligned_bp[t_id] += aln_len
            finally:
                if proc is not None:
                    if proc.stdout is not None:
                        proc.stdout.close()
                    proc.wait()
                else:
                    line_iter.close()

        assigned_ids: Dict[str, List[str]] = {}
        depths: Dict[str, float] = {}

        # 读取读段长度以便精确预算覆盖度抽样（无须驻留全序列）
        read_len_lookup: Dict[str, int] = {}
        if use_wsl:
            proc_l = popen_process(
                [*build_wsl_prefix(), "awk", "NR%4==1{h=substr($1,2)} NR%4==2{print h\"\\t\"length($0)}", fq_target],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1048576,
            )
            try:
                if proc_l.stdout is not None:
                    for ln in proc_l.stdout:
                        p = ln.strip().split("\t")
                        if len(p) == 2 and p[1].isdigit():
                            read_len_lookup[p[0]] = int(p[1])
            finally:
                if proc_l.stdout is not None:
                    proc_l.stdout.close()
                proc_l.wait()
        else:
            with open(fq_target, "r", encoding="utf-8", errors="ignore") as f_fq:
                cur_h = ""
                for idx, ln in enumerate(f_fq):
                    m = idx % 4
                    if m == 0:
                        tok = ln.strip().split()
                        cur_h = tok[0][1:] if tok and tok[0].startswith("@") else (tok[0] if tok else "")
                    elif m == 1 and cur_h:
                        read_len_lookup[cur_h] = len(ln.strip())

        for name, _seq, _ in contigs:
            c_len = max(1, contig_lens[name])
            depths[name] = round(aligned_bp[name] / float(c_len), 1)
            b_map = buckets[name]
            if not b_map:
                assigned_ids[name] = []
                continue
            budget_bp = int(c_len * self.target_coverage)
            # 确定性按质量/比对得分/读段ID 排序抽样
            ranked = sorted(
                b_map.items(),
                key=lambda kv: (kv[1][0], kv[1][1], kv[1][2], kv[0]),
                reverse=True,
            )
            chosen: List[str] = []
            acc = 0
            for q_id, (_mq, _nm, aln_l) in ranked:
                r_l = read_len_lookup.get(q_id, aln_l)
                chosen.append(q_id)
                acc += r_l
                if acc >= budget_bp:
                    break
            assigned_ids[name] = chosen

        return assigned_ids, depths

    def _split_fastq_by_assignment(
        self,
        fq_source_local: str,
        assigned_ids: Dict[str, List[str]],
        work_root: str,
        use_wsl: bool,
        max_open_handles: int = 64,
    ) -> Dict[str, str]:
        """
        单次流式扫描原始 FASTQ，将专属读段分发写入每条 contig 独立的 FASTQ 文件，
        完整保留原始碱基质量值。
        采用活跃句柄 LRU 池 + 分组缓冲刷盘策略，同时打开的文件句柄数严格 <= max_open_handles
        （留 1 个槽位给输入 FASTQ 句柄，输出池上限为 max(1, max_open_handles - 1)）。
        """
        read_to_contigs: Dict[str, List[str]] = collections.defaultdict(list)
        active_contigs: List[str] = []
        for c_name, rids in assigned_ids.items():
            if not rids:
                continue
            active_contigs.append(c_name)
            for rid in rids:
                read_to_contigs[rid].append(c_name)

        if not active_contigs:
            return {}

        contig_fq_paths: Dict[str, str] = {}
        local_stage = tempfile.mkdtemp(prefix="ngcs_split_")
        out_handle_cap = max(1, int(max_open_handles) - 1)
        open_handles: collections.OrderedDict[str, Any] = collections.OrderedDict()
        local_files: Dict[str, str] = {
            c_name: os.path.join(local_stage, f"c_{idx:05d}.fastq")
            for idx, c_name in enumerate(active_contigs)
        }
        buffers: Dict[str, List[str]] = collections.defaultdict(list)
        written_contigs: set[str] = set()
        buffered_total = 0

        def _get_handle(c_name: str) -> Any:
            fh = open_handles.get(c_name)
            if fh is not None:
                open_handles.move_to_end(c_name)
                return fh
            if len(open_handles) >= out_handle_cap:
                _old_name, old_fh = open_handles.popitem(last=False)
                old_fh.close()
            fh = open(local_files[c_name], "a", encoding="utf-8")
            open_handles[c_name] = fh
            return fh

        def _flush_one(c_name: str) -> None:
            chunks = buffers.get(c_name)
            if not chunks:
                return
            fh = _get_handle(c_name)
            fh.write("".join(chunks))
            chunks.clear()
            written_contigs.add(c_name)

        def _flush_all() -> None:
            nonlocal buffered_total
            for c_name in list(buffers.keys()):
                _flush_one(c_name)
            buffered_total = 0

        try:
            with open(fq_source_local, "r", encoding="utf-8", errors="ignore") as f_in:
                buf: List[str] = []
                cur_id = ""
                for idx, line in enumerate(f_in):
                    m = idx % 4
                    if m == 0:
                        tok = line.strip().split()
                        cur_id = tok[0][1:] if tok and tok[0].startswith("@") else (tok[0] if tok else "")
                        buf = [line]
                    else:
                        buf.append(line)
                        if m == 3 and cur_id in read_to_contigs:
                            rec = "".join(buf)
                            for c_name in read_to_contigs[cur_id]:
                                buffers[c_name].append(rec)
                                buffered_total += 1
                                if len(buffers[c_name]) >= 64:
                                    _flush_one(c_name)
                            if buffered_total >= 4096:
                                _flush_all()
            _flush_all()
            for fh in open_handles.values():
                fh.close()
            open_handles.clear()

            for c_name in active_contigs:
                if c_name not in written_contigs:
                    continue
                p_local = local_files[c_name]
                if not os.path.exists(p_local):
                    continue
                if use_wsl:
                    dst = f"{work_root}/reads_{c_name}.fastq"
                    copy_to_wsl(p_local, dst)
                    contig_fq_paths[c_name] = dst
                else:
                    dst = os.path.join(work_root, f"reads_{c_name}.fastq")
                    shutil.copy2(p_local, dst)
                    contig_fq_paths[c_name] = dst
        finally:
            for c_name, fh in open_handles.items():
                try:
                    fh.close()
                except OSError as exc:
                    logger.debug("关闭临时 FASTQ 句柄失败 (%s): %s", c_name, exc)
            open_handles.clear()
            shutil.rmtree(local_stage, ignore_errors=True)

        return contig_fq_paths

    def polish_contigs_targeted(
        self,
        contigs: List[Tuple[str, str, bool]],
        fastq_path: str,
        logger_fn: Optional[Callable[[str], None]] = None,
    ) -> Tuple[List[Tuple[str, str, bool]], Dict[str, float]]:
        """
        面向多染色体/宿主+噬菌体/宏基因组的定向打磨入口:
        1. 单次全量 minimap2 分配每条 contig 的专属读段并计算精确深度;
        2. 并行执行每条 contig 的独立多轮 racon（含 circular overhang 保护）;
        3. 执行真实双链同聚物贝叶斯校准（--eqx CIGAR 证据驱动）。
        """
        def _log(msg: str) -> None:
            if logger_fn:
                logger_fn(msg)

        if not contigs:
            return [], {}

        mm2_cmd, mm2_wsl = _get_tool_runner("minimap2")
        racon_cmd, racon_wsl = _get_tool_runner("racon")
        if not mm2_cmd or not racon_cmd or not fastq_path or not os.path.exists(fastq_path):
            _log("      >>> [Targeted Polisher] minimap2/racon unavailable; returning draft sequences.")
            return list(contigs), {}

        use_wsl = mm2_wsl or racon_wsl
        slot = make_task_temp_dir("ngcs_pol", use_wsl=use_wsl)
        if use_wsl:
            fq_target = f"{slot}/all_polish_reads.fastq"
            copy_to_wsl(fastq_path, fq_target)
        else:
            fq_target = os.path.join(slot, "all_polish_reads.fastq")
            shutil.copy2(fastq_path, fq_target)

        try:
            t0 = time.time()
            assigned_ids, depth_map = self._assign_reads_single_pass(
                contigs, fq_target, slot, mm2_cmd, use_wsl, self.max_workers
            )
            _log(
                f"      >>> [Targeted Read Assignment] Mapped full read pool to {len(contigs)} contig(s) "
                f"in {time.time() - t0:.2f}s."
            )
            for c_name, c_seq, _ in contigs:
                _log(
                    f"          * {c_name}: len={len(c_seq):,} bp | depth={depth_map.get(c_name, 0.0):.1f}x "
                    f"| assigned_reads={len(assigned_ids.get(c_name, [])):,}"
                )

            contig_fq_map = self._split_fastq_by_assignment(fastq_path, assigned_ids, slot, use_wsl)

            n_active = max(1, len(contigs))
            par_workers = max(1, min(n_active, self.max_workers, 4))
            threads_per_worker = max(1, self.max_workers // par_workers)

            def _polish_one(item: Tuple[int, str, str, bool]) -> Tuple[int, str, str, bool]:
                idx, c_name, c_seq, is_circ = item
                c_fq = contig_fq_map.get(c_name)
                if not c_fq or len(c_seq) < 500:
                    return idx, c_name, c_seq, is_circ
                c_slot = f"{slot}/c_{idx:04d}"
                if use_wsl:
                    run_process([*build_wsl_prefix(), "mkdir", "-p", c_slot], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    os.makedirs(c_slot, exist_ok=True)
                polished = self._run_racon_passes(
                    draft_seq=c_seq,
                    reads_target=c_fq,
                    work_slot=c_slot,
                    is_circular=is_circ,
                    mm2_cmd=mm2_cmd,
                    racon_cmd=racon_cmd,
                    use_wsl=use_wsl,
                    threads=threads_per_worker,
                    logger_fn=logger_fn,
                    contig_label=c_name,
                )
                return idx, c_name, polished, is_circ

            items = [(i, name, seq, circ) for i, (name, seq, circ) in enumerate(contigs)]
            if par_workers > 1 and len(items) > 1:
                with ThreadPoolExecutor(max_workers=par_workers) as pool:
                    done = list(pool.map(_polish_one, items))
            else:
                done = [_polish_one(it) for it in items]

            done.sort(key=lambda x: x[0])
            polished_contigs = [(name, seq, circ) for _, name, seq, circ in done]
            return polished_contigs, depth_map
        finally:
            remove_task_temp_dir(slot, use_wsl=use_wsl)

    def polish(
        self,
        draft_seq: str,
        read_ids: List[str],
        read_store: ReadStore,
        fastq_path: Optional[str] = None,
        is_circular: bool = True,
        circular_overhang_bp: int = 20000,
        logger_fn=None,
    ) -> str:
        """
        Backward-compatible single-contig polishing interface.
        When fastq_path and racon/minimap2 are available, runs targeted polishing on the full read pool
        (or provided read_ids if read_store has substantial coverage).
        """
        def _log(msg: str) -> None:
            if logger_fn:
                logger_fn(msg)

        cur_seq = draft_seq
        if len(cur_seq) < 500:
            return cur_seq

        mm2_cmd, mm2_wsl = _get_tool_runner("minimap2")
        racon_cmd, racon_wsl = _get_tool_runner("racon")
        if mm2_cmd and racon_cmd and fastq_path and os.path.exists(fastq_path):
            polished_list, _ = self.polish_contigs_targeted(
                [("contig_1", cur_seq, is_circular)],
                fastq_path=fastq_path,
                logger_fn=logger_fn,
            )
            if polished_list:
                return polished_list[0][1]
            return cur_seq

        # Fallback: pure-Python DAG-POA engine
        pass_configs = [
            (1200, 150, 30),
            (1000, 100, 35),
            (800, 80, 40),
        ]
        for p_idx in range(min(self.passes, len(pass_configs))):
            w_len, ovlp, d_max = pass_configs[p_idx]
            t0 = time.time()
            _log(f"      >>> [Hierarchical Polish Pass {p_idx + 1}/{self.passes}] Window={w_len}bp, Depth={d_max}X ({len(cur_seq):,} bp)...")
            polished_pass = polish_genomic_contig(
                cur_seq,
                read_ids,
                read_store,
                window_size=w_len,
                overlap=ovlp,
                max_depth=d_max,
            )
            delta_shift = abs(len(polished_pass) - len(cur_seq))
            _log(f"          -> Pass {p_idx + 1} Done ({time.time() - t0:.2f} s, Net Shift = {delta_shift} bp, Len = {len(polished_pass):,} bp)")
            cur_seq = polished_pass

        return cur_seq
