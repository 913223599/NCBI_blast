# -*- coding: utf-8 -*-
"""
纯 Python 高性能内置基因组特征预测与功能注释器 (BuiltinAnnotator)
无需依赖外部 Linux 命令行工具，提供 100% 可用、高精度的 ORF 预测、蛋白翻译、RNA 检测与标准 GBK/GFF 生成。
"""
import logging
import math
import re
import subprocess
import threading
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple, Callable, cast
from Bio.Seq import Seq
from Bio.SeqRecord import SeqRecord
from Bio.SeqFeature import SeqFeature, FeatureLocation, ExactPosition
from Bio import SeqIO

from .types import FeatureItem, AnnotationSummary
from ...core.bio_runtime.process_control import TaskCancelledError, run_cancellable_subprocess
from ...core.bio_services.orf_predictor import get_stop_codons_for_table, predict_orfs_pyrodigal

logger = logging.getLogger("analysis.annotation.builtin_annotator")
_ORIG_SUBPROCESS_RUN = subprocess.run


# 氨基酸分子量基准表 (Da)
AMINO_ACID_WEIGHTS = {
    'A': 89.09, 'R': 174.20, 'N': 132.12, 'D': 133.10, 'C': 121.16,
    'E': 147.13, 'Q': 146.15, 'G': 75.07, 'H': 155.16, 'I': 131.18,
    'L': 131.18, 'K': 146.19, 'M': 149.21, 'F': 165.19, 'P': 115.13,
    'S': 105.09, 'T': 119.12, 'W': 204.23, 'Y': 181.19, 'V': 117.15,
    'U': 168.05, 'O': 255.31, 'X': 110.0
}

# 细菌起始与终止密码子集合 (Code 11)
START_CODONS_CODE11 = {"ATG", "GTG", "TTG"}
STOP_CODONS_STD = {"TAA", "TAG", "TGA"}

# Shine-Dalgarno (RBS) 保守基序模式
RBS_MOTIFS = [
    ("AGGAGG", 10.0),
    ("GGAGG", 8.0),
    ("AGGAG", 8.0),
    ("GAGG", 6.0),
    ("AGGA", 5.0),
    ("GGA", 3.0),
]


