# -*- coding: utf-8 -*-
"""
多核并行共线性比对引擎：
- 主引擎：NCBI BLAST+ (blastn / tblastx / blastp / makeblastdb)，支持取消时立即终止子进程
- 离线降级引擎：基于正反链 k-mer 种子对角线分桶 + 链化 + 窗口一致度精算（无 BLAST+ 时无缝可用）
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ...core.resource_guard import get_safe_cpu_budget
from ...workbench.models.tool_config import ToolConfig
from ..pan_genomics.fast_matcher import fast_seq_identity
from .loader import LoadedContig, LoadedGenome, reverse_complement
from .types import SyntenyStrand

logger = logging.getLogger("analysis.synteny.aligner")


@dataclass
class RawContigHit:
    """一对 Contig 之间的局部比对原始命中（1-based 原始/当前 Contig 坐标）。"""

    query_contig: str
    target_contig: str
    q_start: int
    q_end: int
    t_start: int
    t_end: int
    strand: SyntenyStrand
    identity: float
    align_length: int
    evalue: float = 0.0
    bitscore: float = 0.0
    align_type: str = "nucleotide"


class ActiveProcessRegistry:
    """追踪每个共线性任务下活跃的 BLAST+ 子进程，取消时立刻终止防空转。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: Dict[str, Set[subprocess.Popen[str]]] = defaultdict(set)

    def register(self, task_id: str, proc: subprocess.Popen[str]) -> None:
        with self._lock:
            self._procs[task_id].add(proc)

    def unregister(self, task_id: str, proc: subprocess.Popen[str]) -> None:
        with self._lock:
            procs = self._procs.get(task_id)
            if procs:
                procs.discard(proc)
                if not procs:
                    self._procs.pop(task_id, None)

    def terminate_task(self, task_id: str) -> int:
        with self._lock:
            procs = list(self._procs.get(task_id, ()))
        killed = 0
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    killed += 1
            except Exception as exc:
                logger.debug("中止共线性子进程异常 (%s): %s", task_id, exc)
        return killed


active_process_registry = ActiveProcessRegistry()


def _is_runnable_binary(bin_path: Optional[Path]) -> Optional[str]:
    if bin_path is None or not bin_path.is_file():
        return None
    if os.name == "nt" and bin_path.suffix.lower() not in {".exe", ".bat", ".cmd"}:
        return None
    return str(bin_path)


