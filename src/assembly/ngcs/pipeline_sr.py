# -*- coding: utf-8 -*-
# NGCS Short-Read Assembly Pipeline

import gzip
import json
import os
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from src.assembly.ngcs.graph.flow_conserved_dbg import ResidualFlowDeBruijnGraph
from src.assembly.ngcs.runtime import build_native_engine_cmd, popen_process, to_exec_path
from src.assembly.ngcs.shortread.parallel_engine import reverse_complement
from src.assembly.ngcs.spectral.circular_trimmer import trim_circular_wrap
from src.assembly.ngcs.utils.cpu_manager import get_adaptive_cpu_count
from src.assembly.ngcs.utils.depth_estimator import compute_assembly_summary, compute_contig_depths_from_reads
from src.assembly.ngcs.utils.edlib_compat import edlib


def _parse_fasta_with_meta(
    fasta_path: str,
    read_len_mean: float = 0.0,
    kmer_size: int = 0,
) -> Tuple[List[Tuple[str, str]], Dict[str, bool], Dict[str, float]]:
    contigs: List[Tuple[str, str]] = []
    circ_map: Dict[str, bool] = {}
    cov_map: Dict[str, float] = {}
    with open(fasta_path, "r", encoding="utf-8", errors="ignore") as f_in:
        c_name = ""
        c_seq: List[str] = []
        for line in f_in:
            if line.startswith(">"):
                if c_name and c_seq:
                    contigs.append((c_name, "".join(c_seq)))
                parts = line.strip().split()
                c_name = parts[0][1:]
                circ_map[c_name] = any(p == "circular=true" for p in parts[1:])
                depth_val: Optional[float] = None
                cov_raw: Optional[float] = None
                for p in parts[1:]:
                    if p.startswith("depth="):
                        try:
                            depth_val = float(p.split("=", 1)[1].rstrip("x"))
                        except ValueError:
                            depth_val = None
                    elif p.startswith("cov="):
                        try:
                            cov_raw = float(p.split("=", 1)[1])
                        except ValueError:
                            cov_raw = None
                if depth_val is not None:
                    cov_val = depth_val
                elif cov_raw is not None:
                    if read_len_mean > 0.0 and kmer_size > 0:
                        cov_val = cov_raw * read_len_mean / max(1.0, read_len_mean - kmer_size + 1.0)
                    else:
                        cov_val = cov_raw
                else:
                    cov_val = 0.0
                cov_map[c_name] = cov_val
                c_seq = []
            else:
                stripped = line.strip()
                if stripped:
                    c_seq.append(stripped)
        if c_name and c_seq:
            contigs.append((c_name, "".join(c_seq)))
    return contigs, circ_map, cov_map


def _write_fasta_records(path: str, records: List[Tuple[str, str, bool, float]]) -> None:
    with open(path, "w", encoding="utf-8") as f_out:
        for name, seq, is_circ, depth in records:
            L = len(seq)
            upper = seq.upper()
            gc = (upper.count("G") + upper.count("C")) / float(max(1, L)) * 100.0
            circ_tag = "circular=true" if is_circ else "circular=false"
            depth_tag = f" depth={depth:.1f}x" if depth > 0 else ""
            f_out.write(f">{name} length={L} gc={gc:.2f}% {circ_tag}{depth_tag}\n")
            for i in range(0, L, 80):
                f_out.write(seq[i : i + 80] + "\n")


def load_paired_reads(fq1: str, fq2: str, max_pairs: Optional[int] = None) -> List[Tuple[str, str]]:
    """Load synchronized paired FASTQ sequences (or single-end when fq2 is empty/'-'), applying limits per pair/read."""
    open1 = gzip.open if fq1.endswith(".gz") else open
    pairs: List[Tuple[str, str]] = []
    if not fq2 or fq2 == "-":
        with open1(fq1, "rt", encoding="utf-8", errors="ignore") as f1:
            while max_pairs is None or max_pairs <= 0 or len(pairs) < max_pairs:
                rec1 = [f1.readline() for _ in range(4)]
                if not rec1[0]:
                    break
                if any(not line for line in rec1):
                    raise ValueError("Truncated FASTQ record in single-end input")
                if not rec1[0].startswith("@"):
                    raise ValueError("Malformed FASTQ record: header must start with '@'")
                if not rec1[2].startswith("+"):
                    raise ValueError("Malformed FASTQ record: separator must start with '+'")
                s1 = rec1[1].strip().upper()
                if s1 and "N" not in s1:
                    pairs.append((s1, ""))
        return pairs

    open2 = gzip.open if fq2.endswith(".gz") else open
    with (
        open1(fq1, "rt", encoding="utf-8", errors="ignore") as f1,
        open2(fq2, "rt", encoding="utf-8", errors="ignore") as f2,
    ):
        while max_pairs is None or max_pairs <= 0 or len(pairs) < max_pairs:
            rec1 = [f1.readline() for _ in range(4)]
            rec2 = [f2.readline() for _ in range(4)]
            if not rec1[0] and not rec2[0]:
                break
            if not rec1[0] or not rec2[0] or any(not line for line in rec1 + rec2):
                raise ValueError("Paired FASTQ files contain different numbers of complete records")
            if not rec1[0].startswith("@") or not rec2[0].startswith("@"):
                raise ValueError("Malformed FASTQ record: header must start with '@'")
            if not rec1[2].startswith("+") or not rec2[2].startswith("+"):
                raise ValueError("Malformed FASTQ record: separator must start with '+'")
            s1, s2 = rec1[1].strip().upper(), rec2[1].strip().upper()
            if s1 and "N" not in s1 and s2 and "N" not in s2:
                pairs.append((s1, s2))
    return pairs


