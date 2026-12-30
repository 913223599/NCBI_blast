# -*- coding: utf-8 -*-
"""
Pharokka 噬菌体专用全特征注释引擎 (PharokkaEngine)
结合 PHROGs 噬菌体特异性模型、tRNA-scan、MinCED CRISPR 探测与末端基因识别
"""
import asyncio
import logging
import shlex
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from Bio import SeqIO

from .base import BaseAnnotationEngine
from ..types import FeatureItem, AnnotationRunRequest
from ..builtin_annotator import BuiltinAnnotator
from ....core.bio_db_markers import PHAROKKA_DB_MARKERS, find_missing_markers

logger = logging.getLogger("analysis.annotation.engines.pharokka")

_PHAROKKA_AVAIL_TTL_SEC = 300.0
_pharokka_avail_cache: Dict[str, Any] = {"ts": 0.0, "ok": False, "db_key": ""}


def _build_pharokka_cmd(
    scratch_in: str,
    scratch_out: str,
    wsl_db: str,
    wsl_threads: int,
    prefix: str,
    req: AnnotationRunRequest,
) -> List[str]:
    """构建 Pharokka WSL 命令行参数列表（支持遗传密码表与 dnaapler 重排）。"""
    cmd = [
        "pharokka.py",
        "-i", scratch_in,
        "-o", scratch_out,
        "-d", wsl_db,
        "-t", str(wsl_threads),
        "-p", prefix,
        "-f",
    ]
    genetic_code = int(getattr(req, "genetic_code", 11) or 11)
    if genetic_code != 11:
        cmd.extend(["-c", str(genetic_code)])
    if getattr(req, "enable_dnaapler", False):
        cmd.append("--dnaapler")
    return cmd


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
        now = time.monotonic()
        db_key = str(db_dir)
        if (
            _pharokka_avail_cache.get("ok")
            and _pharokka_avail_cache.get("db_key") == db_key
            and (now - float(_pharokka_avail_cache.get("ts") or 0.0)) < _PHAROKKA_AVAIL_TTL_SEC
            and db_dir.exists()
        ):
            self.unavailable_reason = None
            return True

        if not (db_dir.exists() and any(db_dir.iterdir())):
            self.unavailable_reason = f"Pharokka 数据库未就绪: {db_dir}"
            logger.warning(self.unavailable_reason)
            return False

        missing = find_missing_markers(db_dir, PHAROKKA_DB_MARKERS)
        if missing:
            self.unavailable_reason = (
                f"Pharokka 数据库不完整（{db_dir} 缺少 {', '.join(missing[:4])} 等 {len(missing)} 项），"
                "请补齐 CARD/VFDB/PHROG 校验文件"
            )
            logger.warning(self.unavailable_reason)
            return False

        ready, wsl_reason = await WSLManager.ensure_ready(retries=2, timeout=8.0)
        if not ready:
            self.unavailable_reason = f"{wsl_reason}，无法调用 pharokka.py（数据库文件已存在）"
            logger.warning(self.unavailable_reason)
            return False

        runner = CommandRunner(step_name="PharokkaCheck", logger=logger, is_wsl=True)
        available = (await runner.run_command(["which", "pharokka.py"], silence_errors=True, timeout=15.0)) == 0
        if not available:
            self.unavailable_reason = "WSL 中未安装 pharokka.py，请先运行 scripts/setup_pharokka.sh"
            logger.warning(self.unavailable_reason)
        else:
            _pharokka_avail_cache.update({"ts": time.monotonic(), "ok": True, "db_key": db_key})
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

        self._raise_if_cancelled("Pharokka 启动前任务已取消")
        runner = CommandRunner(step_name="Pharokka", logger=logger, is_wsl=True, cancel_event=self.cancel_event)
        out_dir = work_dir / "pharokka_out"
        out_dir.mkdir(parents=True, exist_ok=True)

        await asyncio.to_thread(WSLManager.ensure_project_link)
        wsl_threads = await WSLManager.compute_wsl_thread_budget(threads, reserve_vcpus=1)

        # 优先使用已校验指纹的 WSL ext4 数据库缓存，未配置或不一致时自动回退 drvfs
        db_dir = ToolConfig.get_db_dir("pharokka_db", required_files=PHAROKKA_DB_MARKERS)
        wsl_db, db_mode = await WSLManager.resolve_wsl_db_dir(
            "pharokka_db", db_dir, required_files=PHAROKKA_DB_MARKERS
        )
        wsl_fasta = WSLManager.to_wsl_path(str(input_fasta))

        # 使用 WSL /tmp 沙盒作为 Pharokka -o 运行目录，消除 MMseqs2/PyHMMER 对 9p/drvfs 的高频随机写压力
        scratch_root = WSLManager.build_wsl_scratch_dir("pharokka", prefix)
        scratch_in = f"{scratch_root}/input.fasta"
        scratch_out = f"{scratch_root}/out"

        prep_res = await WSLManager.run_wsl_bash_b64(
            f"set -e\nmkdir -p {shlex.quote(scratch_root)}\ncp -f {shlex.quote(wsl_fasta)} {shlex.quote(scratch_in)}\n",
            timeout=60.0,
        )
        if prep_res.returncode != 0:
            await WSLManager.cleanup_wsl_scratch_dir(scratch_root)
            err = (prep_res.stderr or prep_res.stdout or "").strip()
            raise RuntimeError(f"初始化 Pharokka WSL 沙盒工作区失败: {err}")

        logger.info(
            "Pharokka 调度参数: db=%s (mode=%s), threads=%d (requested=%d), scratch=%s",
            wsl_db,
            db_mode,
            wsl_threads,
            threads,
            scratch_out,
        )

        cmd = _build_pharokka_cmd(
            scratch_in=scratch_in,
            scratch_out=scratch_out,
            wsl_db=wsl_db,
            wsl_threads=wsl_threads,
            prefix=prefix,
            req=req,
        )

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

        unregister_runner = self._register_runner(runner)
        try:
            self._raise_if_cancelled("Pharokka 执行前任务已取消")
            ret = await runner.run_command(
                cmd,
                cwd=work_dir,
                on_output=on_pharokka_line,
                raise_on_cancel=True,
            )
            self._raise_if_cancelled("Pharokka 执行期间任务已取消")
            if ret != 0:
                logger.warning(f"Pharokka 基础运行异常: {ret}，尝试检索已生成产物...")
            await WSLManager.sync_scratch_outputs_to_windows(
                scratch_out,
                out_dir,
                (
                    "*.gbk",
                    "*.gff",
                    "*.faa",
                    "*.ffn",
                    "*_cds_functions.tsv",
                    "*_top_hits_mmseqs2.tsv",
                    "*_length_gc_cds_density.tsv",
                    "pharokka.log",
                ),
            )
        finally:
            unregister_runner()
            await WSLManager.cleanup_wsl_scratch_dir(scratch_root)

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
