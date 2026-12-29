# -*- coding: utf-8 -*-
"""
多源基因组加载、Contig 边界解析、可选原位 ORF 预测与重排 FASTA 还原工具。
严格遵守单向分层约束：仅访问 src/core、src/analysis 与 src/assembly/utils，不导入 src/backend。
"""
from __future__ import annotations

import logging
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from Bio import SeqIO

from ...assembly.utils.path_resolver import get_candidate_safe_work_dirs
from ...core.assembly_db import assembly_db
from ...core.assembly_storage import AssemblyStorage
from ..annotation.manager import get_annotation_manager
from .types import (
    ContigSegment,
    SyntenyFeature,
    SyntenyGenomeSource,
    SyntenyGenomeTrack,
    SyntenyStrand,
)

logger = logging.getLogger("analysis.synteny.loader")

_REVCOMP_TABLE = str.maketrans("ACGTURYKMSWBDHVNacgturykmswbdhvn", "TGCAAYRMKWSVHDBNtgcaayrmkwsvhdbn")
_GBK_EXTENSIONS = frozenset({".gb", ".gbk", ".gbff", ".genbank"})
_WGS_SEQ_TYPES = frozenset({"wgs", "complete", "complete genome", "whole genome", "genome"})


def reverse_complement(seq: str) -> str:
    return seq.translate(_REVCOMP_TABLE)[::-1]


def compute_gc_percent(seq: str) -> float:
    if not seq:
        return 0.0
    up = seq.upper()
    gc = up.count("G") + up.count("C")
    atgc = gc + up.count("A") + up.count("T")
    if atgc == 0:
        return 0.0
    return round((gc / atgc) * 100.0, 2)


def compute_n50(lengths: List[int]) -> int:
    if not lengths:
        return 0
    sorted_lens = sorted(lengths, reverse=True)
    half = sum(sorted_lens) / 2.0
    acc = 0
    for item in sorted_lens:
        acc += item
        if acc >= half:
            return item
    return sorted_lens[-1]


@dataclass
class LoadedContig:
    """内存态 Contig（携带完整核酸序列，序列化时不写入 result.json）。"""

    contig_id: str
    header: str
    sequence: str
    original_index: int
    gc_percent: float
    depth: float = 0.0
    is_circular: bool = False
    display_order: int = 0
    offset_start: int = 0
    offset_end: int = 0
    orientation: SyntenyStrand = "+"
    flipped: bool = False
    unplaced: bool = False
    circular_shift_bp: int = 0
    ref_anchor_start: Optional[int] = None
    ref_anchor_end: Optional[int] = None

    @property
    def length(self) -> int:
        return len(self.sequence)

    def transformed_sequence(self) -> str:
        """按当前翻转与环状旋转参数生成变换后的核酸序列。"""
        seq = self.sequence
        if self.flipped:
            seq = reverse_complement(seq)
        if self.circular_shift_bp > 0 and len(seq) > 0:
            shift = self.circular_shift_bp % len(seq)
            if shift > 0:
                seq = seq[shift:] + seq[:shift]
        return seq

    def to_segment(self) -> ContigSegment:
        return ContigSegment(
            contig_id=self.contig_id,
            original_index=self.original_index,
            display_order=self.display_order,
            length=self.length,
            gc_percent=self.gc_percent,
            depth=self.depth,
            is_circular=self.is_circular,
            offset_start=self.offset_start,
            offset_end=self.offset_end,
            orientation=self.orientation,
            flipped=self.flipped,
            unplaced=self.unplaced,
            circular_shift_bp=self.circular_shift_bp,
            ref_anchor_start=self.ref_anchor_start,
            ref_anchor_end=self.ref_anchor_end,
        )


@dataclass
class LoadedFeature:
    """内存态基因特征（含可选蛋白翻译用于蛋白共线性比对）。"""

    locus_tag: str
    contig_id: str
    contig_start: int
    contig_end: int
    strand: SyntenyStrand
    feature_type: str = "CDS"
    product: str = "hypothetical protein"
    category: str = ""
    translation: str = ""
    predicted: bool = False


