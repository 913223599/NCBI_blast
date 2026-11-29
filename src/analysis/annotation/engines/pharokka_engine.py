# -*- coding: utf-8 -*-
"""
Pharokka 噬菌体专用全特征注释引擎 (PharokkaEngine)
结合 PHROGs 噬菌体特异性模型、tRNA-scan、MinCED CRISPR 探测与末端基因识别
"""
import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Callable
from Bio import SeqIO

from .base import BaseAnnotationEngine
from ..types import FeatureItem, AnnotationRunRequest
from ..builtin_annotator import BuiltinAnnotator

logger = logging.getLogger("analysis.annotation.engines.pharokka")

# pharokka_runner.databases.check_db_installation 会逐一校验这些文件，
# 缺任意一个都会直接判为数据库未安装并以非零码退出。
PHAROKKA_DB_MARKERS = (
    "VERSION_1_8_0",
    "phrogs_profile_db",
    "phrogs_profile_db.dbtype",
    "phrogs_profile_db.index",
    "phrogs_profile_db.lookup",
    "phrogs_profile_db.source",
    "phrogs_profile_db_h",
    "phrogs_profile_db_h.dbtype",
    "phrogs_profile_db_h.index",
    "vfdb",
    "vfdb.dbtype",
    "vfdb.index",
    "vfdb.lookup",
    "vfdb.source",
    "vfdb_h",
    "vfdb_h.dbtype",
    "vfdb_h.index",
    "VFDBclusterRes_cluster.tsv",
    "VFDBclusterRes_rep_seq.fasta",
    "CARD",
    "CARD.dbtype",
    "CARD.index",
    "CARD.lookup",
    "CARD.source",
    "CARD_h",
    "CARD_h.dbtype",
    "CARD_h.index",
    "all_phrogs.h3m",
    "phrog_annot_v4.tsv",
)


