# -*- coding: utf-8 -*-
"""
Prodigal 极速 CDS 预测引擎 (ProdigalEngine)
利用非监督机器学习与核糖体结合位点识别算法进行高精度原核/病毒 CDS 定位
"""
import asyncio
import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Callable
from Bio import SeqIO

from .base import BaseAnnotationEngine
from ..types import FeatureItem, AnnotationRunRequest
from ..builtin_annotator import BuiltinAnnotator

logger = logging.getLogger("analysis.annotation.engines.prodigal")


def _build_prodigal_cmd(
    wsl_fasta: str,
    wsl_gff: str,
    wsl_faa: str,
    wsl_ffn: str,
    req: AnnotationRunRequest,
) -> List[str]:
    """构建 Prodigal 命令行参数列表（显式传入遗传密码表 -g 与运行模式）。"""
    mode = "meta" if req.sample_type.upper() in ["VIRUS", "PHAGE"] else "single"
    return [
        "prodigal",
        "-i", wsl_fasta,
        "-o", wsl_gff,
        "-f", "gff",
        "-a", wsl_faa,
        "-d", wsl_ffn,
        "-g", str(int(req.genetic_code)),
        "-p", mode,
    ]


class ProdigalEngine(BaseAnnotationEngine):
    """Prodigal CDS 预测引擎"""

    def __init__(self):
        super().__init__(name="Prodigal")
        self.unavailable_reason: Optional[str] = None

    async def is_available(self) -> bool:
        from ....assembly.engine.runner import CommandRunner
        from ....assembly.env.wsl_manager import WSLManager

        ready, wsl_reason = await WSLManager.ensure_ready(retries=2, timeout=8.0)
        if not ready:
            self.unavailable_reason = f"{wsl_reason}，无法调用 prodigal"
            logger.warning(self.unavailable_reason)
            return False

        runner = CommandRunner(step_name="ProdigalCheck", logger=logger, is_wsl=True)
        available = (await runner.run_command(["which", "prodigal"], silence_errors=True, timeout=15.0)) == 0
        if not available:
            self.unavailable_reason = "WSL 中未安装 prodigal，请先运行 scripts/setup_assembly_env.sh"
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

        self._raise_if_cancelled("Prodigal 启动前任务已取消")
        runner = CommandRunner(step_name="Prodigal", logger=logger, is_wsl=True, cancel_event=self.cancel_event)
        out_gff = work_dir / f"{prefix}_prodigal.gff"
        out_faa = work_dir / f"{prefix}.faa"
        out_ffn = work_dir / f"{prefix}.ffn"

        wsl_fasta = WSLManager.to_wsl_path(str(input_fasta))
        wsl_gff = WSLManager.to_wsl_path(str(out_gff))
        wsl_faa = WSLManager.to_wsl_path(str(out_faa))
        wsl_ffn = WSLManager.to_wsl_path(str(out_ffn))

        mode = "meta" if req.sample_type.upper() in ["VIRUS", "PHAGE"] else "single"
        cmd = _build_prodigal_cmd(wsl_fasta, wsl_gff, wsl_faa, wsl_ffn, req)

        if on_progress:
            on_progress(20, f"Prodigal 正在运行基因位点预测 (模式: {mode})...", " ".join(cmd))

        unregister_runner = self._register_runner(runner)
        try:
            self._raise_if_cancelled("Prodigal 执行前任务已取消")
            ret = await runner.run_command(cmd, cwd=work_dir, raise_on_cancel=True)
            self._raise_if_cancelled("Prodigal 执行期间任务已取消")
        finally:
            unregister_runner()
        if ret != 0 or not out_gff.exists():
            raise RuntimeError(f"Prodigal 执行返回异常退出码: {ret}")

        # 解析 Prodigal FAA 与 GFF
        faa_map: Dict[str, str] = {}
        if out_faa.exists():
            with open(out_faa, "r", encoding="utf-8", errors="ignore") as f:
                for rec in SeqIO.parse(f, "fasta"):
                    faa_map[rec.id] = str(rec.seq)

        features: List[FeatureItem] = []
        idx = 1
        with open(out_gff, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.strip().split("\t")
                if len(parts) < 9:
                    continue
                seq_id, source, ftype, start_s, end_s, score_s, strand, phase, attr_str = parts[:9]
                if ftype != "CDS":
                    continue

                start = int(start_s)
                end = int(end_s)
                length_bp = end - start + 1
                locus_tag = f"{prefix}_{idx:05d}"
                idx += 1

                # 精确匹配蛋白序列：优先通过 GFF ID= 与 seq_id 精确键查 faa_map，禁止子串模糊匹配
                gff_id = ""
                for attr_part in attr_str.split(";"):
                    if attr_part.startswith("ID="):
                        gff_id = attr_part[3:].strip()
                        break

                orf_local_num = gff_id.rsplit("_", 1)[-1] if "_" in gff_id else ""
                global_num = str(idx - 1)
                candidate_keys: List[str] = []
                if gff_id:
                    candidate_keys.append(gff_id)
                if orf_local_num:
                    candidate_keys.append(f"{seq_id}_{orf_local_num}")
                candidate_keys.append(f"{seq_id}_{global_num}")

                trans = ""
                for cand_key in candidate_keys:
                    if cand_key in faa_map:
                        trans = faa_map[cand_key]
                        break

                if not trans:
                    suffix = f"_{orf_local_num or global_num}"
                    for k, v in faa_map.items():
                        if k.endswith(suffix):
                            trans = v
                            break

                mw = BuiltinAnnotator.calculate_molecular_weight(trans) if trans else 0.0

                features.append(FeatureItem(
                    id=locus_tag,
                    locus_tag=locus_tag,
                    contig_id=seq_id,
                    feature_type="CDS",
                    start=start,
                    end=end,
                    strand=strand,
                    length_bp=length_bp,
                    product="hypothetical protein",
                    protein_id=locus_tag,
                    protein_length_aa=len(trans) if trans else 0,
                    molecular_weight_kda=mw,
                    translation=trans if trans else None,
                    source_engine="Prodigal",
                    evidence_sources=["[Prodigal] Machine Learning CDS Model"]
                ))

        if req.sample_type.upper() in ("PHAGE", "BACTERIA"):
            self._raise_if_cancelled("非编码 RNA 扫描前任务已取消")
            annotator_helper = BuiltinAnnotator(
                genetic_code=int(req.genetic_code),
                min_orf_len_bp=req.min_contig_len,
                prefix=prefix,
            )
            if self.cancel_event is not None:
                rna_features = await asyncio.to_thread(
                    annotator_helper.scan_noncoding_rna_wsl,
                    input_fasta,
                    work_dir,
                    prefix,
                    self.cancel_event,
                )
            else:
                rna_features = await asyncio.to_thread(
                    annotator_helper.scan_noncoding_rna_wsl, input_fasta, work_dir, prefix
                )
            if rna_features:
                features.extend(rna_features)

        files = {
            "gff": str(out_gff.resolve()),
            "faa": str(out_faa.resolve()) if out_faa.exists() else "",
            "ffn": str(out_ffn.resolve()) if out_ffn.exists() else ""
        }
        return features, files