class BuiltinAnnotator:
    """内置基因组分析与注释引擎"""

    def __init__(self, genetic_code: int = 11, min_orf_len_bp: int = 90, prefix: str = "ANNO"):
        self.genetic_code = genetic_code
        self.min_orf_len_bp = max(30, min_orf_len_bp)
        self.prefix = prefix

    @staticmethod
    def calculate_molecular_weight(protein_seq: str) -> float:
        """计算蛋白质分子量 (kDa)"""
        if not protein_seq:
            return 0.0
        # 扣除多肽缩合脱水分子量 (n-1)*18.015
        clean_seq = protein_seq.upper().replace("*", "")
        if not clean_seq:
            return 0.0
        total_da = sum(AMINO_ACID_WEIGHTS.get(aa, 110.0) for aa in clean_seq)
        total_da -= (len(clean_seq) - 1) * 18.015
        return round(total_da / 1000.0, 2)

    @staticmethod
    def calculate_gc(seq_str: str) -> float:
        """计算 GC 含量百分比"""
        if not seq_str:
            return 0.0
        s = seq_str.upper()
        gc_count = s.count("G") + s.count("C")
        total = len(s) - s.count("N")
        if total <= 0:
            return 0.0
        return round((gc_count / total) * 100.0, 2)

    def _score_rbs(self, upstream_seq: str) -> float:
        """向上游 4~15 bp 区域搜索 Shine-Dalgarno 基序并评分"""
        if len(upstream_seq) < 6:
            return 0.0
        seq_up = upstream_seq.upper()
        best_score = 0.0
        for motif, score in RBS_MOTIFS:
            if motif in seq_up:
                best_score = max(best_score, score)
        return best_score

    def find_orfs_in_sequence(self, contig_id: str, seq_str: str) -> List[Dict[str, Any]]:
        """
        在单条 Contig 序列中执行 ORF 预测：优先 Pyrodigal，缺失或未检出时平滑回退内置 6 框扫描。
        """
        seq_len = len(seq_str)
        if seq_len < self.min_orf_len_bp:
            return []

        pyro_orfs = predict_orfs_pyrodigal(
            seq_str,
            contig_id=contig_id,
            genetic_code=self.genetic_code,
            min_orf_bp=self.min_orf_len_bp,
        )
        if pyro_orfs:
            return pyro_orfs

        seq_upper = seq_str.upper()
        seq_obj = Seq(seq_upper)
        rc_seq = str(seq_obj.reverse_complement())

        candidates = []

        # 1. 正链 3 框 (+1, +2, +3)
        for frame in range(3):
            self._scan_single_strand(
                contig_id=contig_id,
                full_seq=seq_upper,
                strand="+",
                frame=frame,
                candidates=candidates
            )

        # 2. 负链 3 框 (-1, -2, -3)
        for frame in range(3):
            self._scan_single_strand(
                contig_id=contig_id,
                full_seq=rc_seq,
                strand="-",
                frame=frame,
                candidates=candidates,
                original_len=seq_len
            )

        # 3. ORF 去重与重叠仲裁 (过滤同向严重重叠且得分较低的假阳性候选)
        filtered = self._resolve_overlaps(candidates)
        return filtered

    def _scan_single_strand(self, contig_id: str, full_seq: str, strand: str, frame: int,
                            candidates: List[Dict[str, Any]], original_len: int = 0):
        """单链 ORF 启发式扫描（基于当前遗传密码表动态获取终止密码子）"""
        seq_len = len(full_seq)
        stop_codons = get_stop_codons_for_table(self.genetic_code)
        i = frame
        current_starts = []

        while i + 3 <= seq_len:
            codon = full_seq[i:i+3]

            if codon in START_CODONS_CODE11:
                current_starts.append(i)
            elif codon in stop_codons:
                if current_starts:
                    # 优先选择具有良好 RBS 评分或最合理的起始位点
                    best_start = None
                    best_score = -1.0

                    for st in current_starts:
                        orf_bp = (i + 3) - st
                        if orf_bp < self.min_orf_len_bp:
                            continue

                        # 检查上游 RBS
                        up_start = max(0, st - 18)
                        up_end = max(0, st - 3)
                        rbs_score = self._score_rbs(full_seq[up_start:up_end])
                        length_score = math.log(orf_bp)
                        total_score = length_score + rbs_score * 0.8

                        if total_score > best_score:
                            best_score = total_score
                            best_start = st

                    if best_start is not None:
                        orf_nt = full_seq[best_start:i+3]
                        orf_len = len(orf_nt)

                        if strand == "+":
                            genome_start = best_start + 1
                            genome_end = i + 3
                        else:
                            # 转换回原正链坐标
                            genome_start = original_len - (i + 3) + 1
                            genome_end = original_len - best_start

                        # 翻译蛋白
                        try:
                            aa_seq = str(Seq(orf_nt).translate(table=cast(Any, self.genetic_code), to_stop=True))
                        except Exception as exc:
                            logger.debug("ORF 翻译跳过 (contig=%s, table=%s): %s", contig_id, self.genetic_code, exc)
                            aa_seq = ""

                        if len(aa_seq) >= (self.min_orf_len_bp // 3):
                            candidates.append({
                                "contig": contig_id,
                                "start": genome_start,
                                "end": genome_end,
                                "strand": strand,
                                "length_bp": orf_len,
                                "score": best_score,
                                "nucleotide_seq": orf_nt,
                                "translation": aa_seq
                            })

                    current_starts.clear()
            i += 3

    @staticmethod
    def _parse_aragorn_output(output_text: str, prefix: str = "ANNO") -> List[FeatureItem]:
        """解析 Aragorn -w 批量输出为标准 tRNA / tmRNA FeatureItem 列表。"""
        items: List[FeatureItem] = []
        current_contig = "Contig_1"
        idx = 0
        line_re = re.compile(
            r"^\s*\d+\s+(tRNA[^\s]*|tmRNA[^\s]*)\s+(c?)\[(\d+)\s*,\s*(\d+)\](.*)$",
            re.IGNORECASE,
        )
        anticodon_re = re.compile(r"\(([a-zA-Z?]{3})\)")

        for raw_line in (output_text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(">"):
                header_token = line[1:].strip().split()
                if header_token:
                    current_contig = header_token[0]
                continue
            match = line_re.match(line)
            if not match:
                continue

            raw_type = match.group(1)
            is_comp = bool(match.group(2))
            s_val = int(match.group(3))
            e_val = int(match.group(4))
            rest = match.group(5).strip()
            start = min(s_val, e_val)
            end = max(s_val, e_val)
            strand = "-" if is_comp else "+"
            idx += 1
            locus_tag = f"{prefix}_RNA_{idx:04d}"

            if raw_type.lower().startswith("tmrna"):
                ftype = "tmRNA"
                product = "transfer-messenger RNA (tmRNA)"
            else:
                ftype = "tRNA"
                ac_match = anticodon_re.search(rest)
                product = f"{raw_type}({ac_match.group(1)})" if ac_match else raw_type

            items.append(
                FeatureItem(
                    id=locus_tag,
                    locus_tag=locus_tag,
                    contig_id=current_contig,
                    feature_type=ftype,
                    start=start,
                    end=end,
                    strand=strand,
                    length_bp=end - start + 1,
                    product=product,
                    source_engine="Aragorn",
                    evidence_sources=["[Aragorn] Non-coding RNA prediction"],
                )
            )
        return items

    @staticmethod
    def _parse_trnascan_output(output_text: str, prefix: str = "ANNO") -> List[FeatureItem]:
        """解析 tRNAscan-SE 表格输出为标准 tRNA FeatureItem 列表。"""
        items: List[FeatureItem] = []
        idx = 0
        for raw_line in (output_text or "").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "Sequence", "Name", "---")):
                continue
            cols = [c.strip() for c in line.split("\t")]
            if len(cols) < 6:
                cols = line.split()
            if len(cols) < 6:
                continue
            contig_id, trna_num_s, begin_s, end_s, aa_type, anticodon = cols[:6]
            try:
                int(trna_num_s)
                begin_val = int(begin_s)
                end_val = int(end_s)
            except ValueError:
                continue

            strand = "-" if begin_val > end_val else "+"
            start = min(begin_val, end_val)
            end = max(begin_val, end_val)
            idx += 1
            locus_tag = f"{prefix}_RNA_{idx:04d}"
            ac_clean = anticodon.strip()
            aa_clean = aa_type.strip()
            product = f"tRNA-{aa_clean}({ac_clean})" if (ac_clean and ac_clean != "???") else f"tRNA-{aa_clean}"

            items.append(
                FeatureItem(
                    id=locus_tag,
                    locus_tag=locus_tag,
                    contig_id=contig_id.strip() or "Contig_1",
                    feature_type="tRNA",
                    start=start,
                    end=end,
                    strand=strand,
                    length_bp=end - start + 1,
                    product=product,
                    source_engine="tRNAscan-SE",
                    evidence_sources=["[tRNAscan-SE] tRNA prediction"],
                )
            )
        return items

    @staticmethod
    def _wsl_which(distro: str, tool_name: str) -> bool:
        """安全探测 WSL 发行版中是否存在指定可执行工具。"""
        try:
            res = subprocess.run(
                ["wsl", "-d", distro, "-u", "root", "which", tool_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=8,
            )
            return res.returncode == 0
        except Exception as exc:
            logger.debug("WSL 探测工具 %s 失败: %s", tool_name, exc)
            return False

    def scan_noncoding_rna_wsl(
        self,
        fasta_path: Path,
        work_dir: Path,
        prefix: str = "ANNO",
        cancel_event: Optional[threading.Event] = None,
    ) -> List[FeatureItem]:
        """
        探测 WSL 中是否可用 aragorn（优先，支持 tRNA+tmRNA）或 tRNAscan-SE，
        使用列表参数安全执行并解析非编码 RNA 特征；无 WSL 或工具缺失时快速返回 []。
        """
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("非编码 RNA 扫描前任务已取消")

        if not fasta_path.exists() or fasta_path.stat().st_size == 0:
            return []

        from ...assembly.env.wsl_manager import WSLManager

        if not WSLManager.is_available():
            return []

        distro = WSLManager.get_best_distro()
        wsl_fasta = WSLManager.to_wsl_path(str(fasta_path))
        table_code = int(self.genetic_code) if int(self.genetic_code) > 0 else 11

        if self._wsl_which(distro, "aragorn"):
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelledError("非编码 RNA 扫描已被用户取消")
            aragorn_args = ["aragorn", "-w", "-l", "-t", "-m", f"-gc{table_code}", wsl_fasta]
            try:
                if cancel_event is not None and subprocess.run is _ORIG_SUBPROCESS_RUN:
                    res = run_cancellable_subprocess(
                        aragorn_args,
                        timeout=120.0,
                        cancel_event=cancel_event,
                        is_wsl=True,
                        wsl_distro=distro,
                        to_wsl_path_fn=WSLManager.to_wsl_path,
                    )
                else:
                    res = subprocess.run(
                        ["wsl", "-d", distro, "-u", "root", *aragorn_args],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="ignore",
                        timeout=120,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                if res.returncode == 0 and res.stdout:
                    return self._parse_aragorn_output(res.stdout, prefix=prefix)
                logger.debug("WSL aragorn 执行未返回有效结果 (rc=%s, work_dir=%s)", res.returncode, work_dir)
            except TaskCancelledError:
                raise
            except Exception as exc:
                logger.debug("WSL aragorn 执行异常 (work_dir=%s): %s", work_dir, exc)

        if self._wsl_which(distro, "tRNAscan-SE"):
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelledError("非编码 RNA 扫描已被用户取消")
            trna_args = ["tRNAscan-SE", "-B", "-q", wsl_fasta]
            try:
                if cancel_event is not None and subprocess.run is _ORIG_SUBPROCESS_RUN:
                    res = run_cancellable_subprocess(
                        trna_args,
                        timeout=120.0,
                        cancel_event=cancel_event,
                        is_wsl=True,
                        wsl_distro=distro,
                        to_wsl_path_fn=WSLManager.to_wsl_path,
                    )
                else:
                    res = subprocess.run(
                        ["wsl", "-d", distro, "-u", "root", *trna_args],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="ignore",
                        timeout=120,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                if res.returncode == 0 and res.stdout:
                    return self._parse_trnascan_output(res.stdout, prefix=prefix)
                logger.debug("WSL tRNAscan-SE 执行未返回有效结果 (rc=%s, work_dir=%s)", res.returncode, work_dir)
            except TaskCancelledError:
                raise
            except Exception as exc:
                logger.debug("WSL tRNAscan-SE 执行异常 (work_dir=%s): %s", work_dir, exc)

        return []

    def _resolve_overlaps(self, candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """解决 ORF 重叠冲撞，保留最优集合"""
        if not candidates:
            return []

        # 按起始坐标升序排列
        sorted_cand = sorted(candidates, key=lambda x: (x["start"], -x["score"]))
        selected = []

        for cand in sorted_cand:
            is_valid = True
            for existing in selected:
                # 检查同 Contig 重叠
                if cand["contig"] != existing["contig"]:
                    continue
                
                # 计算区间重叠
                overlap_start = max(cand["start"], existing["start"])
                overlap_end = min(cand["end"], existing["end"])
                
                if overlap_start < overlap_end:
                    overlap_len = overlap_end - overlap_start
                    min_len = min(cand["length_bp"], existing["length_bp"])
                    
                    # 若重叠超过 60% 且当前得分较低，则剔除
                    if (overlap_len / min_len) > 0.6:
                        if cand["score"] <= existing["score"]:
                            is_valid = False
                            break

            if is_valid:
                selected.append(cand)

        # 按坐标最终排序
        return sorted(selected, key=lambda x: (x["contig"], x["start"]))

    def annotate_fasta(
        self,
        fasta_file_path: Path,
        output_dir: Path,
        on_progress: Optional[Callable[[int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[AnnotationSummary, List[FeatureItem], Dict[str, str]]:
        """
        执行完整注释并生成标准格式文件集
        """
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("内置注释引擎启动前任务已取消")

        output_dir.mkdir(parents=True, exist_ok=True)
        if on_progress:
            on_progress(10, "正在读取并解析输入 FASTA 序列...")

        with open(fasta_file_path, "r", encoding="utf-8", errors="ignore") as f:
            records = list(SeqIO.parse(f, "fasta"))
        if not records:
            raise ValueError("输入 FASTA 文件为空或格式不合法")

        total_length = sum(len(r.seq) for r in records)
        num_contigs = len(records)
        all_features: List[FeatureItem] = []

        if on_progress:
            on_progress(25, f"已载入 {num_contigs} 条 Contig (总长 {total_length} bp)，正在启动多核阅读框预测...")

        # 遍历每条 Contig 进行预测
        locus_idx = 1

        for _c_idx, record in enumerate(records):
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelledError("内置 ORF 预测已被用户取消")
            contig_id = record.id
            seq_str = str(record.seq)
            
            raw_orfs = self.find_orfs_in_sequence(contig_id, seq_str)
            
            # 构建 BioPython SeqRecord 用于 GenBank 导出
            gbk_rec = SeqRecord(
                Seq(seq_str),
                id=contig_id[:16],  # GBK LOCUS 长度限制兼容
                name=contig_id[:16],
                description=f"{contig_id} annotated by NCBI Blast Workbench",
                annotations={"molecule_type": "DNA", "data_file_division": "BCT"}
            )

            # 注入 source 特征
            source_feat = SeqFeature(
                FeatureLocation(ExactPosition(0), ExactPosition(len(seq_str))),
                type="source",
                qualifiers={"organism": "Unspecified Organism", "mol_type": "genomic DNA"}
            )
            gbk_rec.features.append(source_feat)

            for orf in raw_orfs:
                locus_tag = f"{self.prefix}_{locus_idx:05d}"
                prot_id = f"{self.prefix}_prot_{locus_idx:05d}"
                locus_idx += 1

                mw = self.calculate_molecular_weight(orf["translation"])
                
                # 纯阅读框预测默认统一标记为假定蛋白，以便后续同源引擎与结构引擎正常打捞补全
                prod_desc = "hypothetical protein"

                feat_item = FeatureItem(
                    id=locus_tag,
                    locus_tag=locus_tag,
                    contig_id=contig_id,
                    feature_type="CDS",
                    start=orf["start"],
                    end=orf["end"],
                    strand=orf["strand"],
                    length_bp=orf["length_bp"],
                    gene_name=None,
                    product=prod_desc,
                    protein_id=prot_id,
                    protein_length_aa=len(orf["translation"]),
                    molecular_weight_kda=mw,
                    translation=orf["translation"],
                    nucleotide_seq=orf["nucleotide_seq"],
                    source_engine="Builtin"
                )
                all_features.append(feat_item)

        return self.export_features_to_files(
            records=records,
            all_features=all_features,
            output_dir=output_dir,
            on_progress=on_progress
        )

    @staticmethod
    def _build_cds_seq_feature(feat: FeatureItem) -> SeqFeature:
        strand_val = 1 if feat.strand == "+" else -1
        cds_feat = SeqFeature(
            FeatureLocation(ExactPosition(feat.start - 1), ExactPosition(feat.end), strand=strand_val),
            type=feat.feature_type,
            qualifiers={
                "locus_tag": [feat.locus_tag],
                "protein_id": [feat.protein_id or f"{feat.locus_tag}_prot"],
                "product": [feat.product],
                "translation": [feat.translation] if feat.translation else [],
            },
        )
        optional_fields = (
            ("gene", feat.gene_name),
            ("category", feat.category),
            ("phrog", str(feat.phrog) if feat.phrog else None),
            ("function", str(feat.function) if feat.function else None),
            ("score", str(feat.score) if feat.score else None),
            ("inference", str(feat.inference) if feat.inference else None),
            ("transl_table", str(feat.transl_table) if feat.transl_table else None),
            ("EC_number", feat.ec_number),
            ("note", feat.notes),
        )
        for q_key, q_val in optional_fields:
            if q_val:
                cds_feat.qualifiers[q_key] = [q_val]

        if feat.extra_qualifiers:
            reserved = {"translation", "product", "locus_tag", "protein_id"}
            for eq_k, eq_v in feat.extra_qualifiers.items():
                if eq_k not in cds_feat.qualifiers and eq_k not in reserved:
                    cds_feat.qualifiers[eq_k] = (
                        [str(x) for x in eq_v] if isinstance(eq_v, list) else [str(eq_v)]
                    )
        return cds_feat

    def _build_gbk_records(
        self,
        records: List[SeqRecord],
        all_features: List[FeatureItem],
        first_contig_id: str,
    ) -> List[SeqRecord]:
        features_by_contig: Dict[str, List[FeatureItem]] = {
            (r.id if r.id else f"Contig_{idx}"): [] for idx, r in enumerate(records)
        }
        for feat in all_features:
            c_id = feat.contig_id if feat.contig_id else first_contig_id
            features_by_contig.setdefault(c_id, []).append(feat)

        gbk_records: List[SeqRecord] = []
        for record in records:
            contig_id = record.id or "Contig"
            seq_str = str(record.seq) if record.seq is not None else ""
            rec_id = contig_id[:16] if contig_id else "Contig"

            gbk_rec = SeqRecord(
                Seq(seq_str),
                id=rec_id,
                name=rec_id,
                description=f"{contig_id} annotated by NCBI Blast Workbench",
                annotations={"molecule_type": "DNA", "data_file_division": "BCT"},
            )
            gbk_rec.features.append(
                SeqFeature(
                    FeatureLocation(ExactPosition(0), ExactPosition(len(seq_str))),
                    type="source",
                    qualifiers={"organism": "Unspecified Organism", "mol_type": "genomic DNA"},
                )
            )
            for feat in features_by_contig.get(contig_id, []):
                gbk_rec.features.append(self._build_cds_seq_feature(feat))
            gbk_records.append(gbk_rec)
        return gbk_records

    @staticmethod
    def _write_gff3_file(
        gff_file: Path,
        all_features: List[FeatureItem],
        first_contig_id: str,
    ) -> None:
        with open(gff_file, "w", encoding="utf-8") as f:
            f.write("##gff-version 3\n")
            for feat in all_features:
                c_name = feat.contig_id or first_contig_id
                src = feat.source_engine or "Workbench"
                attrs = [
                    f"ID={feat.id}",
                    f"locus_tag={feat.locus_tag}",
                    f"product={feat.product}",
                ]
                for attr_k, attr_v in (
                    ("gene", feat.gene_name),
                    ("EC_number", feat.ec_number),
                    ("category", feat.category),
                    ("phrog", feat.phrog),
                    ("function", feat.function),
                    ("note", feat.notes),
                ):
                    if attr_v:
                        attrs.append(f"{attr_k}={attr_v}")
                attr_str = ";".join(attrs)
                f.write(
                    f"{c_name}\t{src}\t{feat.feature_type}\t{feat.start}\t{feat.end}\t.\t{feat.strand}\t0\t{attr_str}\n"
                )

    @staticmethod
    def _write_fasta_and_tsv_files(
        records: List[SeqRecord],
        all_features: List[FeatureItem],
        faa_file: Path,
        ffn_file: Path,
        tsv_file: Path,
        first_contig_id: str,
    ) -> None:
        with open(faa_file, "w", encoding="utf-8") as f:
            for feat in all_features:
                if feat.translation:
                    f.write(
                        f">{feat.locus_tag} {feat.product} "
                        f"[len={feat.protein_length_aa}aa, MW={feat.molecular_weight_kda}kDa, "
                        f"engine={feat.source_engine or 'Auto'}]\n{feat.translation}\n"
                    )

        record_seq_map = {r.id: str(r.seq) for r in records if r.seq is not None}
        default_seq = str(records[0].seq) if (records and records[0].seq is not None) else ""
        with open(ffn_file, "w", encoding="utf-8") as f:
            for feat in all_features:
                nuc_seq = feat.nucleotide_seq
                if not nuc_seq:
                    parent_seq = record_seq_map.get(feat.contig_id or "", default_seq)
                    if parent_seq and feat.start > 0 and feat.end <= len(parent_seq) and feat.start <= feat.end:
                        extracted = parent_seq[feat.start - 1 : feat.end]
                        nuc_seq = str(Seq(extracted).reverse_complement()) if feat.strand == "-" else extracted
                        feat.nucleotide_seq = nuc_seq
                if nuc_seq:
                    f.write(
                        f">{feat.locus_tag} {feat.product} "
                        f"[location={feat.start}..{feat.end}({feat.strand})]\n{nuc_seq}\n"
                    )

        with open(tsv_file, "w", encoding="utf-8") as f:
            f.write(
                "Locus_Tag\tContig\tType\tStart\tEnd\tStrand\tLength_bp\tLength_aa\tMW_kDa\tGene\tProduct\tCategory\tEngine\tEC_Number\tEvidence\n"
            )
            for feat in all_features:
                c_name = feat.contig_id or first_contig_id
                f.write(
                    f"{feat.locus_tag}\t{c_name}\t{feat.feature_type}\t{feat.start}\t{feat.end}\t{feat.strand}\t"
                    f"{feat.length_bp}\t{feat.protein_length_aa or 0}\t{feat.molecular_weight_kda or 0.0}\t"
                    f"{feat.gene_name or ''}\t{feat.product}\t{feat.category or ''}\t"
                    f"{feat.source_engine or ''}\t{feat.ec_number or ''}\t{feat.notes or ''}\n"
                )

    def _build_export_summary(
        self,
        records: List[SeqRecord],
        all_features: List[FeatureItem],
        total_length: int,
        num_contigs: int,
    ) -> AnnotationSummary:
        full_all_seq = "".join(str(r.seq) for r in records if r.seq is not None)
        gc_val = self.calculate_gc(full_all_seq)
        cds_cnt = sum(1 for f in all_features if f.feature_type == "CDS")
        total_coding_bp = sum(f.length_bp for f in all_features if f.feature_type == "CDS")
        density = round((total_coding_bp / max(1, total_length)) * 100.0, 2) if total_length > 0 else 0.0
        avg_len = round(total_coding_bp / max(1, cds_cnt), 1) if cds_cnt > 0 else 0.0
        return AnnotationSummary(
            total_length=total_length,
            num_contigs=num_contigs,
            gc_content=gc_val,
            cds_count=cds_cnt,
            trna_count=sum(1 for f in all_features if f.feature_type == "tRNA"),
            rrna_count=sum(1 for f in all_features if f.feature_type == "rRNA"),
            tmrna_count=sum(1 for f in all_features if f.feature_type == "tmRNA"),
            crispr_count=sum(1 for f in all_features if f.feature_type == "CRISPR"),
            other_count=len(all_features) - cds_cnt,
            total_features=len(all_features),
            rbp_count=sum(1 for f in all_features if getattr(f, "is_rbp", False)),
            coding_density_pct=density,
            avg_gene_length=avg_len,
        )

    def export_features_to_files(
        self,
        records: List[SeqRecord],
        all_features: List[FeatureItem],
        output_dir: Path,
        on_progress: Optional[Callable[[int, str], None]] = None
    ) -> Tuple[AnnotationSummary, List[FeatureItem], Dict[str, str]]:
        """
        根据当前最新的 features 列表导出所有标准生物学格式产物
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        if on_progress:
            on_progress(90, "正在导出并刷新标准 GenBank / GFF3 / TSV 产物...")

        total_length = sum(len(r.seq) for r in records if r.seq is not None)
        num_contigs = len(records)
        first_contig_id = records[0].id if (records and records[0].id) else "Contig"
        gbk_records = self._build_gbk_records(records, all_features, first_contig_id)

        gbk_file = output_dir / f"{self.prefix}.gbk"
        gff_file = output_dir / f"{self.prefix}.gff"
        faa_file = output_dir / f"{self.prefix}.faa"
        ffn_file = output_dir / f"{self.prefix}.ffn"
        tsv_file = output_dir / f"{self.prefix}.tsv"
        summary_file = output_dir / "summary.json"

        with open(gbk_file, "w", encoding="utf-8") as f:
            SeqIO.write(gbk_records, f, "genbank")

        self._write_gff3_file(gff_file, all_features, first_contig_id)
        self._write_fasta_and_tsv_files(records, all_features, faa_file, ffn_file, tsv_file, first_contig_id)

        summary = self._build_export_summary(records, all_features, total_length, num_contigs)
        with open(summary_file, "w", encoding="utf-8") as f:
            f.write(summary.model_dump_json())

        output_files = {
            "gbk": str(gbk_file.resolve()),
            "gff": str(gff_file.resolve()),
            "faa": str(faa_file.resolve()),
            "ffn": str(ffn_file.resolve()),
            "tsv": str(tsv_file.resolve()),
            "summary": str(summary_file.resolve()),
        }
        return summary, all_features, output_files