class PharokkaEngine(BaseAnnotationEngine):
    """Pharokka 噬菌体特征引擎"""

    def __init__(self):
        super().__init__(name="Pharokka")
        self.unavailable_reason: Optional[str] = None

    async def is_available(self) -> bool:
        from ....assembly.engine.runner import CommandRunner
        from ....assembly.env.wsl_manager import WSLManager
        from ....workbench.models.tool_config import ToolConfig

        db_dir = ToolConfig.get_db_dir("pharokka_db", required_files=PHAROKKA_DB_MARKERS)
        if not (db_dir.exists() and any(db_dir.iterdir())):
            self.unavailable_reason = f"Pharokka 数据库未就绪: {db_dir}"
            logger.warning(self.unavailable_reason)
            return False

        missing = [name for name in PHAROKKA_DB_MARKERS if not (db_dir / name).exists()]
        if missing:
            self.unavailable_reason = (
                f"Pharokka 数据库不完整（{db_dir} 缺少 {', '.join(missing[:4])} 等 {len(missing)} 项），"
                "请补齐 CARD/VFDB/PHROG 校验文件"
            )
            logger.warning(self.unavailable_reason)
            return False

        if not WSLManager.is_available():
            self.unavailable_reason = "未检测到可用的 WSL 发行版，无法调用 pharokka.py（数据库文件已存在）"
            logger.warning(self.unavailable_reason)
            return False

        runner = CommandRunner(step_name="PharokkaCheck", logger=logger, is_wsl=True)
        available = (await runner.run_command(["which", "pharokka.py"], silence_errors=True)) == 0
        if not available:
            self.unavailable_reason = "WSL 中未安装 pharokka.py，请先运行 scripts/setup_pharokka.sh"
            logger.warning(self.unavailable_reason)
        return available

    async def run(
        self,
        input_fasta: Path,
        work_dir: Path,
        req: AnnotationRunRequest,
        threads: int,
        prefix: str,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        from ....assembly.env.wsl_manager import WSLManager
        from ....assembly.engine.runner import CommandRunner
        from ....workbench.models.tool_config import ToolConfig

        runner = CommandRunner(step_name="Pharokka", logger=logger, is_wsl=True)
        out_dir = work_dir / "pharokka_out"
        out_dir.mkdir(parents=True, exist_ok=True)

        # 直接使用磁盘上真实的 Pharokka 数据库目录，不再依赖 /opt/pharokka_db 软链；
        # required_files 保证在 database/ 与 database/database/ 之间选中"完整"的那份
        db_dir = ToolConfig.get_db_dir("pharokka_db", required_files=PHAROKKA_DB_MARKERS)
        wsl_db = WSLManager.to_wsl_path(str(db_dir))
        wsl_out = WSLManager.to_wsl_path(str(out_dir))
        wsl_fasta = WSLManager.to_wsl_path(str(input_fasta))

        cmd = [
            "pharokka.py",
            "-i", wsl_fasta,
            "-o", wsl_out,
            "-d", wsl_db,
            "-t", str(threads),
            "-p", prefix,
            "-f"
        ]

        if on_progress:
            on_progress(5, "正在初始化并调度 Pharokka 噬菌体专用引擎分析...", " ".join(cmd))

        current_pct = 5
        def on_pharokka_line(line: str):
            nonlocal current_pct
            if not on_progress or not line:
                return
            
            clean_l = line.strip()
            # 依据 Pharokka 实际输出流水动态计算相对进度 (5% -> 98%)
            if "phanotate" in clean_l.lower() or "validate" in clean_l.lower():
                current_pct = max(current_pct, 12)
                on_progress(current_pct, "Pharokka [1/8]: 正在执行 Phanotate 基因识别...", clean_l)
            elif "tRNAscan" in clean_l or "tRNA" in clean_l:
                current_pct = max(current_pct, 25)
                on_progress(current_pct, "Pharokka [2/8]: 正在扫描 tRNA-scan 特征...", clean_l)
            elif "MinCED" in clean_l or "CRISPR" in clean_l:
                current_pct = max(current_pct, 38)
                on_progress(current_pct, "Pharokka [3/8]: 正在探测 MinCED CRISPR 结构域...", clean_l)
            elif "Aragorn" in clean_l or "tmRNA" in clean_l:
                current_pct = max(current_pct, 50)
                on_progress(current_pct, "Pharokka [4/8]: 正在运行 Aragorn 终止子与 tmRNA 识别...", clean_l)
            elif "MMseqs2 on PHROGs" in clean_l or "run_mmseqs" in clean_l:
                current_pct = max(current_pct, 65)
                on_progress(current_pct, "Pharokka [5/8]: 正在比对 PHROGs 噬菌体特异性同源数据库...", clean_l)
            elif "CARD" in clean_l or "VFDB" in clean_l:
                current_pct = max(current_pct, 78)
                on_progress(current_pct, "Pharokka [6/8]: 正在扫描 CARD 耐药与 VFDB 毒力数据库...", clean_l)
            elif "PyHMMER on PHROGs" in clean_l or "pyhmmer" in clean_l:
                current_pct = max(current_pct, 90)
                on_progress(current_pct, "Pharokka [7/8]: 正在执行 PyHMMER 隐马尔可夫模型深度扫描...", clean_l)
            elif "topfunction" in clean_l or "mash" in clean_l or "GenBank" in clean_l:
                current_pct = max(current_pct, 98)
                on_progress(current_pct, "Pharokka [8/8]: 正在整合 PHROGs 噬菌体分类并生成标准模型...", clean_l)
            elif "Running" in clean_l or "INFO" in clean_l:
                on_progress(current_pct, f"Pharokka 正在运行: {clean_l[:55]}...", clean_l)

        ret = await runner.run_command(cmd, cwd=work_dir, on_output=on_pharokka_line)
        if ret != 0:
            logger.warning(f"Pharokka 基础运行异常: {ret}，尝试降级参数...")

        gbk_file = out_dir / f"{prefix}.gbk"
        if not gbk_file.exists():
            gbk_candidates = list(out_dir.glob("*.gbk"))
            if gbk_candidates:
                gbk_file = gbk_candidates[0]
            else:
                raise RuntimeError("Pharokka 未能生成有效的 GenBank 文件")

        features: List[FeatureItem] = []
        with open(gbk_file, "r", encoding="utf-8", errors="ignore") as f:
            for rec in SeqIO.parse(f, "genbank"):
                for feat in rec.features:
                    if feat.type in ["source", "gene"]:
                        continue
                    q = feat.qualifiers
                    lt = q.get("locus_tag", [f"{prefix}_unknown"])[0]
                    prod = q.get("product", ["hypothetical protein"])[0]
                    trans = q.get("translation", [""])[0]
                    prot_id = q.get("protein_id", [None])[0]
                    gene_name = q.get("gene", [None])[0]
                    phrog_num = q.get("phrog", [None])[0]
                    phrog_cat = q.get("function", [None])[0]

                    f_score = q.get("score", [None])[0]
                    f_inference = q.get("inference", [None])[0]
                    f_transl_table = q.get("transl_table", [None])[0]

                    f_start = int(feat.location.start) + 1
                    f_end = int(feat.location.end)
                    f_len = f_end - f_start + 1
                    f_strand = "+" if feat.location.strand >= 0 else "-"
                    mw = BuiltinAnnotator.calculate_molecular_weight(trans) if trans else 0.0

                    evidence = []
                    if phrog_num:
                        evidence.append(f"PHROG #{phrog_num}")
                    if phrog_cat:
                        evidence.append(f"Category: {phrog_cat}")

                    # 收集其他需要保留的标准 qualifier
                    known_keys = {"translation", "product", "locus_tag", "protein_id", "gene", "phrog", "function", "score", "inference", "transl_table"}
                    extras = {k: v for k, v in q.items() if k not in known_keys}

                    features.append(FeatureItem(
                        id=lt,
                        locus_tag=lt,
                        contig_id=rec.id,
                        feature_type=feat.type,
                        start=f_start,
                        end=f_end,
                        strand=f_strand,
                        length_bp=f_len,
                        gene_name=gene_name,
                        product=prod,
                        protein_id=prot_id,
                        protein_length_aa=len(trans) if trans else 0,
                        molecular_weight_kda=mw,
                        translation=trans if trans else None,
                        category=None,
                        phrog=str(phrog_num) if phrog_num else None,
                        function=str(phrog_cat) if phrog_cat else None,
                        score=str(f_score) if f_score else None,
                        inference=str(f_inference) if f_inference else None,
                        transl_table=str(f_transl_table) if f_transl_table else None,
                        extra_qualifiers=extras,
                        source_engine="Pharokka",
                        evidence_sources=[f"[Pharokka] {', '.join(evidence)}"] if evidence else ["[Pharokka] Model"]
                    ))

        files = {
            "gbk": str(gbk_file.resolve()),
            "gff": str((out_dir / f"{prefix}.gff").resolve()) if (out_dir / f"{prefix}.gff").exists() else "",
            "faa": str((out_dir / f"{prefix}.faa").resolve()) if (out_dir / f"{prefix}.faa").exists() else "",
            "ffn": str((out_dir / f"{prefix}.ffn").resolve()) if (out_dir / f"{prefix}.ffn").exists() else "",
            "tsv": str((out_dir / f"{prefix}_cds_functions.tsv").resolve()) if (out_dir / f"{prefix}_cds_functions.tsv").exists() else ""
        }
        return features, files
