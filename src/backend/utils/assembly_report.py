"""
assembly_report.py - 基因组拼接报告数据解析器
负责从各步骤的产物文件中提取关键指标, 生成结构化报告
同步兼容前端 AssemblyReportDialog.vue 所需的所有字段
"""

import csv
import json
import logging
import re
from pathlib import Path
from typing import Optional, Dict, Any

from src.core.bio_services.checkv_service import (
    CheckVContigQuality,
    parse_checkv_quality_summary,
)

logger = logging.getLogger("api_server")


class AssemblyReportParser:
    """
    从流水线各步骤产物中聚合生信指标的解析器。
    数据源优先级: 物理文件 > 数据库 JSON
    """

    def __init__(self, task_dir: Path):
        self.task_dir = task_dir

    # ═══════════════════════════════════════════════════
    # 顶层入口
    # ═══════════════════════════════════════════════════

    def generate_report(self) -> dict:
        """生成完整的结构化报告"""
        report = {
            "qc": self._parse_qc(),
            "host_cleaning": self._parse_host_removal(),
            "assembly": self._parse_assembly(),
            "checkv": self._parse_checkv(),
            "annotation": self._parse_annotation(),
        }

        # 从数据库恢复深度审计结果 (Lifestyle, Safety, PhageScope)
        self._enrich_from_db(report)
        return report

    # ═══════════════════════════════════════════════════
    # 质控解析 (Fastp)
    # ═══════════════════════════════════════════════════

    def _parse_qc(self) -> dict:
        """解析 fastp 产物, 提取完整 QC 指标"""
        result = {"status": "empty", "before": {}, "after": {}, "filtering": {}}
        qc_dir = self.task_dir / "qualitycontrolstep"
        if not qc_dir.exists():
            return result

        fastp_json = qc_dir / "fastp_report.json"
        if not fastp_json.exists():
            # 兜底: glob 搜索
            fastp_json = next(qc_dir.glob("fastp*.json"), None)
        if not fastp_json:
            return result

        try:
            with open(fastp_json, "r", encoding="utf-8") as f:
                data = json.load(f)

            summary = data.get("summary", {})

            # 为前端 Vue 组件注入短名别名
            # fastp 原始 key: passed_filter_reads → Vue 期望: passed
            raw_filter = data.get("filtering_result", {})
            filtering = {
                **raw_filter,
                "passed": raw_filter.get("passed_filter_reads", 0),
                "low_quality": raw_filter.get("low_quality_reads", 0),
                "too_many_N": raw_filter.get("too_many_N_reads", 0),
                "too_short": raw_filter.get("too_short_reads", 0),
                "too_long": raw_filter.get("too_long_reads", 0),
            }

            return {
                "status": "ok",
                "before": summary.get("before_filtering", {}),
                "after": summary.get("after_filtering", {}),
                "filtering": filtering,
                "duplication": data.get("duplication", {}),
                "insert_size": data.get("insert_size", {}),
                "adapter_cutting": data.get("adapter_cutting", {}),
                # 绘图数据 — 双端
                "read1_before": data.get("read1_before_filtering", {}),
                "read1_after": data.get("read1_after_filtering", {}),
                "read2_before": data.get("read2_before_filtering", {}),
                "read2_after": data.get("read2_after_filtering", {}),
                # 元数据
                "sequencing": summary.get("sequencing", ""),
                "fastp_version": summary.get("fastp_version", ""),
                "command": data.get("command", ""),
            }
        except Exception as e:
            logger.warning(f"[Report] QC parse failed: {e}")
            return result

    # ═══════════════════════════════════════════════════
    # 宿主剔除
    # ═══════════════════════════════════════════════════

    def _parse_host_removal(self) -> dict:
        host_dir = self.task_dir / "hostcleanerstep"
        if not host_dir.exists():
            return {"status": "empty"}

        result = {"status": "ok"}

        # 读取持久化的宿主污染统计
        stats_json = host_dir / "host_stats.json"
        if stats_json.exists():
            try:
                with open(stats_json, "r", encoding="utf-8") as f:
                    stats = json.load(f)
                result["host_contamination_percent"] = stats.get("host_contamination_percent", 0)
            except Exception as e:
                logger.warning(f"[Report] host_stats.json parse failed: {e}")

        bam = host_dir / "mapped_to_host.bam"
        result["bam_size_mb"] = str(round(bam.stat().st_size / 1048576, 1)) if bam.exists() else "0"
        return result

    # ═══════════════════════════════════════════════════
    # 组装解析 — 使用精修后的 FASTA
    # ═══════════════════════════════════════════════════

    def _parse_assembly(self) -> dict:
        result = {
            "status": "empty", "contigs": [], "num_contigs": 0,
            "total_length": 0, "gc_content": 0.0,
        }

        #  提升解析优先级：重排产物 > 精修组装 > 支架构建 > 纯化噬菌体 > 原始组装
        # 优先解析最下游的 FASTA, 依次回退
        fasta_candidates = [
            self.task_dir / "phageannotationstep" / "champion_ordered.fasta",
            self.task_dir / "consensuscorrectionstep" / "polished_assembly.fasta",
            self.task_dir / "scaffoldingstep" / "scaffolds.clean.fasta",
            self.task_dir / "prophageseparatorstep" / "separated_phage.fasta",
            self.task_dir / "assemblerstep" / "assembly_run" / "assembly.fasta",
        ]
        
        fasta = None
        for cand in fasta_candidates:
            if cand.exists() and cand.stat().st_size > 0:
                fasta = cand
                break
        
        if not fasta:
            #  [自动愈合] 如果已知路径均未命中，进行深度搜索
            all_fastas = sorted(
                list(self.task_dir.glob("**/*.fasta")) + list(self.task_dir.glob("**/*.fna")),
                key=lambda x: x.stat().st_size, reverse=True
            )
            # 过滤掉中间文件 (如 .tmp, .temp)
            for f in all_fastas:
                if "tmp" not in f.name.lower() and "temp" not in f.name.lower() and f.stat().st_size > 1000:
                    fasta = f
                    break

        if not fasta:
            return result

        contigs = []
        gc_total, at_total = 0, 0

        try:
            with open(fasta, "r", encoding="utf-8") as f:
                cid, seq_parts = None, []
                header_meta = {}

                for line in f:
                    line = line.rstrip("\n\r")
                    if line.startswith(">"):
                        # 保存前一条 contig
                        if cid is not None:
                            seq = "".join(seq_parts)
                            clen = len(seq)
                            gc = seq.upper().count("G") + seq.upper().count("C")
                            at = seq.upper().count("A") + seq.upper().count("T")
                            gc_total += gc
                            at_total += at
                            contigs.append({
                                "id": cid, "length": clen,
                                "circular": header_meta.get("circular", False),
                                "depth": header_meta.get("depth", 0.0),
                            })

                        # 解析新 header
                        parts = line[1:].split()
                        cid = parts[0]
                        seq_parts = []
                        header_meta = {}
                        
                        # 解析 circular
                        if "circular=true" in line.lower() or "_circular" in line.lower():
                            header_meta["circular"] = True
                            
                        # 解析 depth (兼容 NGCS 与通用格式)
                        m_depth = re.search(r'(?:depth[=:]|cov[=_:]|cov=)([\d\.]+)', line, re.IGNORECASE)
                        if m_depth:
                            header_meta["depth"] = float(m_depth.group(1))
                        else:
                            m_cov = re.search(r'cov_([\d\.]+)', line, re.IGNORECASE)
                            if m_cov:
                                header_meta["depth"] = float(m_cov.group(1))

                    else:
                        seq_parts.append(line.strip())

                # 最后一条 contig
                if cid is not None:
                    seq = "".join(seq_parts)
                    clen = len(seq)
                    gc = seq.upper().count("G") + seq.upper().count("C")
                    at = seq.upper().count("A") + seq.upper().count("T")
                    gc_total += gc
                    at_total += at
                    contigs.append({
                        "id": cid, "length": clen,
                        "circular": header_meta.get("circular", False),
                        "depth": header_meta.get("depth", 0.0),
                    })

            if not contigs:
                return result

            lengths = sorted([c["length"] for c in contigs], reverse=True)
            total_len = sum(lengths)

            # N50 / L50
            n50, l50, running = 0, 0, 0
            for i, length in enumerate(lengths):
                running += length
                if running >= total_len / 2:
                    n50 = length
                    l50 = i + 1
                    break

            # 加权平均深度 (按 contig 长度加权)
            weighted_depth = sum(c["depth"] * c["length"] for c in contigs)
            avg_depth = round(weighted_depth / total_len, 2) if total_len > 0 else 0

            # GC 含量
            gc_at_sum = gc_total + at_total
            gc_pct = round(gc_total / gc_at_sum * 100, 2) if gc_at_sum > 0 else 0

            # 环形计数与兼容标记
            circular_count = sum(1 for c in contigs if c["circular"])
            is_circular = circular_count > 0

            return {
                "status": "ok",
                "num_contigs": len(contigs),
                "total_length": total_len,
                "n50": n50,
                "l50": l50,
                "longest": lengths[0],
                "shortest": lengths[-1],
                "gc_content": gc_pct,
                "is_circular": is_circular,
                "circular_count": circular_count,
                "avg_depth": avg_depth,
                "contigs": contigs[:200],
            }
        except Exception as e:
            logger.warning(f"[Report] Assembly parse failed: {e}")
            return result

    # ═══════════════════════════════════════════════════
    # CheckV 质量评估
    # ═══════════════════════════════════════════════════

    @staticmethod
    def _safe_int(val: Any, default: int = 0) -> int:
        txt = str(val if val is not None else "").strip()
        if not txt or txt.upper() == "NA":
            return default
        try:
            return int(float(txt))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_num(val: Any, default: Any = "N/A") -> Any:
        if val is None:
            return default
        txt = str(val).strip()
        if not txt or txt.upper() == "NA":
            return default
        try:
            return round(float(txt), 2)
        except (TypeError, ValueError):
            return txt

    @classmethod
    def _format_checkv_record(cls, rec: Any) -> Dict[str, Any]:
        if isinstance(rec, CheckVContigQuality):
            quality = rec.checkv_quality or "Unknown"
            return {
                "contig_id": rec.contig_id,
                "quality": quality,
                "checkv_quality": quality,
                "miuvig_quality": rec.miuvig_quality or "",
                "completeness": rec.completeness if rec.completeness is not None else "N/A",
                "completeness_method": rec.completeness_method or "",
                "contamination": rec.contamination,
                "gene_count": rec.gene_count,
                "viral_genes": rec.viral_genes,
                "host_genes": rec.host_genes,
                "provirus": rec.provirus or "No",
                "kmer_freq": rec.kmer_freq if rec.kmer_freq is not None else "",
                "contig_length": rec.contig_length,
                "warnings": rec.warnings or "",
            }
        if isinstance(rec, dict):
            quality = str(rec.get("checkv_quality") or rec.get("quality") or "Unknown").strip() or "Unknown"
            return {
                "contig_id": str(rec.get("contig_id") or ""),
                "quality": quality,
                "checkv_quality": quality,
                "miuvig_quality": str(rec.get("miuvig_quality") or ""),
                "completeness": cls._safe_num(rec.get("completeness"), "N/A"),
                "completeness_method": str(rec.get("completeness_method") or ""),
                "contamination": cls._safe_num(rec.get("contamination"), 0.0),
                "gene_count": cls._safe_int(rec.get("gene_count"), 0),
                "viral_genes": cls._safe_int(rec.get("viral_genes"), 0),
                "host_genes": cls._safe_int(rec.get("host_genes"), 0),
                "provirus": str(rec.get("provirus") or "No"),
                "kmer_freq": cls._safe_num(rec.get("kmer_freq"), ""),
                "contig_length": cls._safe_int(rec.get("contig_length"), 0),
                "warnings": str(rec.get("warnings") or ""),
            }
        return {}

    @staticmethod
    def _pick_primary_checkv_contig(contigs: Dict[str, CheckVContigQuality]) -> Optional[CheckVContigQuality]:
        if not contigs:
            return None
        return max(
            contigs.values(),
            key=lambda item: (
                item.completeness if item.completeness is not None else -1.0,
                item.viral_genes,
                item.contig_length,
            ),
        )

    def _parse_checkv(self) -> Optional[dict]:
        tsv_candidates = [
            self.task_dir / "checkv_res" / "quality_summary.tsv",
            self.task_dir / "phageannotationstep" / "checkv_res" / "quality_summary.tsv",
        ]
        for summary_tsv in tsv_candidates:
            if not summary_tsv.is_file():
                continue
            try:
                contigs = parse_checkv_quality_summary(summary_tsv)
                primary = self._pick_primary_checkv_contig(contigs)
                if primary is not None:
                    formatted = self._format_checkv_record(primary)
                    formatted["contigs"] = {cid: self._format_checkv_record(rec) for cid, rec in contigs.items()}
                    formatted["evaluated_count"] = len(contigs)
                    return formatted
            except Exception as e:
                logger.warning(f"[Report] CheckV TSV parse failed ({summary_tsv}): {e}")

        summary_json = self.task_dir / "checkv_summary.json"
        if summary_json.is_file():
            try:
                data = json.loads(summary_json.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if data.get("available") is False and not data.get("primary"):
                        return None
                    raw_contigs = data.get("contigs")
                    formatted_contigs: Dict[str, Dict[str, Any]] = (
                        {
                            str(cid): self._format_checkv_record(val)
                            for cid, val in raw_contigs.items()
                            if isinstance(val, dict)
                        }
                        if isinstance(raw_contigs, dict)
                        else {}
                    )
                    primary_obj = data.get("primary")
                    formatted_primary: Optional[Dict[str, Any]] = None
                    if isinstance(primary_obj, dict) and primary_obj:
                        formatted_primary = self._format_checkv_record(primary_obj)
                    elif isinstance(raw_contigs, dict) and raw_contigs:
                        best = max(
                            (v for v in raw_contigs.values() if isinstance(v, dict)),
                            key=lambda v: (
                                float(v["completeness"]) if isinstance(v.get("completeness"), (int, float)) else -1.0,
                                self._safe_int(v.get("viral_genes"), 0),
                                self._safe_int(v.get("contig_length"), 0),
                            ),
                            default=None,
                        )
                        if best is not None:
                            formatted_primary = self._format_checkv_record(best)
                    elif any(k in data for k in ("checkv_quality", "quality", "completeness")):
                        formatted_primary = self._format_checkv_record(data)
                    if formatted_primary is not None:
                        if formatted_contigs:
                            formatted_primary["contigs"] = formatted_contigs
                            formatted_primary["evaluated_count"] = len(formatted_contigs)
                        elif formatted_primary.get("contig_id"):
                            formatted_primary["evaluated_count"] = 1
                        return formatted_primary
            except Exception as e:
                logger.warning(f"[Report] CheckV JSON parse failed ({summary_json}): {e}")

        return None

    # ═══════════════════════════════════════════════════
    # 注释解析 — 整合 TSV
    # ═══════════════════════════════════════════════════

    def _parse_annotation(self) -> dict:
        anno_dir = self.task_dir / "phageannotationstep"
        result: Dict[str, Any] = {
            "status": "ok",
            "pharokka": {"genome": {}, "functions": []},
            "phold": {
                "predictions": [],
                "confidence": {"high": 0, "medium": 0, "low": 0, "none": 0},
                "total_cds": 0,
            },
            "phagescope_backfill": None,
            "visual_map": None,
            "phylogeny_map": None,
            "type_counts": {},
        }

        # 1. 整合注释详表
        final_tsv = anno_dir / "Integrated_Final_Annotations.tsv"
        if not final_tsv.exists():
            final_tsv = next(anno_dir.glob("Integrated_Final_Annotations.tsv"), None)

        if final_tsv and final_tsv.exists():
            try:
                with open(final_tsv, "r", encoding="utf-8") as f:
                    rows = list(csv.DictReader(f, delimiter="\t"))

                predictions = []
                func_counts = {}
                type_counts = {}  # CDS / tRNA / pseudogene
                backfill_count = 0

                for r in rows:
                    feat_type = r.get("Type", "CDS")
                    type_counts[feat_type] = type_counts.get(feat_type, 0) + 1

                    func = r.get("Function", "").strip() or "unknown function"
                    func_counts[func] = func_counts.get(func, 0) + 1

                    notes = r.get("Notes", "")
                    # 从实际 Notes 推导置信度:
                    #   有 PhageScope 回填 → medium (结构预测辅助)
                    #   有明确功能且非 unknown → high
                    #   unknown 且无 notes → none
                    if "PhageScope" in notes:
                        conf = "medium"
                        backfill_count += 1
                    elif func != "unknown function" and func:
                        conf = "high"
                    else:
                        conf = "none"

                    predictions.append({
                        "cds_id": r.get("ID", ""),
                        "start": r.get("Start", ""),
                        "end": r.get("End", ""),
                        "strand": r.get("Strand", ""),
                        "type": feat_type,
                        "function": func,
                        "product": r.get("Product", ""),
                        "notes": notes,
                        "confidence": conf,
                    })

                # 置信度统计
                conf_counts = {"high": 0, "medium": 0, "low": 0, "none": 0}
                for p in predictions:
                    conf_counts[p["confidence"]] = conf_counts.get(p["confidence"], 0) + 1

                cds_count = type_counts.get("CDS", 0)

                result["phold"]["predictions"] = predictions
                result["phold"]["confidence"] = conf_counts
                result["phold"]["total_cds"] = cds_count
                result["type_counts"] = type_counts

                # 前端图表数据
                result["pharokka"]["functions"] = [
                    {"name": k, "count": v} for k, v in func_counts.items()
                ]
                # 前端需要一个 "CDS" 总计条目
                if "CDS" not in func_counts:
                    result["pharokka"]["functions"].append({"name": "CDS", "count": cds_count})

            except Exception as e:
                logger.warning(f"[Report] Annotation parse failed: {e}")

        # 2. PhageScope 回填摘要
        bf_json = next(anno_dir.rglob("phagescope_backfill_summary.json"), None)
        if bf_json:
            try:
                with open(bf_json, "r", encoding="utf-8") as f:
                    result["phagescope_backfill"] = json.load(f)
            except Exception as _exc:
                logger.warning("读取组装注释报告 phagescope_backfill.json 失败: %s", _exc)

        # 3. 基因组图谱
        plot_dir = anno_dir / "phage_plot"
        if plot_dir.exists():
            pngs = sorted(
                list(plot_dir.glob("*.png")),
                key=lambda x: x.stat().st_size, reverse=True,
            )
            if pngs:
                result["visual_map"] = f"phageannotationstep/phage_plot/{pngs[0].name}"
            
            tree_png = anno_dir / "phage_plot" / "phage_phylogeny.png"
            if tree_png.exists():
                result["phylogeny_map"] = "phageannotationstep/phage_plot/phage_phylogeny.png"

        return result

    # ═══════════════════════════════════════════════════
    # 数据库元数据注入
    # ═══════════════════════════════════════════════════

    def _enrich_from_db(self, report: dict):
        """从 SQLite 恢复流水线保存的深度审计结果"""
        try:
            from ...core.assembly_db import assembly_db
            task_data = assembly_db.get_task(self.task_dir.name)
            if not task_data or not task_data.get("results"):
                return

            results_raw = task_data["results"]
            data_obj = json.loads(results_raw) if isinstance(results_raw, str) else results_raw
            # 处理双层嵌套
            results = data_obj.get("results", data_obj) if isinstance(data_obj, dict) else data_obj

            if not isinstance(results, dict):
                return

            report["telemetry"] = results.get("telemetry")
            report["phagescope_audit"] = results.get("phagescope_audit", {})
            
            #  深度暴露 V5 工业管道新增评估参数
            report["host_prediction"] = results.get("host_prediction", {})
            report["lifecycle_prediction"] = results.get("lifecycle_prediction", {})
            report["correction_metadata"] = results.get("correction_metadata", {})
            # 如果存在溶源分离记录，提取隔离出的病毒 Contig 数量与切口数据
            if "vibrant_contigs" in results or "phi_spy_results" in results:
                report["prophage_separation"] = {
                    "vibrant_contigs": results.get("vibrant_contigs", 0),
                    "phi_spy_results": results.get("phi_spy_results", {})
                }
            
            # 注入基因组元信息到前端期望位置
            gm = results.get("genomic_metrics", {})
            if report.get("annotation"):
                genome_info = report["annotation"].setdefault("pharokka", {}).setdefault("genome", {})

                gc_str = gm.get("gc_content", "") or ""
                density_str = gm.get("coding_density", "") or ""

                genome_info.update({
                    "length": gm.get("total_length"),
                    "gc_perc": gc_str.replace("%", "") if isinstance(gc_str, str) else gc_str,
                    "cds_coding_density": density_str.replace("%", "") if isinstance(density_str, str) else density_str,
                    "topology": gm.get("topology"),
                })

                # 回填摘要
                if not report["annotation"].get("phagescope_backfill"):
                    report["annotation"]["phagescope_backfill"] = results.get("phagescope_backfill")

        except Exception as e:
            logger.warning(f"[Report] DB enrichment failed: {e}")