def find_exact_dovetail(seq1: str, seq2: str, min_ovlp: int = 25) -> Tuple[int, bool]:
    w = min(len(seq1), len(seq2), 300)
    tail1 = seq1[-w:]
    head2 = seq2[:w]

    aln = edlib.align(head2, tail1, mode="SHW", task="locations", k=0)
    if isinstance(aln, dict) and aln.get("editDistance") == 0:
        locs = aln.get("locations")
        if isinstance(locs, list):
            for loc in locs:
                if isinstance(loc, (tuple, list)) and len(loc) == 2:
                    ovlp_len = int(loc[1]) + 1
                    if ovlp_len >= min_ovlp and seq1[-ovlp_len:] == seq2[:ovlp_len]:
                        return ovlp_len, False

    rc2 = reverse_complement(seq2)
    head2_rc = rc2[:w]
    aln_rc = edlib.align(head2_rc, tail1, mode="SHW", task="locations", k=0)
    if isinstance(aln_rc, dict) and aln_rc.get("editDistance") == 0:
        locs_rc = aln_rc.get("locations")
        if isinstance(locs_rc, list):
            for loc in locs_rc:
                if isinstance(loc, (tuple, list)) and len(loc) == 2:
                    ovlp_len = int(loc[1]) + 1
                    if ovlp_len >= min_ovlp and seq1[-ovlp_len:] == rc2[:ovlp_len]:
                        return ovlp_len, True

    return 0, False


def iterative_dovetail(seq_flow_list, min_ovlp: int = 25):
    seq_flow_list.sort(key=lambda x: len(x[0]) * x[1], reverse=True)
    merged_with_flow = list(seq_flow_list)
    changed = True
    round_cnt = 0
    while changed and round_cnt < 8:
        changed = False
        round_cnt += 1
        new_merged = []
        used = set()

        prefix_idx = defaultdict(list)
        for idx, (seq, _flow) in enumerate(merged_with_flow):
            if len(seq) >= min_ovlp:
                p_norm = seq[:min_ovlp]
                prefix_idx[(p_norm, False)].append(idx)
                rc_seq = reverse_complement(seq)
                p_rc = rc_seq[:min_ovlp]
                prefix_idx[(p_rc, True)].append(idx)

        for i in range(len(merged_with_flow)):
            if i in used:
                continue
            s1, f1 = merged_with_flow[i]
            best_match = None
            best_ovlp = 0
            best_rc = False

            tail = s1[-120:] if len(s1) > 120 else s1
            candidates = set()
            for k_pos in range(len(tail) - min_ovlp + 1):
                kmer = tail[k_pos : k_pos + min_ovlp]
                for j in prefix_idx.get((kmer, False), []):
                    if j != i and j not in used:
                        candidates.add((j, False))
                for j in prefix_idx.get((kmer, True), []):
                    if j != i and j not in used:
                        candidates.add((j, True))

            for (j, _is_rc) in candidates:
                if j in used:
                    continue
                s2, f2 = merged_with_flow[j]
                ovlp, actual_rc = find_exact_dovetail(s1, s2, min_ovlp=min_ovlp)
                if ovlp >= min_ovlp:
                    score = ovlp + f2 * 5
                    best_score = best_ovlp + (merged_with_flow[best_match][1] * 5 if best_match is not None else 0)
                    if score > best_score:
                        best_ovlp = ovlp
                        best_match = j
                        best_rc = actual_rc

            if best_match is not None and best_ovlp >= min_ovlp:
                s2, f2 = merged_with_flow[best_match]
                s2_seq = reverse_complement(s2) if best_rc else s2
                merged_seq = s1 + s2_seq[best_ovlp:]
                new_flow = (f1 * len(s1) + f2 * len(s2)) / (len(s1) + len(s2))
                new_merged.append((merged_seq, new_flow))
                used.add(i)
                used.add(best_match)
                changed = True
            else:
                new_merged.append((s1, f1))
                used.add(i)
        merged_with_flow = [x for x in new_merged if len(x[0]) >= 400]

    return [x[0] for x in merged_with_flow]


DEFAULT_K_TIERS = "21,31,55,77,99,119"


def select_adaptive_k_tiers(fq1: str, fallback: str = DEFAULT_K_TIERS, sample_reads: int = 4000) -> str:
    """按抽样 FASTQ p90 读长自适应推荐 k-mer 阶梯（PE100/PE150/PE250-300）。"""
    if not fq1 or not os.path.isfile(fq1):
        return fallback
    lengths: List[int] = []
    opener = gzip.open if fq1.lower().endswith(".gz") else open
    try:
        with opener(fq1, "rt", encoding="utf-8", errors="ignore") as fh:
            while len(lengths) < sample_reads:
                h = fh.readline()
                if not h:
                    break
                seq = fh.readline().strip()
                fh.readline()
                fh.readline()
                if seq:
                    lengths.append(len(seq))
    except OSError:
        return fallback
    if not lengths:
        return fallback
    lengths.sort()
    p90 = lengths[min(len(lengths) - 1, int(len(lengths) * 0.9))]
    if p90 >= 240:
        return "21,31,55,77,99,127,155,185,215"
    if p90 >= 180:
        return "21,31,55,77,99,127,155"
    if p90 >= 140:
        return "21,31,55,77,99,119"
    if p90 >= 95:
        return "21,33,55,77,85"
    return "21,33,55,67"