@dataclass
class LoadedGenome:
    """共线性分析管线中的单基因组完整内存对象。"""

    genome_id: str
    label: str
    source_kind: str
    source_id: str
    source_path: str
    sample_id: Optional[str] = None
    sample_type: Optional[str] = None
    has_annotation: bool = False
    orf_predicted: bool = False
    is_reference: bool = False
    contigs: List[LoadedContig] = field(default_factory=list)
    features: List[LoadedFeature] = field(default_factory=list)

    @property
    def total_length(self) -> int:
        return sum(c.length for c in self.contigs)

    def refresh_offsets(self) -> None:
        """按当前 contigs 排列重算连续的 0-based offset_start / offset_end 与 display_order。"""
        offset = 0
        for idx, contig in enumerate(self.contigs):
            contig.display_order = idx
            contig.offset_start = offset
            offset += contig.length
            contig.offset_end = offset

    def concat_sequence(self, transformed: bool = True) -> str:
        if transformed:
            return "".join(c.transformed_sequence() for c in self.contigs)
        return "".join(c.sequence for c in self.contigs)

    def to_track(self) -> SyntenyGenomeTrack:
        self.refresh_offsets()
        contig_map = {c.contig_id: c for c in self.contigs}
        track_features: List[SyntenyFeature] = []
        for feat in self.features:
            ctg = contig_map.get(feat.contig_id)
            if ctg is None:
                continue
            g_start, g_end, g_strand = transform_contig_coords(
                ctg, feat.contig_start, feat.contig_end, feat.strand
            )
            track_features.append(
                SyntenyFeature(
                    locus_tag=feat.locus_tag,
                    contig_id=feat.contig_id,
                    start=ctg.offset_start + g_start,
                    end=ctg.offset_start + g_end,
                    contig_start=g_start,
                    contig_end=g_end,
                    strand=g_strand,
                    feature_type=feat.feature_type,
                    product=feat.product,
                    category=feat.category,
                    predicted=feat.predicted,
                )
            )
        track_features.sort(key=lambda item: (item.start, item.end))
        lengths = [c.length for c in self.contigs]
        total_len = sum(lengths)
        avg_gc = (
            round(sum(c.gc_percent * c.length for c in self.contigs) / total_len, 2)
            if total_len > 0
            else 0.0
        )
        return SyntenyGenomeTrack(
            genome_id=self.genome_id,
            label=self.label,
            source_kind=self.source_kind,  # type: ignore[arg-type]
            source_id=self.source_id,
            sample_id=self.sample_id,
            sample_type=self.sample_type,
            source_path=self.source_path,
            total_length=total_len,
            contig_count=len(self.contigs),
            n50=compute_n50(lengths),
            gc_percent=avg_gc,
            has_annotation=self.has_annotation,
            orf_predicted=self.orf_predicted,
            is_reference=self.is_reference,
            contigs=[c.to_segment() for c in self.contigs],
            features=track_features,
        )


def transform_contig_coords(
    contig: LoadedContig | ContigSegment,
    start_1based: int,
    end_1based: int,
    strand: SyntenyStrand = "+",
) -> Tuple[int, int, SyntenyStrand]:
    """将原始 Contig 内 1-based 坐标按 flipped + circular_shift_bp 映射到变换后坐标。"""
    length = max(1, contig.length)
    s = max(1, min(length, int(start_1based)))
    e = max(1, min(length, int(end_1based)))
    if s > e:
        s, e = e, s
    out_strand: SyntenyStrand = strand

    if contig.flipped:
        s, e = length - e + 1, length - s + 1
        out_strand = "-" if out_strand == "+" else "+"

    shift = contig.circular_shift_bp % length if contig.circular_shift_bp > 0 else 0
    if shift > 0:
        s = ((s - 1 - shift) % length) + 1
        e = ((e - 1 - shift) % length) + 1
        if s > e:
            s, e = 1, max(e, 1)

    return s, max(s, e), out_strand


def find_assembly_fasta_core(
    task_id: str,
    task_dir: Path,
    prefer_standardized: bool = True,
) -> Optional[Path]:
    """不依赖 backend 服务层定位拼接产物 FASTA（噬菌体任务优先标准化产物）。"""
    candidates: List[Path] = []
    if prefer_standardized:
        candidates.append(task_dir / "assembly_phage_standardized.fasta")
    candidates.extend(
        [
            task_dir / "assemblerstep" / "assembly_run" / "assembly.fasta",
            task_dir / "assembly_run" / "assembly.fasta",
            task_dir / "assembly.fasta",
            task_dir / "assemblerstep" / "assembly.fasta",
        ]
    )
    for sw_dir in get_candidate_safe_work_dirs(task_id):
        candidates.append(sw_dir / "assembly_run" / "assembly.fasta")
        candidates.append(sw_dir / "assembly.fasta")

    for cand in candidates:
        if cand.is_file() and cand.stat().st_size > 0:
            return cand

    if task_dir.is_dir():
        for found in task_dir.rglob("assembly.fasta"):
            if found.is_file() and found.stat().st_size > 0:
                return found
    return None


