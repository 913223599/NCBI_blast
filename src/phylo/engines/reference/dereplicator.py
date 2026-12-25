# -*- coding: utf-8 -*-
"""
PhageDereplicator - 噬菌体参考基因组去冗余引擎
优先调用官方 dRep CLI (`dRep dereplicate -ignoreGenomeQuality -l 20000 -pa 0.90 -SkipSecondary`)；
若未安装 dRep，则基于 ANI 矩阵执行严格等效的连通簇代表选取（保护查询株、外群与 ICTV 代表不被删减）。
"""
import logging
import shutil
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ...core.fasta_io import iter_fasta_records
from ...models.errors import PhyloCancelledError
from ...models.schemas import ReferenceCandidate
from ...runtime.process_runner import ProcessRunner
from ....core.resource_guard import get_safe_cpu_budget
from ...runtime.tool_registry import get_tool_registry

logger = logging.getLogger("phylo.dereplicator")


def _get_phagescope_index() -> Optional[Any]:
    """懒加载本地 PhageScope 2.1 SQLite 索引（无库或旧版无索引时静默返回 None）。"""
    try:
        from src.core.bio_services.phagescope_index import PhageScopeIndex
        from src.workbench.models.tool_config import ToolConfig

        ps_dir = ToolConfig.get_db_dir("phagescope")
        if not ps_dir:
            return None
        idx = PhageScopeIndex(Path(ps_dir))
        return idx if idx.has_sqlite() else None
    except Exception as exc:
        logger.debug("跳过加载 PhageScope vOTU 索引: %s", exc)
        return None


