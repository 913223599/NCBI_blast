# -*- coding: utf-8 -*-
"""
生物安全性审计与抗防御系统扫描引擎 (DeepSafetyAuditor)
集成 CARD (耐药基因 AMR)、VFDB (毒力因子 VF)、Anti-CRISPR (Acr) 与防御逃逸扫描
"""
import csv
import logging
import subprocess
import threading
from pathlib import Path
from typing import Dict, Any, Optional

from ...core.bio_runtime.blast_runner import prepare_short_db_target, run_blast_cli
from ...core.bio_runtime.process_control import TaskCancelledError
from ...core.bio_services import defense_scanner as _defense_scanner_mod
from ...core.bio_services.defense_scanner import scan_defense_and_antidefense
from ...core.bio_services.phagescope_index import PhageScopeIndex, inspect_phagescope_status
from ...core.compat import get_short_path_name
from ...workbench.models.tool_config import ToolConfig

logger = logging.getLogger("analysis.annotation.deep_audit")
_ORIG_SCAN_DEFENSE = scan_defense_and_antidefense
_ORIG_SUBPROCESS_RUN = subprocess.run


class DeepSafetyAuditor:
    """深度生物安全性与毒力/耐药性审计器"""

    def __init__(self, root_dir: Optional[Path] = None):
        # 与流水线其他环节保持一致：数据库根目录取自项目根，并兼容 database/database 历史布局
        self.root_dir = Path(root_dir) if root_dir else ToolConfig.PROJECT_ROOT
        self.db_dir = ToolConfig.DATABASE_ROOT
        self.phagescope_dir = ToolConfig.get_db_dir("phagescope")
        self.meta_dir = self.phagescope_dir / "metadata"
        self.diagnostics: Dict[str, Any] = {}

    @staticmethod
    def _load_meta_table(sub_dir: Path, id_col: str, desc_col: str) -> Dict[str, str]:
        """读取专家元数据 TSV 表，构建蛋白 ID 到描述的映射。"""
        target_dict: Dict[str, str] = {}
        if not sub_dir.exists():
            return target_dict
        for tsv_file in sub_dir.glob("*.tsv"):
            try:
                with open(tsv_file, "r", encoding="utf-8", errors="ignore") as f:
                    for row in csv.DictReader(f, delimiter="\t"):
                        pid = row.get(id_col)
                        if pid:
                            target_dict[pid] = row.get(desc_col, "")
            except Exception as exc:
                logger.warning("读取安全审计元数据表失败 (%s): %s", tsv_file, exc)
        return target_dict

    @staticmethod
    def _run_local_blastp(
        blastp_bin: str,
        query_faa: Path,
        db_dir: Path,
        db_name: str,
        out_file: Path,
        threads: int,
        max_targets: int = 1,
        evalue: str = "1e-5",
        cancel_event: Optional[threading.Event] = None,
    ) -> bool:
        """执行受控超时、显式 UTF-8 与支持取消的本地 BLASTP 安全审计比对。"""
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("生物安全审计任务已被用户取消")
        try:
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.touch(exist_ok=True)
            short_db_dir, target_db_name = prepare_short_db_target(db_dir / db_name)
            args = [
                "-query", get_short_path_name(str(query_faa.resolve())),
                "-db", target_db_name,
                "-out", get_short_path_name(str(out_file.resolve())),
                "-outfmt", "6 qseqid sseqid pident length evalue bitscore stitle qlen slen qcovhsp",
                "-evalue", evalue,
                "-max_target_seqs", str(max_targets),
                "-num_threads", str(threads),
            ]
            if subprocess.run is _ORIG_SUBPROCESS_RUN:
                res = run_blast_cli(
                    blastp_bin,
                    args,
                    cwd=short_db_dir,
                    timeout=180.0,
                    check=False,
                    cancel_event=cancel_event,
                )
            else:
                res = subprocess.run(
                    [blastp_bin, *args],
                    cwd=str(short_db_dir),
                    capture_output=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=180,
                )
            return res.returncode == 0 and out_file.exists()
        except TaskCancelledError:
            raise
        except Exception as exc:
            logger.warning("本地安全审计 BLASTP 执行失败 (db=%s): %s", db_name, exc)
            return False

    def _scan_phagescope_safety(
        self,
        blastp_bin: str,
        query_faa: Path,
        work_dir: Path,
        threads: int,
        amr_index: Dict[str, str],
        vf_index: Dict[str, str],
        acr_index: Dict[str, str],
        amr_hits: Dict[str, dict],
        vf_hits: Dict[str, dict],
        acr_hits: Dict[str, dict],
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """扫描 PhageScope 元数据并按最高 bitscore 分别归并至 AMR / VF / Acr 命中池。"""
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("生物安全审计任务已被用户取消")
        if not (self.phagescope_dir.exists() and any(self.phagescope_dir.glob("phagescope_proteins.p*"))):
            return
        ps_out = work_dir / "safety_phagescope_hits.tsv"
        if not self._run_local_blastp(
            blastp_bin,
            query_faa,
            self.phagescope_dir,
            "phagescope_proteins",
            ps_out,
            threads,
            max_targets=5,
            evalue="1e-10",
            cancel_event=cancel_event,
        ):
            return
        parsed_hits = []
        target_ids = set()
        with open(ps_out, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                cols = line.strip().split("\t")
                if len(cols) < 6:
                    continue
                cds_id, target_id, identity, align_len, evalue, bitscore = cols[:6]
                try:
                    ident_val = float(identity)
                    score_val = float(bitscore)
                    align_val = int(align_len)
                except ValueError as exc:
                    logger.debug("PhageScope 安全审计跳过异常行 (%s): %s", line.strip()[:60], exc)
                    continue

                target_ids.add(target_id)
                parsed_hits.append(
                    {
                        "cds_id": cds_id,
                        "target_id": target_id,
                        "identity": ident_val,
                        "align_len": align_val,
                        "evalue": evalue,
                        "bitscore": score_val,
                    }
                )

        if target_ids and not (amr_index or vf_index or acr_index):
            ps_index = PhageScopeIndex(self.phagescope_dir)
            queried = ps_index.lookup_safety_for_ids(target_ids)
            amr_index = queried["amr"]
            vf_index = queried["vf"]
            acr_index = queried["acr"]
            self.diagnostics["phagescope_safety_backend"] = ps_index.last_backend

        for hit_item in parsed_hits:
            cds_id = hit_item["cds_id"]
            target_id = hit_item["target_id"]
            score_val = hit_item["bitscore"]
            for index_map, hit_pool, desc_key in (
                (amr_index, amr_hits, "description"),
                (vf_index, vf_hits, "description"),
                (acr_index, acr_hits, "source"),
            ):
                if target_id in index_map and (cds_id not in hit_pool or score_val > hit_pool[cds_id]["bitscore"]):
                    item = dict(hit_item)
                    item[desc_key] = index_map[target_id]
                    hit_pool[cds_id] = item

    def _scan_direct_blastp_db(
        self,
        blastp_bin: str,
        query_faa: Path,
        db_dir: Path,
        db_prefix: str,
        out_file: Path,
        threads: int,
        target_hits: Dict[str, dict],
        min_identity: float = 40.0,
        borderline_hits: Optional[Dict[str, dict]] = None,
        min_qcov: float = 60.0,
        min_scov: float = 50.0,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """扫描本地独立安全库 (CARD / VFDB) 并基于覆盖度门控更新命中池。"""
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("生物安全审计任务已被用户取消")
        if not (db_dir.exists() and any(db_dir.glob(f"{db_prefix}.p*"))):
            return
        if not self._run_local_blastp(
            blastp_bin,
            query_faa,
            db_dir,
            db_prefix,
            out_file,
            threads,
            max_targets=1,
            evalue="1e-10",
            cancel_event=cancel_event,
        ):
            return
        with open(out_file, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                cols = line.strip().split("\t")
                if len(cols) < 7:
                    continue
                cds_id, target_id, identity, align_len, evalue, bitscore, stitle = cols[:7]
                try:
                    ident_val = float(identity)
                    if ident_val < min_identity:
                        continue
                    align_val = int(align_len)
                    score_val = float(bitscore)
                    hit_item: Dict[str, Any] = {
                        "cds_id": cds_id,
                        "target_id": target_id,
                        "identity": ident_val,
                        "align_len": align_val,
                        "evalue": evalue,
                        "bitscore": score_val,
                        "description": stitle,
                    }
                    if len(cols) >= 10:
                        qlen_val = max(1, int(float(cols[7])))
                        slen_val = max(1, int(float(cols[8])))
                        qcov_calc = round(min(100.0, (align_val / qlen_val) * 100.0), 2)
                        try:
                            qcov_val = round(float(cols[9]), 2)
                        except ValueError:
                            qcov_val = qcov_calc
                        scov_val = round(min(100.0, (align_val / slen_val) * 100.0), 2)
                        hit_item["query_coverage"] = qcov_val
                        hit_item["subject_coverage"] = scov_val
                        if qcov_val >= min_qcov and scov_val >= min_scov:
                            hit_item["confidence_tier"] = "high_confidence"
                            if cds_id not in target_hits or score_val > target_hits[cds_id]["bitscore"]:
                                target_hits[cds_id] = hit_item
                        elif borderline_hits is not None:
                            hit_item["confidence_tier"] = "borderline"
                            hit_item["source"] = db_prefix
                            bkey = f"{db_prefix}:{cds_id}"
                            if bkey not in borderline_hits or score_val > borderline_hits[bkey]["bitscore"]:
                                borderline_hits[bkey] = hit_item
                    else:
                        hit_item["confidence_tier"] = "unverified_coverage"
                        if cds_id not in target_hits or score_val > target_hits[cds_id]["bitscore"]:
                            target_hits[cds_id] = hit_item
                except ValueError as exc:
                    logger.debug("直接安全库 (%s) 跳过异常行 (%s): %s", db_prefix, line.strip()[:60], exc)

    @staticmethod
    def _finalize_audit_result(
        audit_result: Dict[str, Any],
        amr_hits: Dict[str, dict],
        vf_hits: Dict[str, dict],
        acr_hits: Dict[str, dict],
        borderline_hits: Optional[Dict[str, dict]] = None,
    ) -> Dict[str, Any]:
        """汇总安全命中与边界候选记录并生成合规状态评级与风险警告。"""
        audit_result["amr_genes"] = list(amr_hits.values())
        audit_result["virulent_factors"] = list(vf_hits.values())
        audit_result["anti_crispr_genes"] = list(acr_hits.values())
        audit_result["borderline_hits"] = list(borderline_hits.values()) if borderline_hits else []

        verified_acrs = [
            a for a in audit_result["anti_crispr_genes"]
            if "acranker" not in str(a.get("source", "")).lower() or a.get("identity", 0) >= 80.0
        ]
        total_acrs = len(audit_result["anti_crispr_genes"])
        if verified_acrs:
            audit_result["anti_crispr_status"] = f"Detected ({len(verified_acrs)} high-confidence Acr genes)"
        elif total_acrs > 0:
            audit_result["anti_crispr_status"] = f"Candidate Predicted ({total_acrs} ML predictions, low confidence)"
        else:
            audit_result["anti_crispr_status"] = "Not Detected"

        if audit_result["amr_genes"]:
            audit_result["safety_passed"] = False
            audit_result["risk_warnings"].append(f"检测到 {len(audit_result['amr_genes'])} 个潜在耐药基因 (CARD)")

        if audit_result["virulent_factors"]:
            audit_result["safety_passed"] = False
            audit_result["risk_warnings"].append(f"检测到 {len(audit_result['virulent_factors'])} 个潜在细菌毒力因子 (VFDB)")

        logger.info(
            "Safety Audit Complete: AMR=%s, VF=%s, Acr=%s, Borderline=%s, AntiDef=%s, SafetyPassed=%s",
            len(audit_result["amr_genes"]),
            len(audit_result["virulent_factors"]),
            len(audit_result["anti_crispr_genes"]),
            len(audit_result["borderline_hits"]),
            len(audit_result.get("anti_defense_systems", [])),
            audit_result["safety_passed"],
        )
        return audit_result

    def _run_defense_scan_safe(
        self,
        query_faa: Path,
        work_dir: Path,
        threads: int,
        audit_result: Dict[str, Any],
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """执行 DefenseFinder/dbAPIS HMM 扫描并安全填充结果字段。"""
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("生物安全审计任务已被用户取消")
        scan_fn = (
            _defense_scanner_mod.scan_defense_and_antidefense
            if scan_defense_and_antidefense is _ORIG_SCAN_DEFENSE
            else scan_defense_and_antidefense
        )
        try:
            if cancel_event is not None:
                def_res = scan_fn(query_faa, work_dir, threads=threads, cancel_event=cancel_event)
            else:
                def_res = scan_fn(query_faa, work_dir, threads=threads)
        except TaskCancelledError:
            raise
        except Exception as exc:
            logger.warning("DefenseFinder 抗防御系统扫描异常: %s", exc)
            audit_result["defense_scan_status"] = "failed"
            self.diagnostics["defense_scan"] = {"status": "failed", "error": str(exc)}
            return

        status_val = str(def_res.get("status") or "unavailable")
        audit_result["anti_defense_systems"] = list(def_res.get("anti_defense_systems") or [])
        audit_result["host_defense_hits"] = list(def_res.get("host_defense_hits") or [])
        audit_result["defense_scan_status"] = status_val
        self.diagnostics["defense_scan"] = {
            "status": status_val,
            "reason": def_res.get("reason", ""),
            "libraries": def_res.get("libraries", {}),
        }

    def run_safety_audit(
        self,
        query_faa: Path,
        work_dir: Path,
        threads: int = 8,
        enable_defense_scan: bool = True,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """
        对预测蛋白质执行深度安全性扫描
        返回包含 AMR、VF、Acr、抗防御系统及边界命中的详细检测结果与安全合规评级
        """
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("生物安全审计任务已被用户取消")

        audit_result: Dict[str, Any] = {
            "amr_genes": [],
            "virulent_factors": [],
            "anti_crispr_genes": [],
            "anti_crispr_status": "Not Detected",
            "anti_defense_systems": [],
            "host_defense_hits": [],
            "borderline_hits": [],
            "defense_scan_status": "skipped" if not enable_defense_scan else "unavailable",
            "safety_passed": True,
            "risk_warnings": [],
        }

        if not query_faa.exists() or query_faa.stat().st_size == 0:
            return audit_result

        ps_status = inspect_phagescope_status(self.phagescope_dir)
        if ps_status["sqlite_ready"]:
            # 2.1 SQLite 索引就绪时跳过启动全量 TSV 读入，在 BLASTP 命中后按 target_ids 毫秒级精确查询
            amr_index: Dict[str, str] = {}
            vf_index: Dict[str, str] = {}
            acr_index: Dict[str, str] = {}
            logger.info(
                "PhageScope 安全审计已启用 SQLite 按需索引 (库内 AMR=%s, VF=%s, Acr=%s)",
                ps_status.get("amr_rows", 0),
                ps_status.get("vf_rows", 0),
                ps_status.get("acr_rows", 0),
            )
        else:
            amr_index = self._load_meta_table(self.meta_dir / "amr", "Protein_id", "Aligned_Protein_in_CARD")
            vf_index = self._load_meta_table(self.meta_dir / "virulent_factor", "Protein_id", "Aligned_Protein_in_VFDB")
            acr_index = self._load_meta_table(self.meta_dir / "anti_crispr", "Protein_ID", "Source")

            logger.info(
                "Loaded Safety Metadata (TSV fallback): %s AMR entries, %s VF entries, %s Acr entries",
                len(amr_index),
                len(vf_index),
                len(acr_index),
            )

        amr_hits: Dict[str, dict] = {}
        vf_hits: Dict[str, dict] = {}
        acr_hits: Dict[str, dict] = {}
        borderline_hits: Dict[str, dict] = {}

        blastp_bin = ToolConfig.resolve_bio_tool("blastp")
        if blastp_bin is None:
            logger.error("未找到 blastp，可执行生物安全性审计被跳过；请安装 NCBI BLAST+ 或配置 blast_bin_path")
            self.diagnostics["blastp"] = "missing"
        else:
            blastp_cmd = str(blastp_bin)
            self._scan_phagescope_safety(
                blastp_cmd, query_faa, work_dir, threads,
                amr_index, vf_index, acr_index,
                amr_hits, vf_hits, acr_hits,
                cancel_event=cancel_event,
            )
            self._scan_direct_blastp_db(
                blastp_cmd, query_faa, ToolConfig.get_db_dir("card"),
                "card_protein", work_dir / "safety_card_direct_hits.tsv", threads, amr_hits,
                borderline_hits=borderline_hits,
                cancel_event=cancel_event,
            )
            self._scan_direct_blastp_db(
                blastp_cmd, query_faa, ToolConfig.get_db_dir("vfdb"),
                "vfdb", work_dir / "safety_vfdb_direct_hits.tsv", threads, vf_hits,
                borderline_hits=borderline_hits,
                cancel_event=cancel_event,
            )

        if enable_defense_scan:
            self._run_defense_scan_safe(query_faa, work_dir, threads, audit_result, cancel_event=cancel_event)
        else:
            audit_result["defense_scan_status"] = "skipped"

        return self._finalize_audit_result(
            audit_result,
            amr_hits,
            vf_hits,
            acr_hits,
            borderline_hits=borderline_hits,
        )