def _parse_header_meta(header: str, seq: str) -> Tuple[float, float, bool]:
    low = header.lower()
    depth_match = re.search(r"(?:depth[=:]|cov[=_:]|coverage[=:])(\d+\.?\d*)", low)
    depth = float(depth_match.group(1)) if depth_match else 0.0
    is_circ = any(tok in low for tok in ("circular=true", "circular=y", "topology=circular", "_circular"))
    gc = compute_gc_percent(seq)
    return gc, depth, is_circ


def parse_fasta_file(path: Path) -> List[LoadedContig]:
    """流式读取 FASTA 文件并保留每个 Contig 原始边界与头信息。"""
    contigs: List[LoadedContig] = []
    cur_header: Optional[str] = None
    cur_chunks: List[str] = []
    seen_ids: Dict[str, int] = {}

    def _flush(header: str, chunks: List[str]) -> None:
        seq = "".join(chunks).upper()
        if not seq:
            return
        raw_id = header.split()[0].lstrip(">") or f"contig_{len(contigs) + 1}"
        count = seen_ids.get(raw_id, 0)
        seen_ids[raw_id] = count + 1
        cid = raw_id if count == 0 else f"{raw_id}_{count + 1}"
        gc, depth, is_circ = _parse_header_meta(header, seq)
        contigs.append(
            LoadedContig(
                contig_id=cid,
                header=header.lstrip(">"),
                sequence=seq,
                original_index=len(contigs),
                gc_percent=gc,
                depth=depth,
                is_circular=is_circ,
            )
        )

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(">"):
                if cur_header is not None:
                    _flush(cur_header, cur_chunks)
                cur_header = line
                cur_chunks = []
            else:
                cur_chunks.append(line)
        if cur_header is not None:
            _flush(cur_header, cur_chunks)
    return contigs


def parse_genbank_file(path: Path) -> Tuple[List[LoadedContig], List[LoadedFeature]]:
    """解析 GenBank 文件，保留 Contig 边界与全部 CDS/RNA 特征及蛋白翻译。"""
    contigs: List[LoadedContig] = []
    features: List[LoadedFeature] = []
    seen_ids: Dict[str, int] = {}

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for rec in SeqIO.parse(fh, "genbank"):
            seq = str(rec.seq).upper()
            if not seq:
                continue
            raw_id = str(rec.id or rec.name or f"contig_{len(contigs) + 1}").strip()
            count = seen_ids.get(raw_id, 0)
            seen_ids[raw_id] = count + 1
            cid = raw_id if count == 0 else f"{raw_id}_{count + 1}"
            topo = str((rec.annotations or {}).get("topology", "")).lower()
            is_circ = topo == "circular"
            contigs.append(
                LoadedContig(
                    contig_id=cid,
                    header=str(rec.description or cid),
                    sequence=seq,
                    original_index=len(contigs),
                    gc_percent=compute_gc_percent(seq),
                    depth=0.0,
                    is_circular=is_circ,
                )
            )
            for idx, feat in enumerate(rec.features, start=1):
                if feat.type not in ("CDS", "tRNA", "rRNA", "tmRNA", "CRISPR"):
                    continue
                if feat.location is None:
                    continue
                quals = feat.qualifiers
                ltag = str((quals.get("locus_tag") or quals.get("gene") or [f"{cid}_F{idx:03d}"])[0])
                prod = str((quals.get("product") or ["hypothetical protein"])[0])
                cat = str((quals.get("category") or quals.get("function") or [""])[0])
                trans = str((quals.get("translation") or [""])[0]).strip()
                st = int(feat.location.start) + 1
                en = int(feat.location.end)
                strand: SyntenyStrand = "-" if feat.location.strand == -1 else "+"
                features.append(
                    LoadedFeature(
                        locus_tag=ltag,
                        contig_id=cid,
                        contig_start=max(1, st),
                        contig_end=max(st, en),
                        strand=strand,
                        feature_type=str(feat.type),
                        product=prod,
                        category=cat,
                        translation=trans,
                        predicted=False,
                    )
                )
    return contigs, features