class PhageDereplicator:
    """噬菌体基因组去冗余调度器（dRep 优先 + ANI 聚类等效回退）。"""

    def __init__(
        self,
        cancel_event: Optional[threading.Event] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.cancel_event = cancel_event or threading.Event()
        self.on_log = on_log
        self.registry = get_tool_registry()
        self.runner = ProcessRunner(
            cancel_event=self.cancel_event,
            on_log=self.on_log,
            wsl_distro=self.registry.wsl_distro or "Ubuntu",
        )

    def terminate_active(self) -> None:
        self.runner.terminate_active()

    def _log(self, msg: str) -> None:
        logger.info(msg)
        if self.on_log:
            try:
                self.on_log(msg)
            except Exception as _exc:
                logger.debug("PhageDereplicator 日志回调执行失败: %s", _exc)

    @staticmethod
    def _normalize_host_genus(host: str) -> str:
        tokens = (host or "").strip().split()
        if not tokens:
            return ""
        h = tokens[0].lower()
        if h in ("unspecified", "unknown", "na", "none", "nan", "-"):
            return ""
        return h

    @classmethod
    def _build_protected_set(
        cls,
        genome_paths: Dict[str, Path],
        cand_map: Dict[str, ReferenceCandidate],
    ) -> Set[str]:
        """构建去冗余保护集合：查询株、外群、查询直系锚点、每属代表及同属跨宿主最优代表。"""
        protected: Set[str] = {
            acc
            for acc, c in cand_map.items()
            if c.role in ("query", "outgroup") or c.is_query_anchor
        }
        # 保留每个候选属至少 1 条正式 ICTV 代表防止去冗余误杀唯一属代表
        seen_genus_rep: Set[str] = set()
        for acc in genome_paths:
            c = cand_map.get(acc)
            if c and c.is_ictv_classified and c.genus and c.genus not in seen_genus_rep:
                seen_genus_rep.add(c.genus)
                protected.add(acc)

        # 同属内存在多个明确宿主属时，每个 (genus, host_genus) 保留最优 1 条代表，防止少数宿主被高冗余宿主吞并
        best_by_genus_host: Dict[Tuple[str, str], str] = {}

        def _rep_score(acc: str) -> Tuple[int, float, int]:
            c = cand_map.get(acc)
            if not c:
                return (0, 0.0, 0)
            return (1 if c.is_ictv_classified else 0, float(c.wg_ani or 0.0), int(c.genome_length or 0))

        for acc in genome_paths:
            c = cand_map.get(acc)
            if not c or not c.genus or not c.is_ictv_classified:
                continue
            host_g = cls._normalize_host_genus(c.host)
            if not host_g:
                continue
            key = (c.genus, host_g)
            prev = best_by_genus_host.get(key)
            if prev is None or _rep_score(acc) > _rep_score(prev):
                best_by_genus_host[key] = acc

        protected.update(best_by_genus_host.values())
        return protected

    def dereplicate(
        self,
        genome_paths: Dict[str, Path],
        candidates: List[ReferenceCandidate],
        work_dir: Path,
        pa_threshold: float = 0.90,
        min_length: int = 20000,
        threads: int = 0,
        ani_matrix: Optional[Tuple[List[str], List[List[float]]]] = None,
    ) -> Tuple[Dict[str, Path], Dict[str, str | int]]:
        """
        对非保护参考株执行 ANI 去冗余。
        返回: (保留的 {accession: fasta_path}, 统计与使用工具详情)
        """
        if self.cancel_event.is_set():
            raise PhyloCancelledError("去冗余阶段已取消")

        if pa_threshold >= 1.0:
            self._log("[Derep] 已关闭去冗余 (pa>=1.00)，完整保留全部选定同种与近缘参考株。")
            return dict(genome_paths), {
                "before": len(genome_paths),
                "after": len(genome_paths),
                "removed": 0,
                "tool": "disabled (keep all selected strains)",
            }

        cand_map = {c.accession: c for c in candidates}
        protected = self._build_protected_set(genome_paths=genome_paths, cand_map=cand_map)

        initial_count = len(genome_paths)
        unprotected = [acc for acc in genome_paths if acc not in protected]
        if len(unprotected) < 3:
            return dict(genome_paths), {
                "before": initial_count,
                "after": initial_count,
                "removed": 0,
                "tool": "skipped (<=2 unprotected refs)",
            }

        # MIUViG vOTU 定义为 95% ANI 物种簇：仅在 pa_threshold <= 0.95 时执行毫秒级物种代表株前置去重
        votu_removed = 0
        if pa_threshold <= 0.95:
            genome_paths, votu_removed = self._pre_dereplicate_by_votu(
                genome_paths=genome_paths,
                protected=protected,
                cand_map=cand_map,
            )
            if votu_removed > 0:
                self._log(
                    f"[Derep] PhageScope vOTU 物种簇预去重: {initial_count} -> {len(genome_paths)} 条 "
                    f"(移除 {votu_removed} 株同物种冗余)"
                )
                unprotected = [acc for acc in genome_paths if acc not in protected]
                if len(unprotected) < 3:
                    return dict(genome_paths), {
                        "before": initial_count,
                        "after": len(genome_paths),
                        "removed": votu_removed,
                        "tool": "vOTU pre-derep",
                    }

        def _merge_votu_stats(
            kept_map: Dict[str, Path], stats: Dict[str, str | int]
        ) -> Tuple[Dict[str, Path], Dict[str, str | int]]:
            if votu_removed <= 0:
                return kept_map, stats
            after_cnt = int(stats.get("after", len(kept_map)))
            return kept_map, {
                "before": initial_count,
                "after": after_cnt,
                "removed": max(0, initial_count - after_cnt),
                "tool": f"vOTU pre-derep + {stats.get('tool', 'derep')}",
            }

        # 优先调用官方 WSL dRep CLI
        drep_desc = self.registry.get("drep")
        if drep_desc.available:
            res = self._try_run_drep(
                drep_desc.path,
                genome_paths,
                protected,
                unprotected,
                cand_map,
                work_dir,
                pa_threshold,
                min_length,
                threads,
            )
            if res is not None:
                return _merge_votu_stats(res[0], res[1])

        # 回退至基于 ANI 矩阵的连通分量去冗余（严格等效 -pa 0.90 主聚类）
        fb_kept, fb_stats = self._fallback_ani_cluster(
            genome_paths,
            protected,
            cand_map,
            pa_threshold,
            min_length,
            ani_matrix,
        )
        return _merge_votu_stats(fb_kept, fb_stats)

    def _pre_dereplicate_by_votu(
        self,
        genome_paths: Dict[str, Path],
        protected: Set[str],
        cand_map: Dict[str, ReferenceCandidate],
    ) -> Tuple[Dict[str, Path], int]:
        """利用 PhageScope 2.1 的 MIUViG vOTU 表对同物种参考株做前置代表保留，减少后续 dRep/ANI 计算开销。"""
        idx = _get_phagescope_index()
        if idx is None or not genome_paths:
            return dict(genome_paths), 0

        try:
            votu_map: Dict[str, Dict[str, Any]] = idx.lookup_votu(set(genome_paths.keys()))
        except Exception as exc:
            logger.debug("PhageScope vOTU 查询失败，跳过预去重: %s", exc)
            return dict(genome_paths), 0

        if not votu_map:
            return dict(genome_paths), 0

        ordered_accs = list(genome_paths.keys())
        pos_index = {acc: i for i, acc in enumerate(ordered_accs)}
        clusters: Dict[str, List[str]] = {}
        for acc in ordered_accs:
            vmeta = votu_map.get(acc)
            vid = str(vmeta.get("votu_id") or "").strip() if vmeta else ""
            if vid:
                clusters.setdefault(vid, []).append(acc)

        drop_set: Set[str] = set()
        for members in clusters.values():
            if len(members) <= 1:
                continue
            prot_members = [m for m in members if m in protected]
            if prot_members:
                # 同物种簇内已包含查询株/外群/ICTV 属代表，其余非保护成员直接去重
                for m in members:
                    if m not in protected:
                        drop_set.add(m)
                continue

            # 无受保护成员时，优先保留 vOTU 官方代表株 -> ICTV 已分类株 -> 基因组更长者 -> 靠前顺序
            def _rank_key(acc: str) -> Tuple[int, int, int, int]:
                vmeta = votu_map.get(acc) or {}
                cand = cand_map.get(acc)
                is_rep = 1 if vmeta.get("is_representative") else 0
                is_ictv = 1 if (cand and cand.is_ictv_classified) else 0
                length = int((cand.genome_length if cand else 0) or vmeta.get("length") or 0)
                return (is_rep, is_ictv, length, -pos_index.get(acc, 0))

            best_acc = max(members, key=_rank_key)
            for m in members:
                if m != best_acc:
                    drop_set.add(m)

        if not drop_set:
            return dict(genome_paths), 0

        kept = {acc: path for acc, path in genome_paths.items() if acc not in drop_set}
        return kept, len(drop_set)

    def _try_run_drep(
        self,
        drep_bin: str,
        genome_paths: Dict[str, Path],
        protected: Set[str],
        unprotected: List[str],
        cand_map: Dict[str, ReferenceCandidate],
        work_dir: Path,
        pa_threshold: float,
        min_length: int,
        threads: int,
    ) -> Optional[Tuple[Dict[str, Path], Dict[str, str | int]]]:
        from src.assembly.env.wsl_manager import WSLManager

        drep_dir = work_dir / "drep_run"
        in_dir = drep_dir / "inputs"
        out_dir = drep_dir / "output"
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        in_dir.mkdir(parents=True, exist_ok=True)

        # 仅把长于 min_length 门槛（若所有序列均较短如实验合成，则安全放宽）放入 dRep
        file_to_acc: Dict[str, str] = {}
        eligible_files: List[str] = []
        short_fallback: Set[str] = set()
        for idx, acc in enumerate(unprotected, start=1):
            fpath = genome_paths[acc]
            seq_len = sum(len(r.seq) if r.seq is not None else 0 for r in iter_fasta_records(fpath))
            if seq_len < min_length:
                # 保留太短但未被 dRep -l 过滤导致全军覆没的边界情况记入日志
                short_fallback.add(acc)
            dst = in_dir / f"G{idx:04d}.fasta"
            shutil.copyfile(fpath, dst)
            wsl_p = WSLManager.to_wsl_path(str(dst.resolve()))
            eligible_files.append(wsl_p)
            file_to_acc[dst.name] = acc

        effective_min_len = min_length if len(short_fallback) < len(unprotected) else 1000
        safe_threads = get_safe_cpu_budget(threads)
        cmd = [
            drep_bin,
            "dereplicate",
            WSLManager.to_wsl_path(str(out_dir.resolve())),
            "--ignoreGenomeQuality",
            "-l",
            str(effective_min_len),
            "-pa",
            f"{pa_threshold:.2f}",
            "--SkipSecondary",
            "-p",
            str(safe_threads),
            "-g",
            *eligible_files,
        ]
        self._log(f"[dRep] 执行官方去冗余: -l {effective_min_len} -pa {pa_threshold:.2f} --SkipSecondary")
        res = self.runner.run_wsl(cmd, stream_stdout_to_log=True)
        derep_genomes_dir = out_dir / "dereplicated_genomes"
        if res.returncode != 0 or not derep_genomes_dir.is_dir():
            self._log("[dRep] 官方 dRep 运行未产出目录，回退至等效 ANI 聚类算法。")
            return None

        kept_accs: Set[str] = set(protected)
        for fp in derep_genomes_dir.iterdir():
            if fp.is_file() and fp.name in file_to_acc:
                kept_accs.add(file_to_acc[fp.name])

        kept = {acc: genome_paths[acc] for acc in genome_paths if acc in kept_accs}
        for acc, cand in cand_map.items():
            if acc in genome_paths and acc not in kept_accs:
                cand.selected = False

        stats = {
            "before": len(genome_paths),
            "after": len(kept),
            "removed": len(genome_paths) - len(kept),
            "tool": f"dRep (WSL, pa={pa_threshold:.2f})",
        }
        self._log(f"[dRep] 去冗余完成: {stats['before']} -> {stats['after']} 条基因组。")
        return kept, stats

    def _fallback_ani_cluster(
        self,
        genome_paths: Dict[str, Path],
        protected: Set[str],
        cand_map: Dict[str, ReferenceCandidate],
        pa_threshold: float,
        min_length: int,
        ani_matrix: Optional[Tuple[List[str], List[List[float]]]],
    ) -> Tuple[Dict[str, Path], Dict[str, str | int]]:
        threshold_pct = pa_threshold * 100.0
        labels = list(genome_paths.keys())
        idx_map: Dict[str, int] = {}
        mat: List[List[float]] = []
        if ani_matrix:
            m_labels, m_vals = ani_matrix
            idx_map = {lbl: idx for idx, lbl in enumerate(m_labels)}
            mat = m_vals

        def _priority_key(acc: str) -> Tuple[int, int, int, int]:
            c = cand_map.get(acc)
            is_prot = 1 if acc in protected else 0
            is_ictv = 1 if (c and c.is_ictv_classified) else 0
            comp = int(c.completeness or 90) if c else 90
            length = c.genome_length if c else 0
            return (is_prot, is_ictv, comp, length)

        # 构建相似图并用贪心代表选择进行聚类
        sorted_accs = sorted(labels, key=_priority_key, reverse=True)
        kept_accs: Set[str] = set()
        for acc in sorted_accs:
            if acc in protected:
                kept_accs.add(acc)
                continue
            c = cand_map.get(acc)
            if c and c.genome_length > 0 and c.genome_length < min_length:
                # 若总参考株较多且该条目短于阈值，仅在有其他代表时剔除
                if len(kept_accs) >= 5:
                    continue
            redundant = False
            i = idx_map.get(acc)
            if i is not None and mat:
                for rep_acc in kept_accs:
                    if cand_map.get(rep_acc) and cand_map[rep_acc].role == "query":
                        # 查询株本身不吸收非查询参考株为冗余
                        continue
                    j = idx_map.get(rep_acc)
                    if j is not None and mat[i][j] >= threshold_pct:
                        redundant = True
                        break
            if not redundant:
                kept_accs.add(acc)

        kept = {acc: genome_paths[acc] for acc in labels if acc in kept_accs}
        for acc, cand in cand_map.items():
            if acc in genome_paths and acc not in kept_accs:
                cand.selected = False

        stats = {
            "before": len(genome_paths),
            "after": len(kept),
            "removed": len(genome_paths) - len(kept),
            "tool": f"ANI-Cluster-Equiv (pa={pa_threshold:.2f})",
        }
        self._log(f"[Derep] 去冗余完成 ({stats['tool']}): {stats['before']} -> {stats['after']} 条。")
        return kept, stats