class NGCSSrAssembler:
    """
    NGCS Production Short-Read Assembler.
    Uses the C++20 v2 Compact Bidirected Unitig + In-Graph FR Repeat Resolution engine
    by default, with optional pair-aware Python DBG core.
    """

    def __init__(
        self,
        threads: int = 0,
        cpu_ratio: float = 0.90,
        mode: str = "isolate",
        enable_qc: bool = True,
        k_tiers: str = DEFAULT_K_TIERS,
        min_containment_identity: Optional[float] = None,
        min_contig_len: Optional[int] = None,
        verbose: bool = True,
        allow_gap_n: bool = False,
        enable_error_correction: bool = False,
        enable_scaffolding: Optional[bool] = None,
        enable_polypolish: bool = False,
        pe_max_pairs: int = 100000,
        pe_win_size: int = 600,
        engine: str = "native",
    ):
        self.cpu_ratio = cpu_ratio
        raw_threads = get_adaptive_cpu_count(cpu_ratio) if threads <= 0 else threads
        self.threads = max(1, min(16, raw_threads))
        self.mode = mode if mode in ["isolate", "metagenome", "metagenome_deep", "unconstrained"] else "isolate"
        self.enable_qc = enable_qc
        self.enable_error_correction = enable_error_correction
        self.enable_scaffolding = enable_scaffolding
        self.enable_polypolish = enable_polypolish
        self.k_tiers = k_tiers
        self.allow_gap_n = allow_gap_n
        self.pe_max_pairs = pe_max_pairs
        self.pe_win_size = pe_win_size
        if engine not in {"native", "paired"}:
            raise ValueError("engine must be 'native' or 'paired'")
        self.engine = engine

        if min_containment_identity is not None:
            self.min_containment_identity = min_containment_identity
        elif self.mode in ["metagenome_deep", "unconstrained"]:
            self.min_containment_identity = 0.98
        elif self.mode == "metagenome":
            self.min_containment_identity = 0.95
        else:
            self.min_containment_identity = 0.92

        if min_contig_len is not None:
            self.min_contig_len = min_contig_len
        elif self.mode in ["metagenome_deep", "unconstrained"]:
            self.min_contig_len = 100
        elif self.mode == "metagenome":
            self.min_contig_len = 300
        else:
            self.min_contig_len = 500

        self.verbose = verbose
        self._last_native_pool_mode: str = "unknown"
        self._last_native_streaming_note: str = ""

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    def _run_native_cxx(
        self,
        cmd_prefix: List[str],
        use_wsl: bool,
        fq1: str,
        fq2: str,
        out_fasta: str,
        out_manifest_json: str,
        out_repeat_json: str,
        max_reads: Optional[int],
        out_scaffolds_fasta: Optional[str] = None,
    ) -> Tuple[int, float, str]:
        has_r2 = bool(fq2 and fq2 != "-")
        max_pairs = (max(1, max_reads // 2) if has_r2 else max_reads) if (max_reads and max_reads > 0) else 0
        cxx_mode = "metagenome" if self.mode in ("metagenome", "metagenome_deep", "unconstrained") else "isolate"
        active_k_tiers = (
            select_adaptive_k_tiers(fq1, fallback=DEFAULT_K_TIERS)
            if self.k_tiers == DEFAULT_K_TIERS
            else self.k_tiers
        )
        out_gfa = os.path.join(os.path.dirname(os.path.abspath(out_fasta)), "assembly.gfa")

        cmd = [
            *cmd_prefix,
            to_exec_path(fq1, use_wsl=use_wsl),
            to_exec_path(fq2, use_wsl=use_wsl) if has_r2 else "-",
            to_exec_path(out_fasta, use_wsl=use_wsl),
            str(self.threads),
            str(max_pairs),
            active_k_tiers,
            cxx_mode,
            to_exec_path(out_manifest_json, use_wsl=use_wsl),
            to_exec_path(out_repeat_json, use_wsl=use_wsl),
            to_exec_path(out_gfa, use_wsl=use_wsl),
        ]
        if self.allow_gap_n:
            cmd.append("--scaffold-gaps")
            if out_scaffolds_fasta:
                cmd.extend(["--out-scaffolds", to_exec_path(out_scaffolds_fasta, use_wsl=use_wsl)])

        import subprocess
        import threading

        self._last_native_pool_mode = "unknown"
        self._last_native_streaming_note = ""
        t0 = time.time()
        stderr_chunks: List[str] = []
        proc = popen_process(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            for err_line in proc.stderr:
                stderr_chunks.append(err_line)
                if len(stderr_chunks) > 200:
                    del stderr_chunks[:100]

        err_thread = threading.Thread(target=_drain_stderr, daemon=True)
        err_thread.start()
        if proc.stdout is not None:
            for out_line in proc.stdout:
                cleaned = out_line.rstrip("\r\n")
                if not cleaned:
                    continue
                if "pool=streaming" in cleaned:
                    self._last_native_pool_mode = "streaming"
                    if not self._last_native_streaming_note:
                        self._last_native_streaming_note = cleaned
                elif "pool=memory" in cleaned:
                    self._last_native_pool_mode = "memory"
                elif ("4 Gbp" in cleaned or "4Gbp" in cleaned or "streaming" in cleaned.lower()) and not self._last_native_streaming_note:
                    self._last_native_streaming_note = cleaned
                if self.verbose:
                    self._log(cleaned)
        rc = proc.wait()
        err_thread.join(timeout=2.0)
        elapsed = time.time() - t0
        return rc, elapsed, "".join(stderr_chunks)[-800:]

    def _run_qc_step(self, fq1: str, fq2: str, output_dir: str, max_reads: Optional[int]) -> Tuple[str, str, Dict[str, Any]]:
        if not self.enable_qc:
            return fq1, fq2, {}
        from src.assembly.ngcs.qc.fastp_qc import FastpQCFilter

        self._log("[Phase 00a] Executing Fastp Quality Control & Adapter Trimming...")
        qc_res = FastpQCFilter(threads=self.threads, verbose=self.verbose).run(
            fq1, fq2, os.path.join(output_dir, "qc"), max_reads=max_reads
        )
        if qc_res.status != "SUCCESS":
            self._log("[Phase 00a] Fastp failed, falling back to raw reads.")
            return fq1, fq2, {}
        self._log("[Phase 00a] Fastp QC completed.")
        return qc_res.clean_fq1, qc_res.clean_fq2, {
            "reads_before": qc_res.total_reads_before,
            "reads_after": qc_res.total_reads_after,
            "q30_before": qc_res.q30_rate_before,
            "q30_after": qc_res.q30_rate_after,
            "adapter_trimmed_reads": qc_res.adapter_trimmed_reads,
            "low_quality_dropped_reads": qc_res.low_quality_dropped_reads,
            "qc_seconds": qc_res.wall_clock_seconds,
        }

    def _run_ec_step(
        self, active_fq1: str, active_fq2: str, output_dir: str, has_native_bin: bool
    ) -> Tuple[str, str, Dict[str, Any]]:
        run_ec = self.enable_error_correction
        if self.engine == "native" and has_native_bin:
            env_ec = os.environ.get("NGCS_SR_ENABLE_BAYESHAMMER")
            run_ec = env_ec.strip() in ("1", "true", "True", "yes") if env_ec is not None else False
        if not run_ec:
            if self.enable_error_correction and self.engine == "native" and has_native_bin:
                self._log("[Phase 00c] Native C++20 engine uses built-in quality-aware error correction (external SPAdes BayesHammer skipped).")
                return active_fq1, active_fq2, {"status": "SKIPPED_BUILTIN_SPECTRAL_DENOISE"}
            return active_fq1, active_fq2, {}
        from src.assembly.ngcs.qc.bayes_hammer import BayesHammerFilter

        self._log("[Phase 00c] Executing SPAdes BayesHammer High-Fidelity Error Correction...")
        ec_res = BayesHammerFilter(threads=self.threads, cpu_ratio=self.cpu_ratio, verbose=self.verbose).run(
            active_fq1, active_fq2, os.path.join(output_dir, "corrected")
        )
        if ec_res.status != "SUCCESS":
            self._log(f"[Phase 00c] BayesHammer status: {ec_res.status}, continuing with current reads.")
            return active_fq1, active_fq2, {}
        return ec_res.corrected_fq1, ec_res.corrected_fq2, {
            "status": "SUCCESS",
            "modified_reads": ec_res.modified_reads,
            "modified_bases": ec_res.modified_bases,
            "ec_seconds": ec_res.wall_clock_seconds,
            "unpaired_fq": ec_res.unpaired_fq,
        }

    def _try_native_assembly(
        self,
        cmd_prefix: List[str],
        use_wsl: bool,
        fq1: str,
        fq2: str,
        active_fq1: str,
        active_fq2: str,
        output_dir: str,
        fasta_path: str,
        unitigs_path: str,
        repeat_json_path: str,
        cxx_manifest_path: str,
        qc_result_dict: Dict[str, Any],
        ec_result_dict: Dict[str, Any],
        max_reads: Optional[int],
        t_start: float,
    ) -> Optional[dict]:
        self._log("[Phase 00b] Dispatching to Native C++20 v2 Compact Bidirected Unitig Engine...")
        scaffolds_path = os.path.join(output_dir, "assembly.scaffolds.fasta")
        rc, cxx_dur, cxx_err = self._run_native_cxx(
            cmd_prefix=cmd_prefix,
            use_wsl=use_wsl,
            fq1=active_fq1,
            fq2=active_fq2,
            out_fasta=unitigs_path,
            out_manifest_json=cxx_manifest_path,
            out_repeat_json=repeat_json_path,
            max_reads=max_reads,
            out_scaffolds_fasta=scaffolds_path if self.allow_gap_n else None,
        )
        if rc != 0 or not os.path.exists(unitigs_path) or os.path.getsize(unitigs_path) == 0:
            self._log(f"[!] Native binary returned rc={rc} ({cxx_err}), falling back to Python engine...")
            return None

        cxx_manifest_data: Dict[str, Any] = {}
        if os.path.exists(cxx_manifest_path):
            try:
                with open(cxx_manifest_path, "r", encoding="utf-8") as mf:
                    cxx_manifest_data = json.load(mf)
            except Exception as exc:
                self._log(f"[WARN] Failed to parse C++ manifest JSON: {exc}")

        read_len_mean = float(cxx_manifest_data.get("read_len_mean") or 0.0)
        tiers = cxx_manifest_data.get("tiers") or []
        final_k = (
            int(tiers[-1]["k"])
            if (isinstance(tiers, list) and tiers and isinstance(tiers[-1], dict) and tiers[-1].get("k"))
            else 0
        )
        use_native_scaf = bool(self.allow_gap_n and os.path.exists(scaffolds_path) and os.path.getsize(scaffolds_path) > 0)
        primary_source_fa = scaffolds_path if use_native_scaf else unitigs_path
        raw_contigs, cxx_circ_map, cxx_cov_map = _parse_fasta_with_meta(
            primary_source_fa, read_len_mean=read_len_mean, kmer_size=final_k
        )
        min_len_filter = self.min_contig_len if self.min_contig_len else 500
        filtered_contigs = [c for c in raw_contigs if len(c[1]) >= min_len_filter or cxx_circ_map.get(c[0], False)] or raw_contigs
        self._log(
            f"[Phase 03] Purged {len(raw_contigs) - len(filtered_contigs)} short noise fragments "
            f"(<{min_len_filter} bp). Retained {len(filtered_contigs)} core unitigs/scaffolds."
        )
        filtered_fa = os.path.join(output_dir, "filtered_unitigs.fasta")
        _write_fasta_records(
            filtered_fa, [(n, s, cxx_circ_map.get(n, False), cxx_cov_map.get(n, 0.0)) for n, s in filtered_contigs]
        )

        env_scaf = os.environ.get("NGCS_SR_EXTERNAL_SCAFFOLD")
        do_scaffold = (
            env_scaf.strip() in ("1", "true", "True", "yes")
            if env_scaf is not None
            else (self.enable_scaffolding if self.enable_scaffolding is not None else False)
        )
        if use_native_scaf:
            do_scaffold = False
        final_results, scaf_depths_list, scaf_dur = self._maybe_scaffold_native(
            do_scaffold, filtered_contigs, filtered_fa, active_fq1, active_fq2, output_dir, cxx_circ_map, cxx_cov_map
        )
        polypolish_stats: Dict[str, Any] = {}
        env_pp = os.environ.get("NGCS_SR_ENABLE_POLYPOLISH", "").strip().lower()
        do_polypolish = self.enable_polypolish or (env_pp in ("1", "true", "yes"))
        if do_polypolish and final_results:
            from src.assembly.ngcs.runtime import resolve_tool_runner

            mm2_cmd, _mm2_wsl = resolve_tool_runner("minimap2")
            if not mm2_cmd:
                self._log("[PolypolishLite] 未检测到 minimap2，跳过可选短读抛光。")
                polypolish_stats = {"status": "SKIPPED_NO_MINIMAP2"}
            else:
                from src.assembly.ngcs.shortread.polypolish_lite import polish_scaffolds_polypolish

                pp_in = [
                    {
                        "name": f"ngcs_scaffold_{i + 1}",
                        "sequence": seq,
                        "length": len(seq),
                        "circular": circ,
                        "depth": float(scaf_depths_list[i]) if i < len(scaf_depths_list) else 0.0,
                    }
                    for i, (_n, seq, circ) in enumerate(final_results)
                ]
                pp_out, polypolish_stats = polish_scaffolds_polypolish(
                    pp_in,
                    active_fq1,
                    active_fq2 if (active_fq2 and active_fq2 != "-") else None,
                    threads=self.threads,
                    max_rounds=2,
                    logger_fn=self._log,
                )
                final_results = [(item["name"], item["sequence"], bool(item.get("circular", False))) for item in pp_out]
                scaf_depths_list = [float(item.get("depth", 0.0)) for item in pp_out]
        depth_source = "pe_scaffolder" if (do_scaffold and scaf_depths_list) else ("cxx_kmer_coverage" if any(d > 0 for d in scaf_depths_list) else "none")
        _write_fasta_records(
            fasta_path,
            [(f"ngcs_scaffold_{i + 1}", seq, circ, float(scaf_depths_list[i]) if i < len(scaf_depths_list) else 0.0) for i, (_n, seq, circ) in enumerate(final_results)],
        )
        if depth_source == "none" and final_results:
            d_map, depth_source = compute_contig_depths_from_reads(fasta_path=fasta_path, r1_path=active_fq1, r2_path=active_fq2, threads=self.threads)
            if d_map and any(v > 0 for v in d_map.values()):
                scaf_depths_list = [round(float(d_map.get(f"ngcs_scaffold_{i + 1}", 0.0)), 1) for i in range(len(final_results))]
                _write_fasta_records(
                    fasta_path, [(f"ngcs_scaffold_{i + 1}", seq, circ, float(scaf_depths_list[i])) for i, (_n, seq, circ) in enumerate(final_results)]
                )

        contigs_meta = [
            {
                "id": i + 1,
                "name": f"ngcs_scaffold_{i + 1}",
                "length": len(seq),
                "gc": round((seq.upper().count("G") + seq.upper().count("C")) / float(max(1, len(seq))) * 100.0, 2),
                "circular": circ,
                "depth": round(float(scaf_depths_list[i]) if i < len(scaf_depths_list) else 0.0, 1),
            }
            for i, (_n, seq, circ) in enumerate(final_results)
        ]
        summary = compute_assembly_summary(contigs_meta)
        dur_total = round(time.time() - t_start, 2)
        manifest = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "engine": "NGCSSrAssembler_NativeCXX20_v2_BidirectedUnitig",
            "assembly_mode": self.mode,
            "input_fastq1": fq1, "input_fastq2": fq2, "clean_fastq1": active_fq1, "clean_fastq2": active_fq2,
            "qc_metrics": qc_result_dict, "error_correction": ec_result_dict,
            "output_fasta": fasta_path, "unitigs_fasta": unitigs_path,
            "contigs_fasta": unitigs_path,
            "scaffolds_fasta": scaffolds_path if use_native_scaf else "",
            "scaffold_gaps_enabled": bool(self.allow_gap_n),
            "gap_scaffolds_joined": int(cxx_manifest_data.get("gap_scaffolds_joined", 0)),
            "total_n_bases": int(cxx_manifest_data.get("total_n_bases", 0)),
            "polypolish_stats": polypolish_stats,
            "read_pool_mode": self._last_native_pool_mode,
            "streaming_mode": self._last_native_pool_mode == "streaming",
            "streaming_note": self._last_native_streaming_note,
            "repeat_resolvability_path": repeat_json_path if os.path.exists(repeat_json_path) else "",
            "repeat_status": cxx_manifest_data.get("repeat_status", ""),
            "total_contigs": summary["total_contigs"], "total_length_bp": summary["total_length_bp"],
            "avg_depth": summary["avg_depth"], "n50": summary["n50"],
            "max_contig_length": summary["max_contig_length"], "gc_percent": summary["gc_percent"],
            "is_circular": summary["is_circular"], "depth_source": depth_source,
            "duration_seconds": dur_total, "cxx_duration_seconds": round(cxx_dur, 2),
            "scaffolding_seconds": scaf_dur, "cxx_manifest": cxx_manifest_data, "contigs": contigs_meta,
        }
        with open(os.path.join(output_dir, "assembly_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, ensure_ascii=False)
        self._log(
            f"  [NGCS SR NATIVE V2 SUCCESS] Total Time: {dur_total} s | "
            f"Contigs: {summary['total_contigs']} | Total bp: {summary['total_length_bp']:,} | N50: {summary['n50']:,}"
        )
        return manifest

    def _maybe_scaffold_native(
        self, do_scaffold: bool, filtered_contigs: List[Tuple[str, str]], filtered_fa: str,
        active_fq1: str, active_fq2: str, output_dir: str,
        cxx_circ_map: Dict[str, bool], cxx_cov_map: Dict[str, float],
    ) -> Tuple[List[Tuple[str, str, bool]], List[float], float]:
        if not (do_scaffold and len(filtered_contigs) > 1 and active_fq2 and active_fq2 != "-"):
            return (
                [(n, s, cxx_circ_map.get(n, False)) for n, s in filtered_contigs],
                [round(cxx_cov_map.get(n, 0.0), 1) for n, _ in filtered_contigs],
                0.0,
            )
        from src.assembly.ngcs.scaffolding.zero_ambiguity_scaffolder import AdaptiveZeroAmbiguityScaffolder

        t_scaf = time.time()
        try:
            scaffolded_pairs, meta = AdaptiveZeroAmbiguityScaffolder(
                threads=self.threads, min_mapq=20, verbose=self.verbose
            ).run_scaffold(
                contigs_fa=filtered_fa, fq1=active_fq1, fq2=active_fq2,
                work_dir=os.path.join(output_dir, "pe_scaffolding"), sample_name=os.path.basename(output_dir),
            )
            meta_circs = meta.get("circular_scaffolds") or []
            final_results = [
                (name, seq, bool((idx < len(meta_circs) and meta_circs[idx]) or ("_gapclosed_" not in name and cxx_circ_map.get(name.split("_gapclosed_")[0], False))))
                for idx, (name, seq) in enumerate(scaffolded_pairs)
            ]
            raw_depths = meta.get("scaffold_depths") or []
            depths = [round(float(d), 1) for d in raw_depths] if (len(raw_depths) == len(final_results) and any(float(d) > 0 for d in raw_depths)) else []
            scaf_dur = round(time.time() - t_scaf, 2)
            self._log(f"[Phase 04] Adaptive Zero-Ambiguity Scaffolding: {len(filtered_contigs)} -> {len(final_results)} scaffolds ({scaf_dur}s).")
            return final_results, depths, scaf_dur
        except Exception as exc:
            self._log(f"[Phase 04 Warning] Adaptive Scaffolding fallback ({exc}), retaining C++ unitigs.")
            return (
                [(n, s, cxx_circ_map.get(n, False)) for n, s in filtered_contigs],
                [round(cxx_cov_map.get(n, 0.0), 1) for n, _ in filtered_contigs],
                0.0,
            )

    def _try_paired_python_assembly(
        self, fq1: str, fq2: str, active_fq1: str, active_fq2: str, output_dir: str,
        fasta_path: str, unitigs_path: str, qc_result_dict: Dict[str, Any],
        ec_result_dict: Dict[str, Any], max_reads: Optional[int], t_start: float,
    ) -> Optional[dict]:
        try:
            from src.assembly.ngcs.shortread import assemble_paired_end

            k_schedule = [int(value.strip()) for value in self.k_tiers.split(",") if value.strip()]
            if not k_schedule or any(k < 2 for k in k_schedule):
                raise ValueError(f"Invalid short-read k-mer schedule: {self.k_tiers!r}")
            if self.mode in ["metagenome_deep", "unconstrained"]:
                min_cov_schedule = [1] * len(k_schedule)
            elif self.mode == "metagenome":
                min_cov_schedule = [1 if i < 2 else 2 for i in range(len(k_schedule))]
            else:
                min_cov_schedule = [2 if i < 2 else 3 for i in range(len(k_schedule))]

            self._log("[Phase 00b] Dispatching to paired-end multi-k DBG + physical-link solver...")
            t_pair_start = time.time()
            fq2_arg = active_fq2 if (active_fq2 and active_fq2 != "-") else None
            paired_result = assemble_paired_end(
                fq1_path=active_fq1, fq2_path=fq2_arg, output_fasta=fasta_path, output_contigs_fasta=unitigs_path,
                max_reads=max_reads, threads=self.threads, mode=self.mode,
                k_schedule=k_schedule, min_cov_schedule=min_cov_schedule, min_contig_len=self.min_contig_len,
            )
            if not paired_result.get("scaffolds"):
                if self.engine == "paired":
                    raise RuntimeError("Paired-end graph engine produced no scaffolds")
                self._log("[Phase 00b] Paired-end graph engine produced no scaffolds; using residual-flow fallback.")
                return None

            paired_scaffolds = paired_result["scaffolds"]
            d_map, depth_source = compute_contig_depths_from_reads(fasta_path=fasta_path, r1_path=active_fq1, r2_path=active_fq2, threads=self.threads)
            has_depths = bool(d_map and any(v > 0 for v in d_map.values()))
            if has_depths and os.path.exists(fasta_path):
                _write_fasta_records(
                    fasta_path,
                    [(s["id"], s["sequence"], bool(s.get("circular", False)), round(float(d_map.get(s["id"], 0.0)), 1)) for s in paired_scaffolds],
                )
            contigs_meta = [
                {
                    "id": idx, "name": s["id"], "length": len(s["sequence"]),
                    "gc": round((s["sequence"].upper().count("G") + s["sequence"].upper().count("C")) / float(max(1, len(s["sequence"]))) * 100.0, 2),
                    "circular": bool(s.get("circular", False)),
                    "depth": round(float(d_map.get(s["id"], 0.0)), 1) if has_depths else 0.0,
                }
                for idx, s in enumerate(paired_scaffolds, start=1)
            ]
            summary = compute_assembly_summary(contigs_meta)
            manifest = {
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "engine": "NGCSSrAssembler_PairedEndMultiKDBG",
                "assembly_mode": self.mode, "input_fastq1": fq1, "input_fastq2": fq2,
                "clean_fastq1": active_fq1, "clean_fastq2": active_fq2, "output_fasta": fasta_path,
                "unitigs_fasta": unitigs_path if os.path.exists(unitigs_path) else "",
                "total_contigs": summary["total_contigs"], "total_length_bp": summary["total_length_bp"],
                "avg_depth": summary["avg_depth"], "n50": summary["n50"], "max_contig_length": summary["max_contig_length"],
                "gc_percent": summary["gc_percent"], "is_circular": summary["is_circular"], "depth_source": depth_source,
                "unitigs": paired_result.get("total_unitigs", 0), "duration_seconds": round(time.time() - t_start, 2),
                "paired_engine_seconds": round(time.time() - t_pair_start, 2),
                "qc_metrics": qc_result_dict, "error_correction": ec_result_dict, "contigs": contigs_meta,
            }
            with open(os.path.join(output_dir, "assembly_manifest.json"), "w", encoding="utf-8") as handle:
                json.dump(manifest, handle, indent=2, ensure_ascii=False)
            self._log(f"  [NGCS SR PAIRED GRAPH SUCCESS] Contigs: {manifest['total_contigs']} | Total bp: {manifest['total_length_bp']:,}")
            return manifest
        except Exception as exc:
            if self.engine == "paired":
                self._log(f"[Phase 00b] Paired-end graph engine failed ({exc}).")
                raise
            self._log(f"[Phase 00b] Paired-end graph engine fallback ({exc}); using residual-flow fallback.")
            return None

    def assemble(self, fq1: str, fq2: str, output_dir: str, max_reads: Optional[int] = None) -> dict:
        t_start = time.time()
        output_dir = os.path.abspath(output_dir)
        os.makedirs(output_dir, exist_ok=True)
        fasta_path = os.path.join(output_dir, "assembly.fasta")
        unitigs_path = os.path.join(output_dir, "assembly.unitigs.fasta")
        repeat_json_path = os.path.join(output_dir, "repeat_resolvability.json")
        cxx_manifest_path = os.path.join(output_dir, "cxx_engine_manifest.json")

        self._log("\n" + "=" * 80)
        engine_label = "Native C++20 v2 Bidirected Unitig" if self.engine == "native" else "Paired-end multi-k graph"
        self._log(f"   NGCS SHORT-READ ENGINE -- {engine_label.upper()}")
        self._log("=" * 80)
        self._log(f"  Input PE 1     : {fq1}")
        self._log(f"  Input PE 2     : {fq2}")
        self._log(f"  Output Dir     : {output_dir}")
        self._log(f"  Assembly Mode  : {self.mode.upper()}")
        self._log(f"  CPU Allocation : {self.threads} threads")
        self._log(f"  K-mer Tiers    : {self.k_tiers}")
        self._log(f"  QC Preprocess  : {'Enabled (fastp)' if self.enable_qc else 'Disabled'}")
        native_cmd_prefix, _native_bin_path, native_use_wsl = build_native_engine_cmd("ngcs_cxx_engine")
        has_native_bin = native_cmd_prefix is not None
        env_ec = os.environ.get("NGCS_SR_ENABLE_BAYESHAMMER")
        will_run_bayeshammer = self.enable_error_correction and not (
            self.engine == "native"
            and has_native_bin
            and not (env_ec is not None and env_ec.strip() in ("1", "true", "True", "yes"))
        )
        ec_label = (
            "Enabled (SPAdes BayesHammer)"
            if will_run_bayeshammer
            else ("Enabled (Built-in spectral denoise)" if (self.enable_error_correction and has_native_bin) else "Disabled")
        )
        self._log(f"  Error Correct  : {ec_label}")
        self._log(f"  Purge Identity : {self.min_containment_identity} | Min Contig: {self.min_contig_len} bp")
        self._log("=" * 80 + "\n")

        active_fq1, active_fq2, qc_result_dict = self._run_qc_step(fq1, fq2, output_dir, max_reads)
        active_fq1, active_fq2, ec_result_dict = self._run_ec_step(active_fq1, active_fq2, output_dir, has_native_bin)

        if self.engine == "native" and native_cmd_prefix is not None:
            native_res = self._try_native_assembly(
                native_cmd_prefix, native_use_wsl, fq1, fq2, active_fq1, active_fq2,
                output_dir, fasta_path, unitigs_path, repeat_json_path, cxx_manifest_path,
                qc_result_dict, ec_result_dict, max_reads, t_start,
            )
            if native_res is not None:
                return native_res

        paired_res = self._try_paired_python_assembly(
            fq1, fq2, active_fq1, active_fq2, output_dir, fasta_path, unitigs_path,
            qc_result_dict, ec_result_dict, max_reads, t_start,
        )
        if paired_res is not None:
            return paired_res

        return self._run_residual_flow_fallback(
            fq1, fq2, active_fq1, active_fq2, output_dir, fasta_path, qc_result_dict, ec_result_dict, max_reads, t_start
        )

    def _aggregate_tier_scaffolds(
        self, tier_scaffolds: Dict[int, List[Tuple[str, float]]], top_k: int, backfill_tiers: List[int]
    ) -> Tuple[Dict[str, float], int]:
        cand_dict: Dict[str, float] = {}
        for s, f in tier_scaffolds[top_k]:
            if len(s) >= self.min_contig_len and (s not in cand_dict or f > cand_dict[s]):
                cand_dict[s] = f
        existing_kmers = set()
        for s in cand_dict:
            for i in range(len(s) - 31 + 1):
                km = s[i : i + 31]
                existing_kmers.add(km)
                existing_kmers.add(reverse_complement(km))
        backfilled = 0
        for k_tier in backfill_tiers:
            for s, f in tier_scaffolds.get(k_tier, []):
                if len(s) < max(self.min_contig_len, 200):
                    continue
                if sum(1 for i in range(len(s) - 31 + 1) if s[i : i + 31] not in existing_kmers) < len(s) * 0.4:
                    continue
                cand_dict[s] = f
                backfilled += 1
                for i in range(len(s) - 31 + 1):
                    km = s[i : i + 31]
                    existing_kmers.add(km)
                    existing_kmers.add(reverse_complement(km))
        return cand_dict, backfilled

    def _run_residual_flow_fallback(
        self, fq1: str, fq2: str, active_fq1: str, active_fq2: str, output_dir: str,
        fasta_path: str, qc_result_dict: Dict[str, Any], ec_result_dict: Dict[str, Any],
        max_reads: Optional[int], t_start: float,
    ) -> dict:
        self._log("[Phase 01] Stream Ingestion of Paired-End Reads (Pure Python Fallback)...")
        paired_reads = load_paired_reads(active_fq1, active_fq2, max_pairs=max_reads)
        cached_reads = [sequence for pair in paired_reads for sequence in pair if sequence]
        if active_fq2 and active_fq2 != "-":
            self._log(f"      -> Loaded {len(paired_reads):,} clean read pairs ({len(cached_reads):,} reads).")
        else:
            self._log(f"      -> Loaded {len(cached_reads):,} clean single-end reads.")

        if self.mode in ["metagenome_deep", "unconstrained"]:
            tier_configs = list(zip([21, 27, 35, 55, 77, 95, 115], [1, 1, 1, 1, 1, 1, 1]))
            top_k, backfill_tiers = 115, [95, 77, 55, 35, 27]
        elif self.mode == "metagenome":
            tier_configs = list(zip([27, 35, 55, 77, 95], [1, 1, 2, 2, 2]))
            top_k, backfill_tiers = 95, [77, 55, 35]
        else:
            tier_configs = list(zip([27, 35, 55, 77, 95], [2, 2, 2, 3, 3]))
            top_k, backfill_tiers = 95, [77, 55, 35]

        self._log(f"\n[Phase 02] Extracting Scaffolds via Multi-Tier Residual Network Flow ({self.mode.upper()} schedule)...")
        prior_seqs: List[str] = []
        tier_scaffolds: Dict[int, List[Tuple[str, float]]] = {}
        for stage, (k, min_cov) in enumerate(tier_configs):
            t_st = time.time()
            self._log(f"      -> Resolving Flow Tier {stage + 1} (k={k}, min_cov={min_cov})...")
            dbg = ResidualFlowDeBruijnGraph(k=k, min_coverage=min_cov)
            dbg.build_from_reads(cached_reads, extra_seqs=prior_seqs)
            extracted = dbg.extract_residual_flow_scaffolds(min_length=k + 20)
            prior_seqs = [s[0] for s in extracted]
            tier_scaffolds[k] = extracted
            self._log(f"         * Extracted {len(extracted)} Eulerian flow scaffolds ({time.time() - t_st:.2f} s).")

        self._log("\n[Phase 03] Multi-Tier Candidate Aggregation & Global 0-Indel Dovetail Merging...")
        cand_dict, backfilled = self._aggregate_tier_scaffolds(tier_scaffolds, top_k, backfill_tiers)
        self._log(f"      -> Aggregated {len(cand_dict)} candidate flow paths ({backfilled} recovered from lower tiers).")
        merged = iterative_dovetail(list(cand_dict.items()), min_ovlp=30)

        self._log("\n[Phase 04] Generalized Bubble Redundancy Purging & De-aliasing...")
        merged.sort(key=len, reverse=True)
        curated: List[str] = []
        final_corpus = ""
        max_div_rate = max(0.01, 1.0 - self.min_containment_identity)
        for s in merged:
            L = len(s)
            if L < self.min_contig_len:
                continue
            if not curated:
                curated.append(s)
                final_corpus = s + "NNNN" + reverse_complement(s)
                continue
            aln = edlib.align(s, final_corpus, mode="HW", task="distance", k=max(0, int(L * max_div_rate)))
            if aln["editDistance"] != -1:
                continue
            curated.append(s)
            final_corpus += "NNNN" + s + "NNNN" + reverse_complement(s)

        self._log(f"      -> Emitted {len(curated)} curated scaffolds (Total bp: {sum(len(s) for s in curated):,}).")
        self._log("\n[Phase 05] Circular Topology Validation & Wrap-around De-duplication...")
        dewrapped = [trim_circular_wrap(s) for s in curated]
        circ_count = sum(1 for _ts, ic, _p in dewrapped if ic)
        final_scaffolds = [(s, c, p) for s, c, p in dewrapped if len(s) >= self.min_contig_len]
        self._log(f"      -> Emitted {len(final_scaffolds)} final connected scaffolds ({circ_count} validated circular).")

        def _write_fallback_fasta(depths_map: Dict[str, float]) -> None:
            with open(fasta_path, "w", encoding="utf-8") as f_out:
                for idx, (seq, is_circ, period) in enumerate(final_scaffolds):
                    L = len(seq)
                    gc = (seq.count("G") + seq.count("C")) / float(max(1, L)) * 100.0
                    c_name = f"ngcs_scaffold_{idx + 1}"
                    d_val = round(float(depths_map.get(c_name, 0.0)), 1)
                    d_tag = f" depth={d_val:.1f}x" if d_val > 0 else ""
                    circ_tag = f"circular=true circumference={period}" if is_circ else "circular=false"
                    f_out.write(f">{c_name} length={L} gc={gc:.2f}% {circ_tag}{d_tag}\n")
                    for i in range(0, L, 80):
                        f_out.write(seq[i : i + 80] + "\n")

        _write_fallback_fasta({})
        d_map, depth_source = compute_contig_depths_from_reads(
            fasta_path=fasta_path, r1_path=active_fq1, r2_path=active_fq2, threads=self.threads
        )
        if d_map and any(v > 0 for v in d_map.values()):
            _write_fallback_fasta(d_map)

        contigs_meta = [
            {
                "id": idx + 1, "name": f"ngcs_scaffold_{idx + 1}", "length": len(seq),
                "gc": round((seq.count("G") + seq.count("C")) / float(max(1, len(seq))) * 100.0, 2),
                "circular": is_circ,
                "depth": round(float(d_map.get(f"ngcs_scaffold_{idx + 1}", 0.0)), 1) if d_map else 0.0,
            }
            for idx, (seq, is_circ, _period) in enumerate(final_scaffolds)
        ]
        summary = compute_assembly_summary(contigs_meta)
        dur_total = round(time.time() - t_start, 2)
        manifest = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "engine": "NGCSSrAssembler_EulerianResidualFlow", "assembly_mode": self.mode,
            "input_fastq1": fq1, "input_fastq2": fq2, "output_fasta": fasta_path,
            "total_contigs": summary["total_contigs"], "total_length_bp": summary["total_length_bp"],
            "avg_depth": summary["avg_depth"], "n50": summary["n50"],
            "max_contig_length": summary["max_contig_length"], "gc_percent": summary["gc_percent"],
            "is_circular": summary["is_circular"], "depth_source": depth_source,
            "duration_seconds": dur_total, "qc_metrics": qc_result_dict,
            "error_correction": ec_result_dict, "contigs": contigs_meta,
        }
        with open(os.path.join(output_dir, "assembly_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, ensure_ascii=False)
        self._log("\n" + "=" * 80)
        self._log(f"  [NGCS SR SUCCESS] Total Time: {dur_total} s | Contigs: {summary['total_contigs']} | Total bp: {summary['total_length_bp']:,}")
        self._log(f"  FASTA Output: {fasta_path}")
        self._log("=" * 80 + "\n")
        return manifest


def assemble_short_reads(
    fq1: str,
    fq2: str,
    output_dir: str,
    threads: int = 0,
    cpu_ratio: float = 0.90,
    mode: str = "isolate",
    k_tiers: str = DEFAULT_K_TIERS,
    max_reads: Optional[int] = None,
    enable_qc: bool = True,
    enable_error_correction: bool = False,
    enable_scaffolding: Optional[bool] = None,
    enable_polypolish: bool = False,
    min_containment_identity: Optional[float] = None,
    min_contig_len: Optional[int] = None,
    verbose: bool = True,
    allow_gap_n: bool = False,
    pe_max_pairs: int = 100000,
    pe_win_size: int = 600,
    engine: str = "native",
) -> dict:
    assembler = NGCSSrAssembler(
        threads=threads,
        cpu_ratio=cpu_ratio,
        mode=mode,
        enable_qc=enable_qc,
        enable_error_correction=enable_error_correction,
        enable_scaffolding=enable_scaffolding,
        enable_polypolish=enable_polypolish,
        k_tiers=k_tiers,
        min_containment_identity=min_containment_identity,
        min_contig_len=min_contig_len,
        verbose=verbose,
        allow_gap_n=allow_gap_n,
        pe_max_pairs=pe_max_pairs,
        pe_win_size=pe_win_size,
        engine=engine,
    )
    return assembler.assemble(fq1, fq2, output_dir, max_reads=max_reads)