def predict_orfs_in_situ(genome: LoadedGenome) -> int:
    """
    函数内延迟导入 pyrodigal，为未注释拼接 FASTA 快速原位预测 ORF。
    缺失 pyrodigal 时优雅返回 0，确保离线 CI 兼容。
    """
    if genome.features:
        return len(genome.features)
    try:
        import pyrodigal  # type: ignore[import-untyped]
    except Exception as exc:
        logger.debug("pyrodigal 不可用，跳过原位 ORF 预测: %s", exc)
        return 0

    total_len = genome.total_length
    if total_len < 300:
        return 0

    meta_mode = total_len < 20000
    finder = pyrodigal.GeneFinder(meta=meta_mode)
    if not meta_mode:
        try:
            train_seq = "".join(c.sequence for c in genome.contigs if c.length >= 200)
            if len(train_seq) >= 20000:
                finder.train(train_seq)
            else:
                finder = pyrodigal.GeneFinder(meta=True)
        except Exception as exc:
            logger.debug("pyrodigal 训练退回 meta 模式 (%s): %s", genome.label, exc)
            finder = pyrodigal.GeneFinder(meta=True)

    predicted: List[LoadedFeature] = []
    idx = 0
    for ctg in genome.contigs:
        if ctg.length < 150:
            continue
        try:
            genes = finder.find_genes(ctg.sequence)
        except Exception as exc:
            logger.debug("Contig %s 原位 ORF 预测失败: %s", ctg.contig_id, exc)
            continue
        for gene in genes:
            idx += 1
            strand: SyntenyStrand = "-" if int(gene.strand) < 0 else "+"
            try:
                aa_seq = str(gene.translate(include_stop=False))
            except Exception:
                aa_seq = ""
            predicted.append(
                LoadedFeature(
                    locus_tag=f"{genome.genome_id}_ORF_{idx:04d}",
                    contig_id=ctg.contig_id,
                    contig_start=max(1, int(gene.begin)),
                    contig_end=max(int(gene.begin), int(gene.end)),
                    strand=strand,
                    feature_type="CDS",
                    product="predicted ORF",
                    category="Hypothetical",
                    translation=aa_seq,
                    predicted=True,
                )
            )
    if predicted:
        genome.features = predicted
        genome.orf_predicted = True
    return len(predicted)


def _resolve_biobank_db_paths(root_dir: Path) -> Tuple[Path, Path]:
    db_root = root_dir / "database"
    strain_db = db_root / "strain.db"
    seq_db = db_root / "sequences.db"
    return strain_db, seq_db