class SyntenyAligner:
    """共线性双基因组比对执行器。"""

    def __init__(self, force_fallback: bool = False) -> None:
        self.force_fallback = force_fallback
        self._caps = self.probe_capabilities() if not force_fallback else {
            "blastn": None,
            "tblastx": None,
            "blastp": None,
            "makeblastdb": None,
            "pyrodigal": self._has_module("pyrodigal"),
            "edlib": self._has_module("edlib"),
        }

    @staticmethod
    def _has_module(name: str) -> bool:
        import importlib.util

        return importlib.util.find_spec(name) is not None

    @classmethod
    def probe_capabilities(cls) -> Dict[str, Any]:
        return {
            "blastn": _is_runnable_binary(ToolConfig.resolve_bio_tool("blastn")),
            "tblastx": _is_runnable_binary(ToolConfig.resolve_bio_tool("tblastx")),
            "blastp": _is_runnable_binary(ToolConfig.resolve_bio_tool("blastp")),
            "makeblastdb": _is_runnable_binary(ToolConfig.resolve_bio_tool("makeblastdb")),
            "pyrodigal": cls._has_module("pyrodigal"),
            "edlib": cls._has_module("edlib"),
        }

    def _run_subprocess(
        self,
        cmd: List[str],
        task_id: str,
        is_cancelled: Optional[Callable[[], bool]] = None,
        timeout_sec: int = 1800,
    ) -> str:
        if is_cancelled and is_cancelled():
            raise InterruptedError("共线性分析任务已取消")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        active_process_registry.register(task_id, proc)
        try:
            stdout, stderr = proc.communicate(timeout=timeout_sec)
            if is_cancelled and is_cancelled():
                raise InterruptedError("共线性分析任务已取消")
            if proc.returncode != 0:
                raise RuntimeError(f"比对子进程失败 (code={proc.returncode}): {stderr.strip()[:300]}")
            return stdout
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.communicate()
            raise RuntimeError(f"比对子进程超时 ({timeout_sec}s)") from exc
        finally:
            active_process_registry.unregister(task_id, proc)

    @staticmethod
    def _write_contigs_fasta(genome: LoadedGenome, path: Path, transformed: bool) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            for ctg in genome.contigs:
                seq = ctg.transformed_sequence() if transformed else ctg.sequence
                if not seq:
                    continue
                fh.write(f">{ctg.contig_id}\n")
                for i in range(0, len(seq), 80):
                    fh.write(seq[i : i + 80] + "\n")

    @staticmethod
    def _parse_blast_tabular(
        raw_out: str,
        min_identity: float,
        min_align_len: int,
        align_type: str,
    ) -> List[RawContigHit]:
        hits: List[RawContigHit] = []
        for line in raw_out.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 12:
                continue
            try:
                qid, sid = parts[0], parts[1]
                pident = float(parts[2])
                alen = int(parts[3])
                qs, qe = int(parts[6]), int(parts[7])
                ss, se = int(parts[8]), int(parts[9])
                ev = float(parts[10])
                bscore = float(parts[11])
            except ValueError:
                continue
            if pident < min_identity or alen < min_align_len:
                continue

            q_fwd = qs <= qe
            s_fwd = ss <= se
            strand: SyntenyStrand = "+" if (q_fwd == s_fwd) else "-"
            q_lo, q_hi = (qs, qe) if qs <= qe else (qe, qs)
            t_lo, t_hi = (ss, se) if ss <= se else (se, ss)
            hits.append(
                RawContigHit(
                    query_contig=qid,
                    target_contig=sid,
                    q_start=q_lo,
                    q_end=q_hi,
                    t_start=t_lo,
                    t_end=t_hi,
                    strand=strand,
                    identity=round(pident, 2),
                    align_length=alen,
                    evalue=ev,
                    bitscore=round(bscore, 1),
                    align_type=align_type,
                )
            )
        return hits

    def align_pair(
        self,
        query: LoadedGenome,
        target: LoadedGenome,
        *,
        mode: str,
        min_identity: float,
        min_align_len: int,
        evalue: float,
        threads: int = 0,
        task_id: str = "synteny",
        transformed: bool = True,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> Tuple[List[RawContigHit], str]:
        """对两株基因组执行共线性比对，返回 (RawContigHit 列表, 实际使用的引擎标识)。"""
        if is_cancelled and is_cancelled():
            raise InterruptedError("共线性分析任务已取消")

        safe_threads = max(1, min(threads or get_safe_cpu_budget(reserve_cores=2), 16))
        if mode == "protein":
            return self._align_protein_pair(
                query,
                target,
                min_identity=min_identity,
                min_align_len=min_align_len,
                evalue=evalue,
                threads=safe_threads,
                task_id=task_id,
                transformed=transformed,
                is_cancelled=is_cancelled,
            )

        if mode == "tblastx" and self._caps.get("tblastx") and not self.force_fallback:
            hits = self._run_blast_nucleotide(
                binary=str(self._caps["tblastx"]),
                query=query,
                target=target,
                min_identity=min_identity,
                min_align_len=min_align_len,
                evalue=evalue,
                threads=safe_threads,
                task_id=task_id,
                transformed=transformed,
                is_tblastx=True,
                is_cancelled=is_cancelled,
            )
            return hits, "blast+ tblastx"

        if self._caps.get("blastn") and not self.force_fallback:
            hits = self._run_blast_nucleotide(
                binary=str(self._caps["blastn"]),
                query=query,
                target=target,
                min_identity=min_identity,
                min_align_len=min_align_len,
                evalue=evalue,
                threads=safe_threads,
                task_id=task_id,
                transformed=transformed,
                is_tblastx=False,
                is_cancelled=is_cancelled,
            )
            return hits, "blast+ blastn"

        hits = self._align_nucleotide_fallback(
            query,
            target,
            min_identity=min_identity,
            min_align_len=min_align_len,
            transformed=transformed,
            is_cancelled=is_cancelled,
        )
        return hits, "builtin-minimizer-fallback"

    def _run_blast_nucleotide(
        self,
        *,
        binary: str,
        query: LoadedGenome,
        target: LoadedGenome,
        min_identity: float,
        min_align_len: int,
        evalue: float,
        threads: int,
        task_id: str,
        transformed: bool,
        is_tblastx: bool,
        is_cancelled: Optional[Callable[[], bool]],
    ) -> List[RawContigHit]:
        with tempfile.TemporaryDirectory(prefix="synteny_blast_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            q_fa = tmp_dir / "query.fna"
            t_fa = tmp_dir / "target.fna"
            out_tsv = tmp_dir / "hits.tsv"
            self._write_contigs_fasta(query, q_fa, transformed=transformed)
            self._write_contigs_fasta(target, t_fa, transformed=transformed)

            use_db = False
            db_prefix = tmp_dir / "target_db"
            makeblastdb = self._caps.get("makeblastdb")
            if makeblastdb and (target.total_length >= 250_000 or len(target.contigs) >= 16 or threads > 1):
                self._run_subprocess(
                    [str(makeblastdb), "-in", str(t_fa), "-dbtype", "nucl", "-out", str(db_prefix)],
                    task_id=task_id,
                    is_cancelled=is_cancelled,
                    timeout_sec=300,
                )
                use_db = True

            outfmt = "6 qseqid sseqid pident length mismatch gapopen qstart qend sstart send evalue bitscore"
            cmd = [binary, "-query", str(q_fa)]
            if use_db:
                cmd.extend(["-db", str(db_prefix), "-num_threads", str(threads)])
            else:
                cmd.extend(["-subject", str(t_fa)])

            if not is_tblastx:
                use_mega = max(query.total_length, target.total_length) >= 500_000 and min_identity >= 75.0
                cmd.extend(["-task", "megablast" if use_mega else "blastn"])
                cmd.extend(["-perc_identity", f"{min_identity:.1f}"])
                cmd.extend(["-dust", "no", "-soft_masking", "false"])
            else:
                cmd.extend(["-seg", "no"])

            cmd.extend(
                [
                    "-evalue",
                    f"{evalue:g}",
                    "-max_target_seqs",
                    "200",
                    "-outfmt",
                    outfmt,
                    "-out",
                    str(out_tsv),
                ]
            )
            self._run_subprocess(cmd, task_id=task_id, is_cancelled=is_cancelled)
            raw_text = out_tsv.read_text(encoding="utf-8", errors="replace") if out_tsv.is_file() else ""
            # tblastx 输出的 length 是氨基酸残基数，映射至核酸最小长度
            eff_min_len = max(25, min_align_len // 3) if is_tblastx else min_align_len
            hits = self._parse_blast_tabular(
                raw_text,
                min_identity=min_identity,
                min_align_len=eff_min_len,
                align_type="translated" if is_tblastx else "nucleotide",
            )
            if is_tblastx:
                for h in hits:
                    h.align_length = max(abs(h.q_end - h.q_start) + 1, h.align_length * 3)
            return hits

    def _align_protein_pair(
        self,
        query: LoadedGenome,
        target: LoadedGenome,
        *,
        min_identity: float,
        min_align_len: int,
        evalue: float,
        threads: int,
        task_id: str,
        transformed: bool,
        is_cancelled: Optional[Callable[[], bool]],
    ) -> Tuple[List[RawContigHit], str]:
        """基于 CDS 蛋白序列做同源比对，并将坐标回映射到物理 DNA 坐标。"""
        from .loader import transform_contig_coords

        q_feats = [f for f in query.features if f.translation]
        t_feats = [f for f in target.features if f.translation]
        if not q_feats or not t_feats:
            return [], "protein-empty"

        q_ctg_map = {c.contig_id: c for c in query.contigs}
        t_ctg_map = {c.contig_id: c for c in target.contigs}

        def _feat_coords(ctg_map: Dict[str, LoadedContig], feat: Any) -> Tuple[int, int, SyntenyStrand]:
            ctg = ctg_map.get(feat.contig_id)
            if ctg is None or not transformed:
                return feat.contig_start, feat.contig_end, feat.strand
            return transform_contig_coords(ctg, feat.contig_start, feat.contig_end, feat.strand)

        blastp_bin = self._caps.get("blastp")
        if blastp_bin and not self.force_fallback:
            hits = self._run_blastp_proteins(
                binary=str(blastp_bin),
                q_feats=q_feats,
                t_feats=t_feats,
                q_ctg_map=q_ctg_map,
                t_ctg_map=t_ctg_map,
                feat_coords_fn=_feat_coords,
                min_identity=min_identity,
                min_aa_len=max(20, min_align_len // 3),
                evalue=evalue,
                threads=threads,
                task_id=task_id,
                is_cancelled=is_cancelled,
            )
            return hits, "blast+ blastp"

        # 离线蛋白 4-mer 索引 + fast_seq_identity 降级
        k = 4
        t_index: Dict[str, List[int]] = defaultdict(list)
        t_kmers: List[Set[str]] = []
        for idx, tf in enumerate(t_feats):
            seq = tf.translation.upper()
            kms = {seq[i : i + k] for i in range(max(0, len(seq) - k + 1))} if len(seq) >= k else {seq}
            t_kmers.append(kms)
            for km in kms:
                t_index[km].append(idx)

        hits: List[RawContigHit] = []
        min_ratio = min_identity / 100.0
        for qf in q_feats:
            if is_cancelled and is_cancelled():
                raise InterruptedError("共线性分析任务已取消")
            qseq = qf.translation.upper()
            qkms = {qseq[i : i + k] for i in range(max(0, len(qseq) - k + 1))} if len(qseq) >= k else {qseq}
            cand_votes: Dict[int, int] = defaultdict(int)
            for km in qkms:
                for tidx in t_index.get(km, ()):
                    cand_votes[tidx] += 1
            if not cand_votes:
                continue
            top_cands = sorted(cand_votes.items(), key=lambda item: item[1], reverse=True)[:4]
            best_tidx = -1
            best_score = 0.0
            for tidx, _votes in top_cands:
                ratio = fast_seq_identity(
                    qseq,
                    t_feats[tidx].translation.upper(),
                    ident_thresh=max(0.2, min_ratio - 0.05),
                    cov_thresh=0.35,
                )
                if ratio > best_score:
                    best_score = ratio
                    best_tidx = tidx
            if best_tidx >= 0 and best_score >= min_ratio:
                tf = t_feats[best_tidx]
                qs, qe, qstr = _feat_coords(q_ctg_map, qf)
                ts, te, tstr = _feat_coords(t_ctg_map, tf)
                rel_strand: SyntenyStrand = "+" if qstr == tstr else "-"
                hits.append(
                    RawContigHit(
                        query_contig=qf.contig_id,
                        target_contig=tf.contig_id,
                        q_start=qs,
                        q_end=qe,
                        t_start=ts,
                        t_end=te,
                        strand=rel_strand,
                        identity=round(best_score * 100.0, 2),
                        align_length=max(qe - qs + 1, te - ts + 1),
                        evalue=0.0,
                        bitscore=round(best_score * len(qseq) * 2.0, 1),
                        align_type="protein",
                    )
                )
        return hits, "builtin-protein-kmer"

    def _run_blastp_proteins(
        self,
        *,
        binary: str,
        q_feats: List[Any],
        t_feats: List[Any],
        q_ctg_map: Dict[str, LoadedContig],
        t_ctg_map: Dict[str, LoadedContig],
        feat_coords_fn: Callable[[Dict[str, LoadedContig], Any], Tuple[int, int, SyntenyStrand]],
        min_identity: float,
        min_aa_len: int,
        evalue: float,
        threads: int,
        task_id: str,
        is_cancelled: Optional[Callable[[], bool]],
    ) -> List[RawContigHit]:
        with tempfile.TemporaryDirectory(prefix="synteny_blastp_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            q_faa = tmp_dir / "q.faa"
            t_faa = tmp_dir / "t.faa"
            out_tsv = tmp_dir / "blastp.tsv"
            with open(q_faa, "w", encoding="utf-8") as fh:
                for idx, f in enumerate(q_feats):
                    fh.write(f">Q_{idx}\n{f.translation}\n")
            with open(t_faa, "w", encoding="utf-8") as fh:
                for idx, f in enumerate(t_feats):
                    fh.write(f">T_{idx}\n{f.translation}\n")

            makeblastdb = self._caps.get("makeblastdb")
            cmd = [binary, "-query", str(q_faa)]
            if makeblastdb and len(t_feats) >= 40:
                db_prefix = tmp_dir / "prot_db"
                self._run_subprocess(
                    [str(makeblastdb), "-in", str(t_faa), "-dbtype", "prot", "-out", str(db_prefix)],
                    task_id=task_id,
                    is_cancelled=is_cancelled,
                    timeout_sec=180,
                )
                cmd.extend(["-db", str(db_prefix), "-num_threads", str(threads)])
            else:
                cmd.extend(["-subject", str(t_faa)])
            cmd.extend(
                [
                    "-evalue",
                    f"{evalue:g}",
                    "-max_target_seqs",
                    "5",
                    "-outfmt",
                    "6 qseqid sseqid pident length mismatch gapopen qstart qend sstart send evalue bitscore",
                    "-out",
                    str(out_tsv),
                ]
            )
            self._run_subprocess(cmd, task_id=task_id, is_cancelled=is_cancelled)
            raw_text = out_tsv.read_text(encoding="utf-8", errors="replace") if out_tsv.is_file() else ""

        best_by_q: Dict[int, Tuple[int, float, float, float]] = {}
        for line in raw_text.splitlines():
            parts = line.split("\t")
            if len(parts) < 12:
                continue
            try:
                qi = int(parts[0].split("_")[1])
                ti = int(parts[1].split("_")[1])
                pid = float(parts[2])
                alen = int(parts[3])
                ev = float(parts[10])
                bscore = float(parts[11])
            except (ValueError, IndexError):
                continue
            if pid < min_identity or alen < min_aa_len:
                continue
            prev = best_by_q.get(qi)
            if prev is None or bscore > prev[3]:
                best_by_q[qi] = (ti, pid, ev, bscore)

        hits: List[RawContigHit] = []
        for qi, (ti, pid, ev, bscore) in best_by_q.items():
            qf = q_feats[qi]
            tf = t_feats[ti]
            qs, qe, qstr = feat_coords_fn(q_ctg_map, qf)
            ts, te, tstr = feat_coords_fn(t_ctg_map, tf)
            rel_strand: SyntenyStrand = "+" if qstr == tstr else "-"
            hits.append(
                RawContigHit(
                    query_contig=qf.contig_id,
                    target_contig=tf.contig_id,
                    q_start=qs,
                    q_end=qe,
                    t_start=ts,
                    t_end=te,
                    strand=rel_strand,
                    identity=round(pid, 2),
                    align_length=max(qe - qs + 1, te - ts + 1),
                    evalue=ev,
                    bitscore=round(bscore, 1),
                    align_type="protein",
                )
            )
        return hits

    @staticmethod
    def _align_nucleotide_fallback(
        query: LoadedGenome,
        target: LoadedGenome,
        *,
        min_identity: float,
        min_align_len: int,
        transformed: bool,
        is_cancelled: Optional[Callable[[], bool]],
    ) -> List[RawContigHit]:
        """
        离线/无 BLAST+ 核酸共线性降级引擎：
        对目标基因组建立稀疏 15-mer 种子表，对查询基因组正链与反向互补链做对角线分桶、
        共线延伸与窗口碱基一致度精算，可准确识别正向共线性、反向倒位与跨 Contig 易位。
        """
        k = 15
        max_len = max(query.total_length, target.total_length, 1)
        # 根据基因组总长动态推导步长，保证大细菌基因组也能在秒级完成且不囤积内存
        target_step = max(3, min(35, max_len // 12000))
        query_step = max(5, min(40, max_len // 10000))
        diag_bin = max(40, target_step * 4)
        max_gap = max(250, query_step * 25)

        t_seqs: Dict[str, str] = {}
        seed_index: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
        for tctg in target.contigs:
            seq = tctg.transformed_sequence() if transformed else tctg.sequence
            t_seqs[tctg.contig_id] = seq
            tlen = len(seq)
            if tlen < k:
                continue
            for pos in range(0, tlen - k + 1, target_step):
                kmer = seq[pos : pos + k]
                if "N" in kmer:
                    continue
                bucket = seed_index[kmer]
                if len(bucket) < 12:
                    bucket.append((tctg.contig_id, pos))

        hits: List[RawContigHit] = []
        for qctg in query.contigs:
            if is_cancelled and is_cancelled():
                raise InterruptedError("共线性分析任务已取消")
            q_fwd = qctg.transformed_sequence() if transformed else qctg.sequence
            qlen = len(q_fwd)
            if qlen < min_align_len:
                continue
            q_rc = reverse_complement(q_fwd)

            strand_variants: Tuple[Tuple[SyntenyStrand, str], ...] = (("+", q_fwd), ("-", q_rc))
            for strand, q_seq in strand_variants:
                # 按 (target_contig, diagonal_bucket) 聚合共线种子
                diags: Dict[Tuple[str, int], List[Tuple[int, int]]] = defaultdict(list)
                for qpos in range(0, qlen - k + 1, query_step):
                    kmer = q_seq[qpos : qpos + k]
                    if "N" in kmer:
                        continue
                    targets = seed_index.get(kmer)
                    if not targets:
                        continue
                    for tid, tpos in targets:
                        d_key = (tpos - qpos) // diag_bin
                        diags[(tid, d_key)].append((qpos, tpos))

                for (tid, _d_key), anchors in diags.items():
                    if len(anchors) < 2:
                        continue
                    anchors.sort(key=lambda pair: pair[0])
                    t_seq = t_seqs[tid]
                    tlen = len(t_seq)

                    # 将同一对角线上的连续锚点分段
                    seg_start_idx = 0
                    for idx in range(1, len(anchors) + 1):
                        is_break = idx == len(anchors) or (
                            anchors[idx][0] - anchors[idx - 1][0] > max_gap
                            or abs((anchors[idx][1] - anchors[idx - 1][1]) - (anchors[idx][0] - anchors[idx - 1][0])) > diag_bin * 2
                        )
                        if not is_break:
                            continue
                        seg = anchors[seg_start_idx:idx]
                        seg_start_idx = idx
                        if len(seg) < 2:
                            continue
                        q0, t0 = seg[0]
                        q1, t1 = seg[-1][0] + k, seg[-1][1] + k
                        span_q = q1 - q0
                        span_t = t1 - t0
                        if span_q < min_align_len or span_t < min_align_len:
                            continue

                        # 向两端做无空位快速延伸以贴合真实断点
                        while q0 > 0 and t0 > 0 and q_seq[q0 - 1] == t_seq[t0 - 1]:
                            q0 -= 1
                            t0 -= 1
                        while q1 < qlen and t1 < tlen and q_seq[q1] == t_seq[t1]:
                            q1 += 1
                            t1 += 1

                        comp_len = min(q1 - q0, t1 - t0)
                        if comp_len < min_align_len:
                            continue
                        # 采样或逐位计算精确一致度（长区段按步长 1 直接 zip，Python C 循环极快）
                        matches = sum(1 for a, b in zip(q_seq[q0 : q0 + comp_len], t_seq[t0 : t0 + comp_len]) if a == b)
                        pident = (matches / comp_len) * 100.0
                        if pident < min_identity:
                            continue

                        if strand == "+":
                            rq_start, rq_end = q0 + 1, q0 + comp_len
                        else:
                            rq_start = qlen - (q0 + comp_len) + 1
                            rq_end = qlen - q0
                        hits.append(
                            RawContigHit(
                                query_contig=qctg.contig_id,
                                target_contig=tid,
                                q_start=max(1, rq_start),
                                q_end=min(qlen, rq_end),
                                t_start=max(1, t0 + 1),
                                t_end=min(tlen, t0 + comp_len),
                                strand=strand,
                                identity=round(pident, 2),
                                align_length=comp_len,
                                evalue=0.0,
                                bitscore=round(comp_len * (pident / 100.0), 1),
                                align_type="nucleotide",
                            )
                        )
        return _deduplicate_overlapping_hits(hits)


def _deduplicate_overlapping_hits(hits: List[RawContigHit]) -> List[RawContigHit]:
    """对角线相邻桶可能产生高度重叠命中，按分值保留最优非冗余区段。"""
    if len(hits) <= 1:
        return hits
    ordered = sorted(hits, key=lambda h: (h.bitscore, h.align_length), reverse=True)
    kept: List[RawContigHit] = []
    for cand in ordered:
        redundant = False
        for prev in kept:
            if (
                prev.query_contig == cand.query_contig
                and prev.target_contig == cand.target_contig
                and prev.strand == cand.strand
            ):
                q_ov = min(prev.q_end, cand.q_end) - max(prev.q_start, cand.q_start)
                t_ov = min(prev.t_end, cand.t_end) - max(prev.t_start, cand.t_start)
                if q_ov > 0.7 * cand.align_length and t_ov > 0.7 * cand.align_length:
                    redundant = True
                    break
        if not redundant:
            kept.append(cand)
    return kept
