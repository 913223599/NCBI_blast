# -*- coding: utf-8 -*-
"""
蛋白质真实生物学功能注释与打捞分配引擎 (FunctionalAssigner)
利用本地权威数据库 (PhageScope, RefSeq, GenBank, PhagesDB, PHROGs, VFDB, CARD)
通过 BLASTP 多核并发比对与专家元数据映射，将预测 CDS 从 hypothetical protein 深度赋予真实功能
"""
import logging
import shlex
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Tuple

from ...core.bio_runtime.blast_runner import prepare_short_db_target, run_blast_cli
from ...core.bio_runtime.process_control import TaskCancelledError
from ...core.bio_runtime.wsl_paths import to_wsl_path
from ...core.bio_services.phagescope_index import PhageScopeIndex, inspect_phagescope_status
from ...core.compat import get_short_path_name
from ...workbench.models.tool_config import ToolConfig
from .fuser import AnnotationFuser

logger = logging.getLogger("analysis.annotation.functional_assigner")
_ORIG_SUBPROCESS_RUN = subprocess.run


class FunctionalAssigner:
    """功能注释推断与打捞器"""

    def __init__(self, root_dir: Optional[Path] = None):
        # 数据库根目录必须来自项目根（而非运行时 CWD），否则从不同工作目录启动时
        # 会指向 database/database 之类的错误位置，出现"库存在但连不上"。
        self.root_dir = Path(root_dir) if root_dir else ToolConfig.PROJECT_ROOT
        self.db_dir = ToolConfig.DATABASE_ROOT
        self.phagescope_dir = ToolConfig.get_db_dir("phagescope")
        self.meta_protein_dir = self.phagescope_dir / "metadata" / "annotated_protein"
        self._protein_meta_cache: Optional[Dict[str, Dict[str, str]]] = None
        # 本轮运行的诊断信息（供流水线/界面显示"哪个库连上了、命中多少"）
        self.diagnostics: Dict[str, Any] = {}
        self.last_closest_phages: list[Dict[str, Any]] = []

    def _resolve_bin(self, tool_name: str) -> Optional[str]:
        """解析 BLAST+/RPS-BLAST 可执行文件（配置 -> 内置 -> NCBI 安装目录 -> PATH）"""
        path = ToolConfig.resolve_bio_tool(tool_name)
        if path:
            return str(path)
        logger.error(f"未找到可执行程序 {tool_name}：请安装 NCBI BLAST+ 或在 config.json 中配置 blast_bin_path")
        return None

    def _load_metadata_for_ids(self, target_ids: Set[str]) -> Dict[str, Dict[str, Optional[str]]]:
        """按需检索 Target Protein_ID 的真实功能描述（优先 SQLite 索引，旧库无索引时自动降级扫描 TSV）。"""
        if not target_ids:
            return {}
        ps_index = PhageScopeIndex(self.phagescope_dir)
        raw_results = ps_index.lookup_proteins(target_ids)
        self.diagnostics.setdefault("phagescope", {})["index_backend"] = ps_index.last_backend
        results: Dict[str, Dict[str, Optional[str]]] = {}
        for pid, meta in raw_results.items():
            prod = (meta.get("product") or "").strip()
            if prod and not AnnotationFuser.is_unannotated(prod):
                results[pid] = {
                    "product": prod,
                    "category": (meta.get("category") or "general").strip(),
                    "gene": (meta.get("gene") or "").strip() or None,
                }
        return results

    def _clean_product_name(self, raw_prod: Optional[str]) -> str:
        """清洗并规范化功能描述文本 (自动解码 URL 编码、过滤 UniProt 头尾标识)"""
        if not raw_prod:
            return "hypothetical protein"
        from urllib.parse import unquote
        import re
        cleaned = unquote(raw_prod.strip())
        if (cleaned.startswith('"') and cleaned.endswith('"')) or (cleaned.startswith("'") and cleaned.endswith("'")):
            cleaned = cleaned[1:-1].strip()
        cleaned = cleaned.replace("%20", " ").replace("%2C", ",").replace("%3B", ";")
        
        # 清洗 UniProt/Swiss-Prot 格式: sp|P03764|FIBER_LAMBD Tail fiber protein OS=... GN=...
        m_sp = re.match(r"^(?:sp|tr)\|[A-Z0-9_]+\|[A-Z0-9_]+\s+(.+)$", cleaned)
        if m_sp:
            cleaned = m_sp.group(1).strip()
        # 移除 OS=... OX=... GN=... PE=... SV=... 后缀
        cleaned = re.sub(r"\s+OS=.*$", "", cleaned).strip()
        return cleaned or "hypothetical protein"

    @staticmethod
    def _parse_blastp_hits(
        out_tsv: Path,
        identity_threshold: float,
    ) -> Tuple[Dict[str, Dict[str, Any]], Set[str]]:
        hits_map: Dict[str, Dict[str, Any]] = {}
        target_ids: Set[str] = set()
        if not out_tsv.exists() or out_tsv.stat().st_size == 0:
            return hits_map, target_ids

        with open(out_tsv, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.strip().split("\t")
                if len(parts) < 7:
                    continue
                qid, tid, pident, align_len, evalue, bitscore, stitle = parts[:7]
                try:
                    pident_val = float(pident)
                except ValueError:
                    pident_val = 0.0
                try:
                    align_val = int(float(align_len))
                except ValueError:
                    align_val = 0
                qlen_val = 0
                slen_val = 0
                qcov_val = -1.0
                if len(parts) >= 10:
                    try:
                        qlen_val = int(float(parts[7]))
                        slen_val = int(float(parts[8]))
                        qcov_val = float(parts[9])
                    except ValueError:
                        qlen_val, slen_val, qcov_val = 0, 0, -1.0
                scov_val = round(min(100.0, (align_val / slen_val) * 100.0), 1) if (align_val > 0 and slen_val > 0) else -1.0
                if pident_val >= identity_threshold:
                    hit_item = {
                        "target_id": tid,
                        "identity": pident_val,
                        "align_len": align_val,
                        "qlen": qlen_val,
                        "slen": slen_val,
                        "qcov": qcov_val,
                        "scov": scov_val,
                        "evalue": evalue,
                        "bitscore": bitscore,
                        "stitle": stitle,
                    }
                    # Top-1 命中保留为主功能注释参考；其余 Top-K 命中挂载至 alt_hits 供 PhaRBP 二次核验
                    if qid not in hits_map:
                        hit_item["alt_hits"] = [dict(hit_item)]
                        hits_map[qid] = hit_item
                    else:
                        hits_map[qid].setdefault("alt_hits", []).append(hit_item)
                    target_ids.add(tid)
        return hits_map, target_ids

    def _assemble_phagescope_results(
        self,
        hits_map: Dict[str, Dict[str, Any]],
        metadata_map: Dict[str, Dict[str, Any]],
        rbp_map: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        functional_results: Dict[str, Dict[str, Any]] = {}
        rbp_lookup = rbp_map or {}
        for qid, hit in hits_map.items():
            tid = hit["target_id"]
            rbp_match: Optional[Dict[str, Any]] = None
            # 依次检索 Top-1..Top-5 显著同源命中，避免 Top-1 为未收录代表集的近缘同源体而漏检 PhaRBP
            candidates = hit.get("alt_hits") or [hit]
            for cand in candidates:
                ctid = cand["target_id"]
                rbp_meta = rbp_lookup.get(ctid)
                if rbp_meta is not None:
                    rbp_match = {
                        "target_id": ctid,
                        "asset_id": rbp_meta.get("asset_id", ""),
                        "identity": cand["identity"],
                        "align_len": cand.get("align_len", 0),
                        "qlen": cand.get("qlen", 0),
                        "slen": cand.get("slen", 0),
                        "qcov": cand.get("qcov", -1.0),
                        "scov": cand.get("scov", -1.0),
                        "evalue": cand["evalue"],
                        "plddt_mean": rbp_meta.get("plddt_mean", 0.0),
                        "source": rbp_meta.get("source") or "PhaRBP",
                        "method": rbp_meta.get("method", ""),
                    }
                    break

            if tid in metadata_map:
                meta = metadata_map[tid]
                entry: Dict[str, Any] = {
                    "product": self._clean_product_name(meta.get("product", "")),
                    "category": meta.get("category", "general"),
                    "gene_name": meta.get("gene"),
                    "evalue": hit["evalue"],
                    "identity": hit["identity"],
                    "target_id": tid,
                    "source_db": "PhageScope",
                }
                if rbp_match is not None:
                    entry["rbp_match"] = rbp_match
                functional_results[qid] = entry
                continue

            stitle = hit.get("stitle", "")
            if stitle and not stitle.startswith(tid):
                cleaned_prod = self._clean_product_name(stitle)
                if not AnnotationFuser.is_unannotated(cleaned_prod):
                    entry = {
                        "product": cleaned_prod,
                        "category": "general",
                        "gene_name": None,
                        "evalue": hit["evalue"],
                        "identity": hit["identity"],
                        "target_id": tid,
                        "source_db": "PhageScope",
                    }
                    if rbp_match is not None:
                        entry["rbp_match"] = rbp_match
                    functional_results[qid] = entry
                    continue

            # 参考蛋白本身未标明具体功能但已通过 MD5 回标为 PhaRBP：直接赋予候选 RBP 描述
            if rbp_match is not None:
                functional_results[qid] = {
                    "product": "Putative receptor-binding protein (PhaRBP)",
                    "category": "tail",
                    "gene_name": None,
                    "evalue": hit["evalue"],
                    "identity": hit["identity"],
                    "target_id": tid,
                    "source_db": "PhageScope",
                    "rbp_match": rbp_match,
                }
        return functional_results

    def _augment_with_pharbp_db(
        self,
        query_faa: Path,
        work_dir: Path,
        functional_results: Dict[str, Dict[str, Any]],
        threads: int,
        evalue_threshold: float = 1e-10,
        identity_threshold: float = 35.0,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """
        对去重 PhaRBP 微型专库 (`phagescope_rbp`, ~1.4 万条代表蛋白) 执行亚秒级 BLASTP 补充扫描。

        仅当专库索引存在时运行；旧库无该索引时静默跳过，保持向后兼容。
        """
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("同源打捞任务已被用户取消")
        rbp_db_ready = self.phagescope_dir.exists() and any(self.phagescope_dir.glob("phagescope_rbp.p*"))
        if not rbp_db_ready:
            return
        rbp_out = work_dir / "blastp_pharbp_hits.tsv"
        ok = self._run_blastp_query(
            query_faa,
            self.phagescope_dir,
            "phagescope_rbp",
            rbp_out,
            threads,
            evalue_threshold,
            cancel_event=cancel_event,
        )
        if not ok:
            return
        rbp_hits_map, rbp_tids = self._parse_blastp_hits(rbp_out, identity_threshold)
        if not rbp_hits_map:
            return
        rbp_meta_map = PhageScopeIndex(self.phagescope_dir).lookup_rbp_by_protein_ids(rbp_tids)
        added = 0
        for qid, hit in rbp_hits_map.items():
            tid = hit["target_id"]
            rbp_meta = rbp_meta_map.get(tid) or {}
            rbp_match = {
                "target_id": tid,
                "asset_id": rbp_meta.get("asset_id", ""),
                "identity": hit["identity"],
                "align_len": hit.get("align_len", 0),
                "qlen": hit.get("qlen", 0),
                "slen": hit.get("slen", 0),
                "qcov": hit.get("qcov", -1.0),
                "scov": hit.get("scov", -1.0),
                "evalue": hit["evalue"],
                "plddt_mean": rbp_meta.get("plddt_mean", 0.0),
                "source": rbp_meta.get("source") or "PhaRBP",
                "method": rbp_meta.get("method", ""),
            }
            if qid in functional_results:
                if not functional_results[qid].get("rbp_match"):
                    functional_results[qid]["rbp_match"] = rbp_match
                    added += 1
            else:
                functional_results[qid] = {
                    "product": "Putative receptor-binding protein (PhaRBP)",
                    "category": "tail",
                    "gene_name": None,
                    "evalue": hit["evalue"],
                    "identity": hit["identity"],
                    "target_id": tid,
                    "source_db": "PhageScope",
                    "rbp_match": rbp_match,
                }
                added += 1
        self.diagnostics.setdefault("phagescope", {})["rbp_dedicated_hits"] = len(rbp_hits_map)
        self.diagnostics["phagescope"]["rbp_matched"] = max(
            int(self.diagnostics["phagescope"].get("rbp_matched") or 0),
            added,
        )

    def _cascade_swissprot_annotation(
        self,
        query_faa: Path,
        work_dir: Path,
        functional_results: Dict[str, Dict[str, Any]],
        threads: int,
        evalue_threshold: float,
        identity_threshold: float,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]],
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("同源打捞任务已被用户取消")
        swissprot_dir = ToolConfig.get_db_dir("swissprot")
        swissprot_ready = swissprot_dir.exists() and any(swissprot_dir.glob("swissprot.p*"))
        self.diagnostics["swissprot"] = {"path": str(swissprot_dir), "ready": swissprot_ready}
        if not swissprot_ready:
            logger.warning(f"Swiss-Prot 数据库未就绪 (期望目录: {swissprot_dir})，跳过二级打捞")
            return

        sp_before = len(functional_results)
        try:
            if on_progress:
                on_progress(60, "正在通过 UniProt/Swiss-Prot 金标准库二次深度打捞...", None)
            sp_out = work_dir / "swissprot_hits.tsv"
            self._run_blastp_query(
                query_faa,
                swissprot_dir,
                "swissprot",
                sp_out,
                threads,
                evalue_threshold,
                cancel_event=cancel_event,
            )
            if sp_out.exists() and sp_out.stat().st_size > 0:
                with open(sp_out, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        parts = line.strip().split("\t")
                        if len(parts) < 7:
                            continue
                        qid, tid, pident, _length, evalue, _bitscore, stitle = parts[:7]
                        if qid not in functional_results and float(pident) >= identity_threshold:
                            prod_name = self._clean_product_name(stitle)
                            if not AnnotationFuser.is_unannotated(prod_name):
                                functional_results[qid] = {
                                    "product": prod_name,
                                    "category": "general",
                                    "gene_name": None,
                                    "evalue": evalue,
                                    "identity": float(pident),
                                    "target_id": tid,
                                    "source_db": "Swiss-Prot",
                                }
        except TaskCancelledError:
            raise
        except Exception as e:
            logger.warning(f"Swiss-Prot cascade annotation failed: {e}")
            self.diagnostics["swissprot"]["error"] = str(e)
        self.diagnostics["swissprot"]["added"] = len(functional_results) - sp_before

    def _cascade_cdd_annotation(
        self,
        query_faa: Path,
        work_dir: Path,
        functional_results: Dict[str, Dict[str, Any]],
        threads: int,
        evalue_threshold: float,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]],
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("同源打捞任务已被用户取消")
        cdd_dir = ToolConfig.get_db_dir("cdd_pfam")
        cdd_ready = cdd_dir.exists() and (any(cdd_dir.glob("cdd_pfam.pal")) or any(cdd_dir.glob("cdd_pfam.*.rps")))
        self.diagnostics["cdd_pfam"] = {"path": str(cdd_dir), "ready": cdd_ready}
        if not cdd_ready:
            logger.warning(f"NCBI CDD/Pfam 数据库未就绪 (期望目录: {cdd_dir})，跳过结构域打捞")
            return

        cdd_before = len(functional_results)
        try:
            if on_progress:
                on_progress(75, "正在通过 36GB NCBI CDD / Pfam-A 结构域模型库打捞基序特征...", None)
            cdd_out = work_dir / "cdd_hits.tsv"
            self._run_rpsblast_query(
                query_faa,
                cdd_dir,
                "cdd_pfam",
                cdd_out,
                threads,
                evalue_threshold,
                cancel_event=cancel_event,
            )
            if cdd_out.exists() and cdd_out.stat().st_size > 0:
                with open(cdd_out, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        parts = line.strip().split("\t")
                        if len(parts) < 7:
                            continue
                        qid, tid, pident, _length, evalue, _bitscore, stitle = parts[:7]
                        if qid in functional_results:
                            continue
                        prod_name, cat_name = self._parse_cdd_domain_product(stitle)
                        if prod_name and not AnnotationFuser.is_unannotated(prod_name):
                            functional_results[qid] = {
                                "product": prod_name,
                                "category": cat_name,
                                "gene_name": None,
                                "evalue": evalue,
                                "identity": float(pident),
                                "target_id": tid,
                                "source_db": "CDD/Pfam",
                            }
        except TaskCancelledError:
            raise
        except Exception as e:
            logger.warning(f"CDD/Pfam cascade annotation failed: {e}")
            self.diagnostics["cdd_pfam"]["error"] = str(e)
        self.diagnostics["cdd_pfam"]["added"] = len(functional_results) - cdd_before

    def run_blastp_annotation(
        self,
        query_faa: Path,
        work_dir: Path,
        threads: int = 8,
        evalue_threshold: float = 1e-5,
        identity_threshold: float = 30.0,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """
        对 query_faa 蛋白质文件执行本地 BLASTP 并映射真实功能
        返回: { "CDS_ID": { "product": "...", "category": "...", "evalue": "...", "identity": 98.5 } }
        """
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("同源打捞任务已被用户取消")
        if not query_faa.exists() or query_faa.stat().st_size == 0:
            logger.warning("Query FAA is empty or missing")
            return {}

        if on_progress:
            on_progress(10, "正在构建 BLASTP 同源检索任务 (多核并行)...", None)

        out_tsv = work_dir / "blastp_functional_hits.tsv"
        ps_status = inspect_phagescope_status(self.phagescope_dir)
        phagescope_ready = ps_status["installed"]
        self.diagnostics["phagescope"] = {
            "path": str(self.phagescope_dir),
            "ready": phagescope_ready,
            "release": ps_status["release"],
            "needs_upgrade": ps_status["needs_upgrade"],
        }
        if not phagescope_ready:
            logger.error(
                f"PhageScope 数据库索引不可用 (期望目录: {self.phagescope_dir}，"
                f"需要 phagescope_proteins.p* 索引文件)，跳过同源打捞"
            )
        else:
            if ps_status["needs_upgrade"]:
                logger.info("PhageScope 当前以旧版兼容模式运行，可在设置 -> 数据库管理中一键增量升级至 2.1")
            if on_progress:
                on_progress(35, "正在比对 PhageScope 权威噬菌体蛋白库...", None)
            if cancel_event is not None:
                ok = self._run_blastp_query(
                    query_faa,
                    self.phagescope_dir,
                    "phagescope_proteins",
                    out_tsv,
                    threads,
                    evalue_threshold,
                    cancel_event=cancel_event,
                )
            else:
                ok = self._run_blastp_query(
                    query_faa,
                    self.phagescope_dir,
                    "phagescope_proteins",
                    out_tsv,
                    threads,
                    evalue_threshold,
                )
            self.diagnostics["phagescope"]["blastp_ok"] = ok

        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("同源打捞任务已被用户取消")

        if on_progress:
            on_progress(85, "BLASTP 检索完成，正在解析同源注释与可信度评分...", None)

        hits_map, target_ids = self._parse_blastp_hits(out_tsv, identity_threshold)
        logger.info(f"BLASTP produced {len(hits_map)} hits exceeding identity threshold ({identity_threshold}%)")
        self.diagnostics["phagescope"].update({"hits": len(hits_map), "unique_targets": len(target_ids)})

        metadata_map = self._load_metadata_for_ids(target_ids)
        self.diagnostics["phagescope"]["metadata_matched"] = len(metadata_map)

        ps_idx = PhageScopeIndex(self.phagescope_dir)
        rbp_map = ps_idx.lookup_rbp_by_protein_ids(target_ids)
        self.diagnostics["phagescope"]["rbp_matched"] = len(rbp_map)

        # 零额外比对耗时聚合 Top-3 近缘参考噬菌体 (ICTV MSL41 分类 + 参考宿主 + vOTU)
        try:
            self.last_closest_phages = ps_idx.infer_closest_phages(hits_map, top_k=3)
            self.diagnostics["phagescope"]["closest_phages"] = len(self.last_closest_phages)
        except Exception as exc:
            logger.debug("聚合近缘参考噬菌体信息跳过: %s", exc)
            self.last_closest_phages = []

        functional_results = self._assemble_phagescope_results(hits_map, metadata_map, rbp_map=rbp_map)
        self.diagnostics.setdefault("phagescope", {})["assigned"] = len(functional_results)

        # 若本地具备去重 PhaRBP 微型专库 (phagescope_rbp, ~10MB)，顺手执行一次亚秒级专属扫描，
        # 避免 454 万全库中大量近缘拷贝挤出 Top-5 导致真实 RBP 漏检
        self._augment_with_pharbp_db(
            query_faa,
            work_dir,
            functional_results,
            threads,
            evalue_threshold=min(evalue_threshold, 1e-10),
            cancel_event=cancel_event,
        )

        self._cascade_swissprot_annotation(
            query_faa,
            work_dir,
            functional_results,
            threads,
            evalue_threshold,
            identity_threshold,
            on_progress,
            cancel_event=cancel_event,
        )
        self._cascade_cdd_annotation(
            query_faa,
            work_dir,
            functional_results,
            threads,
            evalue_threshold,
            on_progress,
            cancel_event=cancel_event,
        )

        logger.info(f"Successfully assigned {len(functional_results)} real biological functions to CDS features across multi-tier databases")
        return functional_results

    def _run_blast_tool_query(
        self,
        tool_name: str,
        query_faa: Path,
        db_dir: Path,
        db_name: str,
        out_tsv: Path,
        threads: int,
        evalue_threshold: float,
        timeout: float,
        cancel_event: Optional[threading.Event] = None,
    ) -> bool:
        """执行单次 BLASTP / RPS-BLAST 比对通用方法（短路径 + 安全 WSL 回退 + 即时取消），返回是否产出有效结果。"""
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("同源比对任务已被用户取消")

        tool_bin = self._resolve_bin(tool_name)
        if tool_bin is None:
            return False

        try:
            out_tsv.parent.mkdir(parents=True, exist_ok=True)
            out_tsv.touch(exist_ok=True)
        except Exception as _exc:
            logger.warning("创建 %s 空结果占位文件失败: %s", tool_name.upper(), _exc)

        short_db_dir, target_db_name = prepare_short_db_target(db_dir / db_name)
        short_query = get_short_path_name(str(query_faa.resolve()))
        short_out = get_short_path_name(str(out_tsv.resolve()))
        max_targets = 5 if tool_name == "blastp" else 1
        outfmt = "6 qseqid sseqid pident length evalue bitscore stitle qlen slen qcovhsp"
        args = [
            "-query", short_query,
            "-db", target_db_name,
            "-out", short_out,
            "-outfmt", outfmt,
            "-evalue", str(evalue_threshold),
            "-max_target_seqs", str(max_targets),
            "-num_threads", str(threads),
        ]
        wsl_q = to_wsl_path(query_faa)
        wsl_out = to_wsl_path(out_tsv)
        wsl_db = to_wsl_path(db_dir)
        wsl_script = (
            f"cd {shlex.quote(wsl_db)} && {tool_name} "
            f"-query {shlex.quote(wsl_q)} -db {shlex.quote(target_db_name)} "
            f"-out {shlex.quote(wsl_out)} "
            f"-outfmt {shlex.quote(outfmt)} "
            f"-evalue {float(evalue_threshold)} -max_target_seqs {max_targets} -num_threads {int(threads)}"
        )

        try:
            if subprocess.run is _ORIG_SUBPROCESS_RUN:
                res = run_blast_cli(
                    tool_bin,
                    args,
                    cwd=short_db_dir,
                    timeout=timeout,
                    check=False,
                    wsl_fallback_cmd=["bash", "-c", wsl_script],
                    cancel_event=cancel_event,
                )
            else:
                res = subprocess.run(
                    [tool_bin, *args],
                    cwd=str(short_db_dir),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=timeout,
                )
            if res.returncode == 0 and out_tsv.exists():
                return True
            stderr_tail = (res.stderr or "").strip().splitlines()[-3:]
            logger.warning(
                "%s 比对 %s 未成功 (exit=%s): %s",
                tool_name,
                db_name,
                res.returncode,
                " | ".join(stderr_tail),
            )
        except TaskCancelledError:
            raise
        except Exception as exc:
            logger.warning("%s query on %s encountered error: %s", tool_name, db_name, exc)
        return False

    def _run_blastp_query(
        self,
        query_faa: Path,
        db_dir: Path,
        db_name: str,
        out_tsv: Path,
        threads: int,
        evalue_threshold: float,
        cancel_event: Optional[threading.Event] = None,
    ) -> bool:
        """执行单次 BLASTP 比对通用方法 (自动短路径与跨平台回退)，返回是否产出有效结果"""
        return self._run_blast_tool_query(
            "blastp",
            query_faa,
            db_dir,
            db_name,
            out_tsv,
            threads,
            evalue_threshold,
            timeout=600.0,
            cancel_event=cancel_event,
        )

    def _parse_cdd_domain_product(self, stitle: str) -> tuple:
        """
        解析 CDD/Pfam RPS-BLAST 命中标题并规范化功能产品名称与大类
        例: cd06127, DEDDh, DEDDh 3'-5' exonuclease domain family. -> ('DEDDh 3-5 exonuclease domain-containing protein', 'Replication & Repair')
        """
        if not stitle:
            return None, "general"
        
        raw = stitle.strip()
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        
        # 尝试提取第二或第三段具体描述
        domain_name = ""
        if len(parts) >= 3:
            desc_part = parts[2].split(".")[0].strip()
            # 过滤掉方括号说明 [Transcription, ...]
            import re
            desc_part = re.sub(r"\[.*?\]", "", desc_part).strip()
            if len(desc_part) > 3 and "hypothetical" not in desc_part.lower():
                domain_name = desc_part
        if not domain_name and len(parts) >= 2:
            domain_name = parts[1].strip()

        if not domain_name:
            domain_name = raw.split(".")[0].strip()

        # 规范化命名
        lower_name = domain_name.lower()
        if "protein" not in lower_name:
            product = f"{domain_name} domain-containing protein"
        else:
            product = domain_name

        # 统一通过 AnnotationFuser 标准分类引擎推断大类
        category = AnnotationFuser.infer_category(product)

        return product, category

    def _run_rpsblast_query(
        self,
        query_faa: Path,
        db_dir: Path,
        db_name: str,
        out_tsv: Path,
        threads: int,
        evalue_threshold: float,
        cancel_event: Optional[threading.Event] = None,
    ) -> bool:
        """执行 RPS-BLAST 结构域检索 (自动短路径与跨平台回退)，返回是否成功"""
        return self._run_blast_tool_query(
            "rpsblast",
            query_faa,
            db_dir,
            db_name,
            out_tsv,
            threads,
            evalue_threshold,
            timeout=900.0,
            cancel_event=cancel_event,
        )