def _load_biobank_genome(spec: SyntenyGenomeSource, root_dir: Path, genome_id: str) -> LoadedGenome:
    """从菌毒种库加载样本关联的拼接/注释产物或 sequences.db 里的 WGS 序列。"""
    strain_db, seq_db = _resolve_biobank_db_paths(root_dir)
    sample_id = spec.source_id.strip()
    label = spec.label.strip() or sample_id

    # 1. 优先查 sample_analysis_links 中已完成的 annotation / assembly 产物路径
    if strain_db.is_file():
        try:
            with closing(sqlite3.connect(strain_db)) as conn:
                conn.row_factory = sqlite3.Row
                rec = conn.execute(
                    "SELECT id, name, species, sample_type, sequence FROM records WHERE id = ?",
                    (sample_id,),
                ).fetchone()
                if rec:
                    label = spec.label.strip() or str(rec["name"] or sample_id)
                has_links = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sample_analysis_links'"
                ).fetchone()
                if has_links:
                    links = conn.execute(
                        """
                        SELECT module, task_id, result_path
                        FROM sample_analysis_links
                        WHERE sample_id = ? AND status = 'completed'
                        ORDER BY updated_at DESC, created_at DESC
                        """,
                        (sample_id,),
                    ).fetchall()
                    for link in links:
                        mod = str(link["module"] or "")
                        tid = str(link["task_id"] or "")
                        rpath = str(link["result_path"] or "").strip()
                        if mod == "annotation" and tid:
                            sub_spec = SyntenyGenomeSource(
                                source_kind="annotation",
                                source_id=tid,
                                label=label,
                                sample_id=sample_id,
                                sample_type=spec.sample_type,
                            )
                            return load_genome_source(sub_spec, root_dir, genome_id=genome_id)
                        if mod == "assembly" and tid:
                            sub_spec = SyntenyGenomeSource(
                                source_kind="assembly",
                                source_id=tid,
                                label=label,
                                prefer_standardized=spec.prefer_standardized,
                                sample_id=sample_id,
                                sample_type=spec.sample_type,
                            )
                            return load_genome_source(sub_spec, root_dir, genome_id=genome_id)
                        if rpath and Path(rpath).is_file():
                            sub_spec = SyntenyGenomeSource(
                                source_kind="file",
                                source_id=sample_id,
                                label=label,
                                file_path=rpath,
                                sample_id=sample_id,
                                sample_type=spec.sample_type,
                            )
                            return load_genome_source(sub_spec, root_dir, genome_id=genome_id)
        except Exception as exc:
            logger.warning("读取菌毒种库关联任务失败 (%s): %s", sample_id, exc)

    # 2. 从 sequences.db 查找该样本最长的 WGS 序列
    if seq_db.is_file():
        try:
            with closing(sqlite3.connect(seq_db)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT id, title, seq_type, sequence
                    FROM sequences
                    WHERE sample_id = ? AND sequence IS NOT NULL AND length(sequence) >= 200
                    ORDER BY length(sequence) DESC
                    """,
                    (sample_id,),
                ).fetchall()
                if rows:
                    contigs: List[LoadedContig] = []
                    for idx, row in enumerate(rows):
                        seq = re.sub(r"\s+", "", str(row["sequence"] or "")).upper()
                        if len(seq) < 200:
                            continue
                        cid = str(row["title"] or f"{sample_id}_seq_{idx + 1}").split()[0]
                        contigs.append(
                            LoadedContig(
                                contig_id=cid,
                                header=str(row["title"] or cid),
                                sequence=seq,
                                original_index=len(contigs),
                                gc_percent=compute_gc_percent(seq),
                            )
                        )
                    if contigs:
                        loaded = LoadedGenome(
                            genome_id=genome_id,
                            label=label,
                            source_kind="biobank",
                            source_id=sample_id,
                            source_path=f"biobank://{sample_id}",
                            sample_id=sample_id,
                            sample_type=spec.sample_type,
                            contigs=contigs,
                        )
                        loaded.refresh_offsets()
                        return loaded
        except Exception as exc:
            logger.warning("读取 sequences.db 样本序列失败 (%s): %s", sample_id, exc)

    raise ValueError(f"菌毒种库样本 {sample_id} 未找到可用的基因组序列或拼接/注释产物")


def _load_assembly_genome(spec: SyntenyGenomeSource, genome_id: str) -> LoadedGenome:
    task_id = spec.source_id.strip()
    task = assembly_db.get_task(task_id)
    task_dir = AssemblyStorage.get_task_dir(task_id)
    fasta_path = find_assembly_fasta_core(task_id, task_dir, prefer_standardized=spec.prefer_standardized)
    if fasta_path is None and spec.file_path:
        cand = Path(spec.file_path)
        if cand.is_file():
            fasta_path = cand
    if fasta_path is None:
        raise ValueError(f"未找到拼接任务 {task_id} 的组装 FASTA 产物")

    contigs = parse_fasta_file(fasta_path)
    if not contigs:
        raise ValueError(f"拼接任务 {task_id} 的 FASTA 文件不包含有效序列")

    label = spec.label.strip() or (str(task.get("name") or "") if task else "") or task_id
    sample_id = spec.sample_id or (str(task.get("sample_id") or "") if task else "") or None
    sample_type = spec.sample_type or (str(task.get("sample_type") or "") if task else "") or None

    loaded = LoadedGenome(
        genome_id=genome_id,
        label=label,
        source_kind="assembly",
        source_id=task_id,
        source_path=str(fasta_path),
        sample_id=sample_id,
        sample_type=sample_type,
        has_annotation=False,
        contigs=contigs,
    )
    loaded.refresh_offsets()
    return loaded


def _load_annotation_genome(spec: SyntenyGenomeSource, genome_id: str) -> LoadedGenome:
    task_id = spec.source_id.strip()
    mgr = get_annotation_manager()
    res = mgr.get_task_result(task_id)
    if not res:
        raise ValueError(f"未找到注释任务: {task_id}")

    gbk_path = mgr.get_task_file_path(task_id, "gbk")
    contigs: List[LoadedContig] = []
    features: List[LoadedFeature] = []
    source_path = str(gbk_path) if gbk_path and gbk_path.is_file() else ""

    if gbk_path and gbk_path.is_file():
        contigs, features = parse_genbank_file(gbk_path)

    # 合并注释数据库结果中的丰富 PHROGs category 与翻译
    raw_feats = res.get("features") or []
    if raw_feats and contigs:
        by_locus = {f.locus_tag: f for f in features if f.locus_tag}
        default_cid = contigs[0].contig_id
        for rf in raw_feats:
            ltag = str(rf.get("locus_tag") or rf.get("id") or "")
            cat = str(rf.get("category") or rf.get("function") or "")
            prod = str(rf.get("product") or "")
            trans = str(rf.get("translation") or "")
            if ltag in by_locus:
                if cat:
                    by_locus[ltag].category = cat
                if prod:
                    by_locus[ltag].product = prod
                if trans and not by_locus[ltag].translation:
                    by_locus[ltag].translation = trans
            elif not features:
                st = int(rf.get("start") or 1)
                en = int(rf.get("end") or st)
                strand: SyntenyStrand = "-" if str(rf.get("strand") or "+") in ("-", "-1") else "+"
                features.append(
                    LoadedFeature(
                        locus_tag=ltag or f"CDS_{len(features) + 1}",
                        contig_id=str(rf.get("contig_id") or default_cid),
                        contig_start=max(1, st),
                        contig_end=max(st, en),
                        strand=strand,
                        feature_type=str(rf.get("feature_type") or "CDS"),
                        product=prod or "hypothetical protein",
                        category=cat,
                        translation=trans,
                        predicted=False,
                    )
                )

    if not contigs:
        raise ValueError(f"注释任务 {task_id} 缺少可供共线性比对的基因组 DNA 序列")

    label = spec.label.strip() or str(res.get("task_name") or task_id)
    loaded = LoadedGenome(
        genome_id=genome_id,
        label=label,
        source_kind="annotation",
        source_id=task_id,
        source_path=source_path,
        sample_id=spec.sample_id or res.get("sample_id"),
        sample_type=spec.sample_type or res.get("sample_type"),
        has_annotation=bool(features),
        contigs=contigs,
        features=features,
    )
    loaded.refresh_offsets()
    return loaded


def _load_file_genome(spec: SyntenyGenomeSource, genome_id: str) -> LoadedGenome:
    raw_path = (spec.file_path or spec.source_id or "").strip()
    if not raw_path:
        raise ValueError("本地文件基因组缺少有效 file_path")
    path = Path(raw_path)
    if not path.is_file():
        raise ValueError(f"基因组文件不存在: {raw_path}")

    features: List[LoadedFeature] = []
    if path.suffix.lower() in _GBK_EXTENSIONS:
        contigs, features = parse_genbank_file(path)
    else:
        contigs = parse_fasta_file(path)

    if not contigs:
        raise ValueError(f"文件 {path.name} 未解析出任何有效核酸序列")

    label = spec.label.strip() or path.stem
    loaded = LoadedGenome(
        genome_id=genome_id,
        label=label,
        source_kind="file",
        source_id=spec.source_id or path.name,
        source_path=str(path),
        sample_id=spec.sample_id,
        sample_type=spec.sample_type,
        has_annotation=bool(features),
        contigs=contigs,
        features=features,
    )
    loaded.refresh_offsets()
    return loaded


def load_genome_source(
    spec: SyntenyGenomeSource,
    root_dir: Path,
    genome_id: Optional[str] = None,
    predict_orf_if_missing: bool = False,
) -> LoadedGenome:
    """统一入口：按 source_kind 加载单个基因组，并在需要时原位预测 ORF。"""
    gid = genome_id or spec.source_id or f"genome_{abs(hash(spec.label)) % 100000}"
    if spec.source_kind == "assembly":
        loaded = _load_assembly_genome(spec, gid)
    elif spec.source_kind == "annotation":
        loaded = _load_annotation_genome(spec, gid)
    elif spec.source_kind == "biobank":
        loaded = _load_biobank_genome(spec, root_dir, gid)
    else:
        loaded = _load_file_genome(spec, gid)

    if predict_orf_if_missing and not loaded.features:
        predict_orfs_in_situ(loaded)
    return loaded


def _load_raw_contigs_for_track(track: SyntenyGenomeTrack) -> Dict[str, LoadedContig]:
    if not track.source_path:
        raise ValueError(f"基因组 {track.label} 缺少源文件路径，无法导出或提取序列")
    if track.source_path.startswith("biobank://"):
        sample_id = track.source_path.replace("biobank://", "", 1)
        root_dir = Path(__file__).resolve().parents[3]
        loaded = _load_biobank_genome(
            SyntenyGenomeSource(source_kind="biobank", source_id=sample_id, label=track.label),
            root_dir,
            track.genome_id,
        )
        return {c.contig_id: c for c in loaded.contigs}

    path = Path(track.source_path)
    if not path.is_file():
        raise ValueError(f"源基因组文件已不存在: {track.source_path}")
    if path.suffix.lower() in _GBK_EXTENSIONS:
        contigs, _ = parse_genbank_file(path)
    else:
        contigs = parse_fasta_file(path)
    return {c.contig_id: c for c in contigs}


def reconstruct_reordered_fasta(track: SyntenyGenomeTrack) -> str:
    """根据共线性分析计算出的 Contig 排序、翻转与环状偏移，还原重排定向后的 FASTA 文本。"""
    raw_map = _load_raw_contigs_for_track(track)
    lines: List[str] = []
    ordered_segs = sorted(track.contigs, key=lambda c: c.display_order)
    for seg in ordered_segs:
        raw_ctg = raw_map.get(seg.contig_id)
        if raw_ctg is None:
            continue
        seq = raw_ctg.sequence
        if seg.flipped:
            seq = reverse_complement(seq)
        if seg.circular_shift_bp > 0 and len(seq) > 0:
            shift = seg.circular_shift_bp % len(seq)
            if shift > 0:
                seq = seq[shift:] + seq[:shift]
        meta_tags = [
            f"length={len(seq)}",
            f"orientation={seg.orientation}",
            f"flipped={'true' if seg.flipped else 'false'}",
            f"unplaced={'true' if seg.unplaced else 'false'}",
        ]
        if seg.circular_shift_bp > 0:
            meta_tags.append(f"circular_shift={seg.circular_shift_bp}")
        lines.append(f">{seg.contig_id} {' '.join(meta_tags)}")
        for i in range(0, len(seq), 80):
            lines.append(seq[i : i + 80])
    return "\n".join(lines) + ("\n" if lines else "")


def extract_region_fasta(
    track: SyntenyGenomeTrack,
    start: int,
    end: int,
    contig_id: Optional[str] = None,
    use_reordered: bool = True,
) -> str:
    """按全局坐标或指定 Contig 坐标提取真实 DNA 区间 FASTA（支持一键发往 BLAST 检索）。"""
    raw_map = _load_raw_contigs_for_track(track)
    s_req, e_req = (start, end) if start <= end else (end, start)

    if contig_id:
        seg = next((c for c in track.contigs if c.contig_id == contig_id), None)
        raw_ctg = raw_map.get(contig_id)
        if seg is None or raw_ctg is None:
            raise ValueError(f"未在基因组 {track.label} 中找到 Contig: {contig_id}")
        seq = raw_ctg.sequence
        if use_reordered:
            if seg.flipped:
                seq = reverse_complement(seq)
            if seg.circular_shift_bp > 0 and len(seq) > 0:
                shift = seg.circular_shift_bp % len(seq)
                if shift > 0:
                    seq = seq[shift:] + seq[:shift]
        s_clamped = max(1, min(len(seq), s_req))
        e_clamped = max(s_clamped, min(len(seq), e_req))
        subseq = seq[s_clamped - 1 : e_clamped]
        header = f">{track.label}|{contig_id}:{s_clamped}-{e_clamped} length={len(subseq)}"
    else:
        ordered_segs = sorted(track.contigs, key=lambda c: c.display_order)
        chunks: List[str] = []
        for seg in ordered_segs:
            raw_ctg = raw_map.get(seg.contig_id)
            if raw_ctg is None:
                continue
            seq = raw_ctg.sequence
            if use_reordered:
                if seg.flipped:
                    seq = reverse_complement(seq)
                if seg.circular_shift_bp > 0 and len(seq) > 0:
                    shift = seg.circular_shift_bp % len(seq)
                    if shift > 0:
                        seq = seq[shift:] + seq[:shift]
            chunks.append(seq)
        full_seq = "".join(chunks)
        if not full_seq:
            raise ValueError(f"基因组 {track.label} 序列为空")
        s_clamped = max(1, min(len(full_seq), s_req))
        e_clamped = max(s_clamped, min(len(full_seq), e_req))
        subseq = full_seq[s_clamped - 1 : e_clamped]
        header = f">{track.label}:{s_clamped}-{e_clamped} length={len(subseq)}"

    lines = [header] + [subseq[i : i + 80] for i in range(0, len(subseq), 80)]
    return "\n".join(lines) + "\n"


def list_synteny_sources(root_dir: Path) -> Dict[str, Any]:
    """聚合可用于共线性分析的拼接任务、注释任务与菌毒种库已测序样本列表。"""
    assemblies: List[Dict[str, Any]] = []
    try:
        for task in assembly_db.get_history(limit=150):
            if task.get("status") != "completed":
                continue
            tid = str(task.get("id") or "")
            if not tid:
                continue
            task_dir = AssemblyStorage.get_task_dir(tid)
            fasta_path = find_assembly_fasta_core(tid, task_dir, prefer_standardized=True)
            if fasta_path is None:
                continue
            raw_res = task.get("results")
            res: Dict[str, Any] = raw_res if isinstance(raw_res, dict) else {}
            raw_cfg = task.get("config")
            cfg: Dict[str, Any] = raw_cfg if isinstance(raw_cfg, dict) else {}
            raw_cfg_params = cfg.get("params")
            cfg_params: Dict[str, Any] = raw_cfg_params if isinstance(raw_cfg_params, dict) else {}
            assemblies.append(
                {
                    "task_id": tid,
                    "name": str(task.get("name") or tid),
                    "sample_id": task.get("sample_id") or "",
                    "sample_type": str(task.get("sample_type") or "BACTERIA"),
                    "tech": str(task.get("tech") or "NGS"),
                    "engine": str(res.get("engine") or cfg_params.get("engine") or "NGCS"),
                    "total_length": int(res.get("total_length") or 0),
                    "contigs": int(res.get("contigs") or 0),
                    "n50": int(res.get("n50") or 0),
                    "gc_percent": float(res.get("gc_percent") or 0.0),
                    "is_circular": bool(res.get("is_circular", False)),
                    "standardized": fasta_path.name == "assembly_phage_standardized.fasta",
                    "fasta_path": str(fasta_path),
                    "created_at": task.get("created_at") or 0,
                }
            )
    except Exception as exc:
        logger.warning("读取拼接任务数据源失败: %s", exc)

    annotations: List[Dict[str, Any]] = []
    try:
        for t in get_annotation_manager().list_history(limit=150):
            if t.get("status") != "completed":
                continue
            raw_summary = t.get("summary")
            summary: Dict[str, Any] = raw_summary if isinstance(raw_summary, dict) else {}
            annotations.append(
                {
                    "task_id": str(t["task_id"]),
                    "task_name": str(t["task_name"]),
                    "sample_type": str(t.get("sample_type") or "PHAGE"),
                    "feature_count": int(t.get("feature_count") or summary.get("cds_count") or 0),
                    "genome_length": int(summary.get("total_length") or summary.get("genome_length") or 0),
                    "created_at": str(t.get("created_at") or ""),
                }
            )
    except Exception as exc:
        logger.warning("读取注释任务数据源失败: %s", exc)

    biobank_samples: List[Dict[str, Any]] = []
    strain_db, seq_db = _resolve_biobank_db_paths(root_dir)
    if strain_db.is_file():
        try:
            linked_ids: Dict[str, str] = {}
            with closing(sqlite3.connect(strain_db)) as conn:
                conn.row_factory = sqlite3.Row
                has_links = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sample_analysis_links'"
                ).fetchone()
                if has_links:
                    for row in conn.execute(
                        """
                        SELECT sample_id, module
                        FROM sample_analysis_links
                        WHERE status = 'completed' AND module IN ('assembly', 'annotation')
                        ORDER BY updated_at DESC
                        """
                    ).fetchall():
                        sid = str(row["sample_id"])
                        if sid not in linked_ids:
                            linked_ids[sid] = str(row["module"])

                wgs_seq_ids: Dict[str, int] = {}
                if seq_db.is_file():
                    with closing(sqlite3.connect(seq_db)) as sconn:
                        sconn.row_factory = sqlite3.Row
                        has_seq = sconn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sequences'"
                        ).fetchone()
                        if has_seq:
                            for srow in sconn.execute(
                                """
                                SELECT sample_id, seq_type, MAX(length(sequence)) AS max_len
                                FROM sequences
                                WHERE sequence IS NOT NULL AND length(sequence) >= 1000
                                GROUP BY sample_id
                                """
                            ).fetchall():
                                st = str(srow["seq_type"] or "").strip().lower()
                                mlen = int(srow["max_len"] or 0)
                                if st in _WGS_SEQ_TYPES or mlen >= 5000:
                                    wgs_seq_ids[str(srow["sample_id"])] = mlen

                candidate_ids = sorted(set(linked_ids.keys()) | set(wgs_seq_ids.keys()))
                if candidate_ids:
                    placeholders = ",".join("?" for _ in candidate_ids[:200])
                    recs = conn.execute(
                        f"SELECT id, name, species, sample_type FROM records WHERE id IN ({placeholders})",
                        candidate_ids[:200],
                    ).fetchall()
                    for r in recs:
                        sid = str(r["id"])
                        biobank_samples.append(
                            {
                                "sample_id": sid,
                                "name": str(r["name"] or sid),
                                "species": str(r["species"] or ""),
                                "sample_type": str(r["sample_type"] or "BACTERIA"),
                                "linked_module": linked_ids.get(sid, "sequence"),
                                "seq_length": wgs_seq_ids.get(sid, 0),
                            }
                        )
        except Exception as exc:
            logger.warning("读取菌毒种库已测序样本失败: %s", exc)

    return {
        "assemblies": assemblies,
        "annotations": annotations,
        "biobank_samples": biobank_samples,
    }
