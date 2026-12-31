# -*- coding: utf-8 -*-
"""
SyntenyRibbonRenderer - 现代线性比较基因组共线性丝带图渲染器。
支持双模式：
- lovis4u：2025 NAR LoVis4u 风格，保守核心基因为低干扰中性浅灰，特异/变异/尾丝/抗防御基因为高亮彩色，底部配 PHROGs 功能色带条 + 阶梯标注
- clinker：经典曲线贝塞尔同源丝带风格，CDS 按 PHROGs 着色，连带按一致度灰度渐变填充
采用 4-mer 索引预筛 + Bio.Align.PairwiseAligner 并行精算蛋白相似性（多核保留主机安全核心数）。
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, TypedDict

import matplotlib.pyplot as plt
from Bio.Align import PairwiseAligner
from matplotlib.collections import PatchCollection
from matplotlib.patches import Patch, PathPatch, Polygon, Rectangle
from matplotlib.path import Path as MplPath

from ...core.resource_guard import get_safe_cpu_budget
from ..models import ParsedGenomeInput, SyntenyRenderRequest
from ..palette import (
    PHROG_CATEGORY_COLORS,
    PHROG_LEGEND_ORDER,
    apply_journal_rcparams,
    draw_text,
    get_journal_palette,
    normalize_phrog_category,
    save_publication_figure,
)


def _kmers(seq: str, k: int = 4) -> Set[str]:
    s = seq.strip().upper()
    if len(s) < k:
        return {s} if s else set()
    return {s[i : i + k] for i in range(len(s) - k + 1)}


def _compute_pair_homologs(
    g_a: ParsedGenomeInput,
    g_b: ParsedGenomeInput,
    min_identity: float,
) -> List[Tuple[int, int, float]]:
    """计算相邻两条基因组之间的蛋白同源配对 [(idx_a, idx_b, identity_pct)]。"""
    cds_a = [(idx, f) for idx, f in enumerate(g_a.features) if f.translation]
    cds_b = [(idx, f) for idx, f in enumerate(g_b.features) if f.translation]
    if not cds_a or not cds_b:
        return []

    k = 4 if min(len(f.translation) for _, f in cds_a + cds_b) >= 10 else 2
    b_index: Dict[str, List[int]] = {}
    b_kmers: Dict[int, Set[str]] = {}
    for pos_b, (_orig_idx, feat) in enumerate(cds_b):
        ks = _kmers(feat.translation, k=k)
        b_kmers[pos_b] = ks
        for km in ks:
            b_index.setdefault(km, []).append(pos_b)

    aligner = PairwiseAligner()
    aligner.mode = "global"
    aligner.match_score = 1.0
    aligner.mismatch_score = 0.0
    aligner.open_gap_score = -0.5
    aligner.extend_gap_score = -0.2

    links: List[Tuple[int, int, float]] = []
    for orig_a, fa in cds_a:
        ka = _kmers(fa.translation, k=k)
        if not ka:
            continue
        hit_counts: Dict[int, int] = {}
        for km in ka:
            for pos_b in b_index.get(km, ()):
                hit_counts[pos_b] = hit_counts.get(pos_b, 0) + 1
        if not hit_counts:
            continue

        # 仅精算 k-mer 交集最高的前 3 个候选
        top_cands = sorted(hit_counts.items(), key=lambda x: x[1], reverse=True)[:3]
        best_idx_b: Optional[int] = None
        best_id = 0.0
        for pos_b, shared in top_cands:
            kb = b_kmers[pos_b]
            jac = shared / max(1, len(ka | kb))
            if jac < 0.08:
                continue
            orig_b, fb = cds_b[pos_b]
            score = aligner.score(fa.translation, fb.translation)
            ident = max(0.0, min(100.0, (score / max(len(fa.translation), len(fb.translation), 1)) * 100.0))
            if ident > best_id:
                best_id = ident
                best_idx_b = orig_b

        if best_idx_b is not None and best_id >= min_identity:
            links.append((orig_a, best_idx_b, round(best_id, 1)))
    return links


def _find_core_features(
    genomes: List[ParsedGenomeInput],
    pair_links: List[List[Tuple[int, int, float]]],
) -> Dict[Tuple[int, int], bool]:
    """标记哪些基因属于跨所有输入株的保守核心基因（用于 LoVis4u 去噪淡化）。"""
    n_g = len(genomes)
    if n_g <= 1:
        return {}
    parent: Dict[Tuple[int, int], Tuple[int, int]] = {}

    def find(x: Tuple[int, int]) -> Tuple[int, int]:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: Tuple[int, int], b: Tuple[int, int]) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for g_idx, links in enumerate(pair_links):
        for ia, ib, _ident in links:
            union((g_idx, ia), (g_idx + 1, ib))

    comp_genomes: Dict[Tuple[int, int], Set[int]] = {}
    for g_idx, g in enumerate(genomes):
        for f_idx in range(len(g.features)):
            root = find((g_idx, f_idx))
            comp_genomes.setdefault(root, set()).add(g_idx)

    is_core: Dict[Tuple[int, int], bool] = {}
    threshold_cnt = max(2, n_g)
    for g_idx, g in enumerate(genomes):
        for f_idx in range(len(g.features)):
            root = find((g_idx, f_idx))
            is_core[(g_idx, f_idx)] = len(comp_genomes.get(root, set())) >= threshold_cnt
    return is_core


_MAX_ARROW_ORFS = 850
_OVERVIEW_ORF_BINS = 420


class _OrfItem(TypedDict, total=False):
    start: float
    end: float
    strand: str
    color: str
    predicted: bool


class _OrfLayer(TypedDict):
    mode: str
    items: List[_OrfItem]


class _OrfBucket(TypedDict):
    start: float
    end: float
    color: str
    has_annotated: bool


class SyntenyRibbonRenderer:
    """LoVis4u / clinker / nucleotide_ribbon 现代比较基因组共线性丝带图渲染入口。"""

    @staticmethod
    def resolve_synteny_result_track_order(
        synteny_result: object,
        track_order: str = "original",
    ) -> Tuple[List[Any], Dict[str, Any]]:
        """
        根据 track_order 决定共线性出图的轨道顺序：
        - 'original' 或轨道数 <= 2：保持输入顺序；
        - 'similarity'：优先复用结果自带的 suggested_order，其次按 ani_matrix / pair_metrics 调用
          suggest_track_order，再缺失则按与参考轨的区块加权一致度降序兜底；
          若新相邻轨道相对原顺序出现断带（常见于仅跑 adjacent 的历史任务），附带明确告警。
        """
        from ...analysis.synteny.chaining import suggest_track_order
        from ...analysis.synteny.types import SyntenyResult

        if not isinstance(synteny_result, SyntenyResult):
            raise ValueError("无效的共线性结果对象")

        tracks = list(synteny_result.genomes)
        meta: Dict[str, Any] = {
            "track_order_used": "original",
            "ordered_labels": [t.label for t in tracks],
            "track_order_warning": "",
        }
        if track_order != "similarity" or len(tracks) <= 2:
            return tracks, meta

        by_id = {t.genome_id: t for t in tracks}
        id_set = set(by_id.keys())
        suggested = list(synteny_result.suggested_order or [])

        ordered_ids: List[str] = []
        if len(suggested) == len(tracks) and set(suggested) == id_set:
            ordered_ids = suggested
        else:
            ref_id = (
                synteny_result.reference_genome_id
                if synteny_result.reference_genome_id in id_set
                else tracks[0].genome_id
            )
            if synteny_result.ani_matrix or synteny_result.pair_metrics:
                cand_ids = suggest_track_order(
                    [t.genome_id for t in tracks],
                    ref_id,
                    synteny_result.ani_matrix,
                    synteny_result.pair_metrics,
                )
                if len(cand_ids) == len(tracks) and set(cand_ids) == id_set:
                    ordered_ids = cand_ids

            # 若历史结果既无 suggested_order 又无对参考的 ANI/指标，则按与参考轨的区块长度加权相似度兜底
            if not ordered_ids:
                scores: Dict[str, Tuple[float, int]] = {}
                for gid in id_set:
                    if gid == ref_id:
                        continue
                    weighted_id = 0.0
                    total_bp = 0
                    for blk in synteny_result.blocks:
                        if {blk.target_genome_id, blk.query_genome_id} == {ref_id, gid}:
                            weighted_id += float(blk.identity) * int(blk.length_bp)
                            total_bp += int(blk.length_bp)
                    mean_id = (weighted_id / total_bp) if total_bp > 0 else -1.0
                    scores[gid] = (mean_id, total_bp)
                others = sorted(scores.keys(), key=lambda g: scores[g], reverse=True)
                ordered_ids = [ref_id] + others

        ordered_tracks = [by_id[gid] for gid in ordered_ids]

        # 检查新相邻对是否存在连带缺失（帮助用户识别仅跑 adjacent 的历史任务）
        def _count_adjacent_pairs_with_blocks(seq: Sequence[Any]) -> int:
            adj_set = {
                frozenset((seq[i].genome_id, seq[i + 1].genome_id))
                for i in range(len(seq) - 1)
            }
            covered = {
                frozenset((blk.target_genome_id, blk.query_genome_id))
                for blk in synteny_result.blocks
                if frozenset((blk.target_genome_id, blk.query_genome_id)) in adj_set
            }
            return len(covered)

        total_adj = max(1, len(ordered_tracks) - 1)
        new_cov = _count_adjacent_pairs_with_blocks(ordered_tracks)
        orig_cov = _count_adjacent_pairs_with_blocks(tracks)
        warning_msg = ""
        if (
            synteny_result.comparison_scope != "all_vs_all"
            and new_cov < total_adj
            and new_cov < orig_cov
        ):
            warning_msg = (
                f"当前共线性任务仅执行了部分配对（{synteny_result.comparison_scope}），"
                f"按相似度梯度重排后 {total_adj - new_cov}/{total_adj} 组新相邻轨道无直接比对记录；"
                "如需完整丝带请在共线性分析中选择「全两两比对」重跑。"
            )

        meta = {
            "track_order_used": "similarity",
            "ordered_labels": [t.label for t in ordered_tracks],
            "track_order_warning": warning_msg,
        }
        return ordered_tracks, meta

    @staticmethod
    def _order_annotated_genomes_by_similarity(
        genomes: List[ParsedGenomeInput],
        min_identity: float,
        cached_ref_links: Optional[Dict[int, List[Tuple[int, int, float]]]] = None,
    ) -> List[ParsedGenomeInput]:
        """以首条基因组为参考，按蛋白同源平均一致度与参考命中占比降序重排其余轨道。"""
        if len(genomes) <= 2:
            return list(genomes)

        ref = genomes[0]
        ref_cds_count = max(1, sum(1 for f in ref.features if f.translation))
        other_indices = list(range(1, len(genomes)))
        workers = min(len(other_indices), max(1, get_safe_cpu_budget() // 2))

        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                computed = list(
                    ex.map(lambda idx: _compute_pair_homologs(ref, genomes[idx], min_identity), other_indices)
                )
        else:
            computed = [_compute_pair_homologs(ref, genomes[idx], min_identity) for idx in other_indices]

        scores: Dict[int, Tuple[float, float]] = {}
        for idx, links in zip(other_indices, computed):
            if cached_ref_links is not None:
                cached_ref_links[idx] = links
            if links:
                mean_id = sum(ident for _, _, ident in links) / len(links)
                hit_ratio = len(links) / ref_cds_count
            else:
                mean_id = -1.0
                hit_ratio = 0.0
            scores[idx] = (mean_id, hit_ratio)

        sorted_others = sorted(other_indices, key=lambda idx: scores[idx], reverse=True)
        return [ref] + [genomes[idx] for idx in sorted_others]

    @staticmethod
    def _build_ribbon_patch(
        x_top_s: float,
        x_top_e: float,
        x_bot_s: float,
        x_bot_e: float,
        y_top: float,
        y_bot: float,
        ribbon_style: str = "bezier",
        inverted: bool = False,
        facecolor: str = "#94a3b8",
        alpha: float = 0.5,
        zorder: int = 1,
    ) -> Patch:
        """构造共线性连接丝带（支持三次贝塞尔曲线与直线梯形，正反向坐标对称）。"""
        b_left, b_right = (x_bot_e, x_bot_s) if inverted else (x_bot_s, x_bot_e)
        if ribbon_style == "bezier":
            y_mid = (y_top + y_bot) * 0.5
            verts = [
                (x_top_s, y_top),
                (x_top_e, y_top),
                (x_top_e, y_mid),
                (b_right, y_mid),
                (b_right, y_bot),
                (b_left, y_bot),
                (b_left, y_mid),
                (x_top_s, y_mid),
                (x_top_s, y_top),
                (x_top_s, y_top),
            ]
            codes = [
                MplPath.MOVETO,
                MplPath.LINETO,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.LINETO,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.CURVE4,
                MplPath.CLOSEPOLY,
            ]
            return PathPatch(
                MplPath(verts, codes),
                facecolor=facecolor,
                edgecolor="none",
                alpha=alpha,
                zorder=zorder,
            )
        poly = [(x_top_s, y_top), (x_top_e, y_top), (b_right, y_bot), (b_left, y_bot)]
        return Polygon(poly, closed=True, facecolor=facecolor, edgecolor="none", alpha=alpha, zorder=zorder)

    @staticmethod
    def _collect_track_orf_items(
        features: Sequence[Any],
        total_length: int,
        palette_fallback: str = "#64748b",
    ) -> _OrfLayer:
        """
        汇总轨道内全部有效基因 ORF（彻底移除硬编码 600 截断）：
        - <= 850 个基因：逐个输出完整方向箭头（mode='arrow'）；
        - > 850 个基因：按覆盖 [0, total_length] 的像素桶均匀聚合（mode='bin'），
          保证大细菌基因组 0%-100% 全长呈现真实基因分布且避免黑边重叠成实心块。
        """
        safe_total = max(1.0, float(total_length))
        valid: List[Tuple[float, float, str, str, bool]] = []
        for feat in features:
            st = float(getattr(feat, "start", 0))
            en = float(getattr(feat, "end", 0))
            if en <= st:
                continue
            st_c = max(0.0, min(safe_total, st))
            en_c = max(st_c, min(safe_total, en))
            if en_c <= st_c:
                continue
            strand = str(getattr(feat, "strand", "+"))
            predicted = bool(getattr(feat, "predicted", False))
            if predicted:
                col = "#64748b" if strand != "-" else "#475569"
            else:
                cat = normalize_phrog_category(
                    str(getattr(feat, "category", "")),
                    "",
                    str(getattr(feat, "product", "")),
                    str(getattr(feat, "feature_type", "CDS")),
                )
                col = PHROG_CATEGORY_COLORS.get(cat, palette_fallback)
            valid.append((st_c, en_c, strand, col, predicted))

        if len(valid) <= _MAX_ARROW_ORFS:
            arrow_items: List[_OrfItem] = [
                {"start": st, "end": en, "strand": strand, "color": col, "predicted": pred}
                for st, en, strand, col, pred in valid
            ]
            return {"mode": "arrow", "items": arrow_items}

        # 高密度全长等宽桶聚合（与 SyntenyLinearCanvas.vue 保持一致）
        bin_bp = safe_total / float(_OVERVIEW_ORF_BINS)
        buckets: Dict[int, _OrfBucket] = {}
        for st, en, _strand, col, pred in valid:
            mid = (st + en) * 0.5
            b_idx = max(0, min(_OVERVIEW_ORF_BINS - 1, int(mid // bin_bp)))
            b = buckets.get(b_idx)
            if b is None:
                buckets[b_idx] = {
                    "start": st,
                    "end": en,
                    "color": col,
                    "has_annotated": not pred,
                }
            else:
                b["start"] = min(b["start"], st)
                b["end"] = max(b["end"], en)
                if not pred and not b["has_annotated"]:
                    b["color"] = col
                    b["has_annotated"] = True

        ordered: List[_OrfItem] = [
            {
                "start": buckets[k]["start"],
                "end": buckets[k]["end"],
                "color": buckets[k]["color"],
            }
            for k in sorted(buckets.keys())
        ]
        return {"mode": "bin", "items": ordered}

    @staticmethod
    def render(genomes: List[ParsedGenomeInput], out_dir: Path, req: SyntenyRenderRequest) -> List[Path]:
        if len(genomes) < 2:
            raise ValueError("共线性比较图至少需要 2 条含 CDS 注释的噬菌体基因组")

        apply_journal_rcparams()
        pal = get_journal_palette(req.palette)

        cached_ref_links: Dict[int, List[Tuple[int, int, float]]] = {}
        if req.track_order == "similarity" and len(genomes) > 2:
            orig_id_map = {id(g): idx for idx, g in enumerate(genomes)}
            ordered_genomes = SyntenyRibbonRenderer._order_annotated_genomes_by_similarity(
                genomes,
                req.min_identity,
                cached_ref_links=cached_ref_links,
            )
            first_other_orig_idx = orig_id_map.get(id(ordered_genomes[1]))
            first_pair_cached = cached_ref_links.get(first_other_orig_idx) if first_other_orig_idx is not None else None
            genomes = ordered_genomes
        else:
            first_pair_cached = None

        # 多核并发计算相邻基因组同源配对（保留 CPU 安全余量；首对命中复用参考预筛缓存）
        pairs = [(genomes[i], genomes[i + 1]) for i in range(len(genomes) - 1)]
        pending_pairs = pairs[1:] if first_pair_cached is not None else pairs
        workers = min(len(pending_pairs), max(1, get_safe_cpu_budget() // 2))
        if workers > 1 and len(pending_pairs) > 1:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                computed_links = list(ex.map(lambda ab: _compute_pair_homologs(ab[0], ab[1], req.min_identity), pending_pairs))
        else:
            computed_links = [_compute_pair_homologs(a, b, req.min_identity) for a, b in pending_pairs]
        pair_links = ([first_pair_cached] + computed_links) if first_pair_cached is not None else computed_links

        core_flags = _find_core_features(genomes, pair_links)
        max_len = max((g.length for g in genomes), default=1) or 1
        n_g = len(genomes)

        fig_h = max(4.8, 2.2 + n_g * 1.45)
        fig = plt.figure(figsize=(14.4, fig_h), dpi=req.dpi, facecolor="white")
        gs = fig.add_gridspec(2, 1, height_ratios=[max(3.4, n_g * 1.3), 0.72], hspace=0.08)
        ax = fig.add_subplot(gs[0, 0])
        ax_leg = fig.add_subplot(gs[1, 0])

        ax.set_xlim(-max_len * 0.16, max_len * 1.03)
        y_spacing = 1.65
        top_y = (n_g - 1) * y_spacing
        ax.set_ylim(-0.85, top_y + 1.05)
        ax.axis("off")

        # 1. 先绘制底层同源连接丝带
        for g_idx, links in enumerate(pair_links):
            y_top_row = (n_g - 1 - g_idx) * y_spacing
            y_bot_row = (n_g - 2 - g_idx) * y_spacing
            fa_list = genomes[g_idx].features
            fb_list = genomes[g_idx + 1].features

            for ia, ib, ident in links:
                fa = fa_list[ia]
                fb = fb_list[ib]
                shade = max(0.18, min(0.68, (ident - 25.0) / 110.0))
                if req.mode == "clinker":
                    y1 = y_top_row - 0.16
                    y2 = y_bot_row + 0.16
                    ymid = (y1 + y2) * 0.5
                    ax.add_patch(
                        SyntenyRibbonRenderer._build_ribbon_patch(
                            fa.start,
                            fa.end,
                            fb.start,
                            fb.end,
                            y1,
                            y2,
                            ribbon_style=req.ribbon_style,
                            inverted=(fa.strand != fb.strand),
                            facecolor="#334155" if req.palette == "monochrome" else "#475569",
                            alpha=shade * 0.72,
                            zorder=1,
                        )
                    )
                    if req.show_identity_labels:
                        draw_text(
                            ax,
                            (fa.start + fa.end + fb.start + fb.end) * 0.25,
                            ymid,
                            f"{ident:.0f}%",
                            fontsize=5.6,
                            ha="center",
                            va="center",
                            color="#0f172a",
                            zorder=4,
                        )
                else:
                    y1 = y_top_row - 0.20
                    y2 = y_bot_row + 0.16
                    ax.add_patch(
                        SyntenyRibbonRenderer._build_ribbon_patch(
                            fa.start,
                            fa.end,
                            fb.start,
                            fb.end,
                            y1,
                            y2,
                            ribbon_style=req.ribbon_style,
                            inverted=(fa.strand != fb.strand),
                            facecolor="#94a3b8",
                            alpha=shade * 0.50,
                            zorder=1,
                        )
                    )

        # 2. 绘制每条基因组的 CDS 箭头 + PHROGs 底条 + 差异基因高亮 + 防重叠标注
        acc_color_pool = pal.taxon_colors
        acc_idx = 0
        for g_idx, genome in enumerate(genomes):
            y_row = (n_g - 1 - g_idx) * y_spacing
            ax.plot([0, genome.length], [y_row, y_row], color="#475569", linewidth=0.95, zorder=2)

            label_txt = genome.name if len(genome.name) <= 28 else genome.name[:25] + "..."
            draw_text(ax, -max_len * 0.015, y_row + 0.02, label_txt, fontsize=8.0, fontweight="bold", ha="right", va="center", color="#0f172a")
            draw_text(ax, -max_len * 0.015, y_row - 0.22, f"{genome.length:,} bp", fontsize=6.5, ha="right", va="center", color="#64748b")

            key_anno: List[Tuple[float, str]] = []
            for f_idx, f in enumerate(genome.features):
                cat = normalize_phrog_category(f.category, f.function, f.product, f.feature_type)
                phrog_col = PHROG_CATEGORY_COLORS.get(cat, "#94a3b8")
                is_core = core_flags.get((g_idx, f_idx), False)

                if req.mode == "lovis4u":
                    if is_core:
                        arrow_col = "#cbd5e1"
                    elif cat in ("tail", "anti-defence", "lysis"):
                        arrow_col = phrog_col
                    else:
                        arrow_col = acc_color_pool[acc_idx % len(acc_color_pool)]
                        acc_idx += 1
                    # 底部 PHROGs 功能色条
                    ax.add_patch(Rectangle((f.start, y_row - 0.19), max(1.0, f.end - f.start), 0.065, facecolor=phrog_col, edgecolor="none", zorder=3))
                else:
                    arrow_col = phrog_col

                st, en = float(f.start), float(f.end)
                head = min((en - st) * 0.36, max_len * 0.008)
                h = 0.23
                if f.strand != "-":
                    pts = [(st, y_row - h * 0.5), (en - head, y_row - h * 0.5), (en, y_row), (en - head, y_row + h * 0.5), (st, y_row + h * 0.5)]
                else:
                    pts = [(en, y_row - h * 0.5), (st + head, y_row - h * 0.5), (st, y_row), (st + head, y_row + h * 0.5), (en, y_row + h * 0.5)]
                ax.add_patch(Polygon(pts, closed=True, facecolor=arrow_col, edgecolor="#334155", linewidth=0.45, zorder=3))

                low_p = (f.product or "").lower()
                if req.show_labels and not any(k in low_p for k in ("hypothetical", "uncharacterized")):
                    if not is_core or any(k in low_p for k in ("terminase", "capsid", "tail", "holin", "endolysin", "anti-def", "integrase")):
                        short = f.product if len(f.product) <= 26 else f.product[:23] + "..."
                        key_anno.append(((st + en) * 0.5, short))

            # 每条基因组上方两层阶梯标注关键基因
            if req.show_labels and key_anno:
                lane_x = [-1e9, -1e9]
                min_gap = max_len * 0.14
                for mx, txt in key_anno[:14]:
                    ln = 0 if (mx - lane_x[0] >= min_gap or lane_x[0] <= lane_x[1]) else 1
                    if mx - lane_x[ln] < min_gap:
                        continue
                    lane_x[ln] = mx
                    yt = y_row + 0.30 + ln * 0.24
                    ax.plot([mx, mx], [y_row + 0.12, yt - 0.03], color="#64748b", linewidth=0.45, zorder=4)
                    draw_text(ax, mx, yt, txt, fontsize=6.1, ha="center", va="bottom", color="#1e293b", zorder=5)

        # 3. 比例尺 + 图例
        sb_bp = 5000 if max_len <= 40000 else (10000 if max_len <= 100000 else 20000)
        ax.plot([0, sb_bp], [-0.52, -0.52], color="#0f172a", linewidth=1.2)
        ax.plot([0, 0], [-0.57, -0.47], color="#0f172a", linewidth=1.0)
        ax.plot([sb_bp, sb_bp], [-0.57, -0.47], color="#0f172a", linewidth=1.0)
        draw_text(ax, sb_bp * 0.5, -0.62, f"{sb_bp:,} bp", fontsize=7.2, ha="center", va="top", color="#334155")

        ax_leg.axis("off")
        handles = [Patch(facecolor=PHROG_CATEGORY_COLORS[k], edgecolor="none", label=lbl) for k, lbl in PHROG_LEGEND_ORDER]
        if req.mode == "lovis4u":
            handles.insert(0, Patch(facecolor="#cbd5e1", edgecolor="#334155", linewidth=0.5, label="Core conserved gene"))
        ax_leg.legend(handles=handles, loc="center", ncol=6, frameon=False, fontsize=7.0, columnspacing=1.0, handlelength=1.1)

        if req.title:
            fig.suptitle(req.title, fontsize=10.5, fontweight="bold", color="#0f172a", y=0.98)
        fig.subplots_adjust(left=0.02, right=0.98, top=0.92, bottom=0.03)
        return save_publication_figure(
            fig,
            out_dir=out_dir,
            prefix=f"synteny_{req.mode}",
            formats=req.formats,
            dpi=req.dpi,
        )

    @staticmethod
    def render_from_synteny_result(
        synteny_result: object,
        out_dir: Path,
        req: SyntenyRenderRequest,
    ) -> List[Path]:
        """
        基于共线性分析结果 (SyntenyResult) 渲染出版级全基因组核酸/混合共线性丝带图：
        - 正向共线性区块：蓝/青渐变丝带；反向倒位区块：红/橙交叉丝带；易位区块：紫/琥珀虚框
        - 清晰呈现多 Contig 边界与参考引导翻转标识
        - 当基因组含注释或原位预测 CDS 时，自动叠加基因箭头轨道
        """
        from ...analysis.synteny.types import SyntenyResult

        if not isinstance(synteny_result, SyntenyResult):
            raise ValueError("无效的共线性结果对象")
        tracks, _order_meta = SyntenyRibbonRenderer.resolve_synteny_result_track_order(
            synteny_result,
            track_order=req.track_order,
        )
        if len(tracks) < 2:
            raise ValueError("共线性比较图至少需要 2 条基因组")

        apply_journal_rcparams()
        pal = get_journal_palette(req.palette)
        n_g = len(tracks)
        max_len = max((g.total_length for g in tracks), default=1) or 1
        row_index = {g.genome_id: idx for idx, g in enumerate(tracks)}

        fig_h = max(4.8, 2.2 + n_g * 1.45)
        fig = plt.figure(figsize=(14.4, fig_h), dpi=req.dpi, facecolor="white")
        gs = fig.add_gridspec(2, 1, height_ratios=[max(3.4, n_g * 1.3), 0.72], hspace=0.08)
        ax = fig.add_subplot(gs[0, 0])
        ax_leg = fig.add_subplot(gs[1, 0])

        ax.set_xlim(-max_len * 0.17, max_len * 1.03)
        y_spacing = 1.65
        top_y = (n_g - 1) * y_spacing
        ax.set_ylim(-0.85, top_y + 1.05)
        ax.axis("off")

        fwd_col = "#334155" if req.palette == "monochrome" else "#2563eb"
        inv_col = "#64748b" if req.palette == "monochrome" else "#dc2626"
        tra_col = "#475569" if req.palette == "monochrome" else "#7c3aed"

        # 1. 绘制相邻轨道间的共线性丝带（支持正向、倒位交叉与易位高亮）
        for blk in synteny_result.blocks:
            idx_t = row_index.get(blk.target_genome_id)
            idx_q = row_index.get(blk.query_genome_id)
            if idx_t is None or idx_q is None or abs(idx_t - idx_q) != 1:
                continue
            top_idx, bot_idx = (idx_t, idx_q) if idx_t < idx_q else (idx_q, idx_t)
            if top_idx == idx_t:
                x_top_s, x_top_e = float(blk.t_start), float(blk.t_end)
                x_bot_s, x_bot_e = float(blk.q_start), float(blk.q_end)
            else:
                x_top_s, x_top_e = float(blk.q_start), float(blk.q_end)
                x_bot_s, x_bot_e = float(blk.t_start), float(blk.t_end)

            y_top = (n_g - 1 - top_idx) * y_spacing - 0.18
            y_bot = (n_g - 1 - bot_idx) * y_spacing + 0.18
            shade = max(0.18, min(0.72, (blk.identity - 40.0) / 75.0))
            if blk.event_type == "inversion":
                fill_col = inv_col
                is_inv = True
            elif blk.event_type == "translocation":
                fill_col = tra_col
                is_inv = False
            else:
                fill_col = fwd_col
                is_inv = False
            ax.add_patch(
                SyntenyRibbonRenderer._build_ribbon_patch(
                    x_top_s,
                    x_top_e,
                    x_bot_s,
                    x_bot_e,
                    y_top,
                    y_bot,
                    ribbon_style=req.ribbon_style,
                    inverted=is_inv,
                    facecolor=fill_col,
                    alpha=shade * 0.65,
                    zorder=1,
                )
            )

            if req.show_identity_labels and blk.length_bp >= max_len * 0.04:
                draw_text(
                    ax,
                    (x_top_s + x_top_e + x_bot_s + x_bot_e) * 0.25,
                    (y_top + y_bot) * 0.5,
                    f"{blk.identity:.0f}%",
                    fontsize=5.8,
                    ha="center",
                    va="center",
                    color="#0f172a",
                    zorder=4,
                )

        # 2. 绘制每条基因组的 Contig 骨架条、边界刻度与可选 CDS 基因箭头
        for g_idx, track in enumerate(tracks):
            y_row = (n_g - 1 - g_idx) * y_spacing
            label_txt = track.label if len(track.label) <= 28 else track.label[:25] + "..."
            draw_text(ax, -max_len * 0.015, y_row + 0.05, label_txt, fontsize=8.0, fontweight="bold", ha="right", va="center", color="#0f172a")
            sub_meta = f"{track.total_length:,} bp · {track.contig_count} contigs"
            draw_text(ax, -max_len * 0.015, y_row - 0.20, sub_meta, fontsize=6.4, ha="right", va="center", color="#64748b")

            for c_idx, ctg in enumerate(track.contigs):
                c_fill = "#e2e8f0" if c_idx % 2 == 0 else "#cbd5e1"
                if ctg.unplaced:
                    c_fill = "#fef3c7"
                elif ctg.flipped:
                    c_fill = "#fee2e2"
                ax.add_patch(
                    Rectangle(
                        (float(ctg.offset_start), y_row - 0.10),
                        max(1.0, float(ctg.length)),
                        0.20,
                        facecolor=c_fill,
                        edgecolor="#475569",
                        linewidth=0.55,
                        zorder=2,
                    )
                )
                if c_idx > 0:
                    ax.plot([ctg.offset_start, ctg.offset_start], [y_row - 0.15, y_row + 0.15], color="#334155", linewidth=0.75, zorder=3)

            if track.features:
                orf_layer = SyntenyRibbonRenderer._collect_track_orf_items(
                    track.features,
                    total_length=track.total_length,
                    palette_fallback=pal.taxon_colors[0],
                )
                orf_items = orf_layer["items"]
                if orf_layer["mode"] == "arrow":
                    h_arrow = 0.18
                    arrow_patches: List[Patch] = []
                    for item in orf_items:
                        st = float(item.get("start", 0.0))
                        en = float(item.get("end", 0.0))
                        head = min((en - st) * 0.35, max_len * 0.006)
                        if item.get("strand", "+") != "-":
                            pts = [
                                (st, y_row - h_arrow * 0.5),
                                (en - head, y_row - h_arrow * 0.5),
                                (en, y_row),
                                (en - head, y_row + h_arrow * 0.5),
                                (st, y_row + h_arrow * 0.5),
                            ]
                        else:
                            pts = [
                                (en, y_row - h_arrow * 0.5),
                                (st + head, y_row - h_arrow * 0.5),
                                (st, y_row),
                                (st + head, y_row + h_arrow * 0.5),
                                (en, y_row + h_arrow * 0.5),
                            ]
                        arrow_patches.append(Polygon(pts, closed=True, facecolor=str(item.get("color", "#64748b"))))
                    if arrow_patches:
                        ax.add_collection(
                            PatchCollection(
                                arrow_patches,
                                match_original=True,
                                edgecolors="#334155",
                                linewidths=0.28,
                                alpha=0.90,
                                zorder=3,
                            )
                        )
                else:
                    # 高密度全长桶：无黑边批量绘制，防止左边堆叠成死黑块
                    min_w = max_len / 750.0
                    bin_patches: List[Patch] = [
                        Rectangle(
                            (float(item.get("start", 0.0)), y_row - 0.075),
                            max(min_w, float(item.get("end", 0.0)) - float(item.get("start", 0.0))),
                            0.15,
                            facecolor=str(item.get("color", "#64748b")),
                        )
                        for item in orf_items
                    ]
                    if bin_patches:
                        ax.add_collection(
                            PatchCollection(
                                bin_patches,
                                match_original=True,
                                edgecolors="none",
                                alpha=0.80,
                                zorder=3,
                            )
                        )

        # 3. 比例尺与图例
        sb_bp = (
            5000 if max_len <= 40000
            else (10000 if max_len <= 120000 else (50000 if max_len <= 500000 else 250000))
        )
        ax.plot([0, sb_bp], [-0.52, -0.52], color="#0f172a", linewidth=1.2)
        ax.plot([0, 0], [-0.57, -0.47], color="#0f172a", linewidth=1.0)
        ax.plot([sb_bp, sb_bp], [-0.57, -0.47], color="#0f172a", linewidth=1.0)
        draw_text(ax, sb_bp * 0.5, -0.62, f"{sb_bp:,} bp", fontsize=7.2, ha="center", va="top", color="#334155")

        ax_leg.axis("off")
        handles = [
            Patch(facecolor=fwd_col, alpha=0.65, edgecolor="none", label="Collinear block (+)"),
            Patch(facecolor=inv_col, alpha=0.65, edgecolor="none", label="Inversion block (-)"),
            Patch(facecolor=tra_col, alpha=0.65, edgecolor="none", label="Translocation block"),
            Patch(facecolor="#fee2e2", edgecolor="#475569", linewidth=0.5, label="Auto-flipped contig"),
            Patch(facecolor="#fef3c7", edgecolor="#475569", linewidth=0.5, label="Unplaced contig"),
        ]
        ax_leg.legend(handles=handles, loc="center", ncol=5, frameon=False, fontsize=7.2, columnspacing=1.2)

        if req.title:
            fig.suptitle(req.title, fontsize=10.5, fontweight="bold", color="#0f172a", y=0.98)
        fig.subplots_adjust(left=0.02, right=0.98, top=0.92, bottom=0.03)
        return save_publication_figure(
            fig,
            out_dir=out_dir,
            prefix=f"synteny_{req.mode}",
            formats=req.formats,
            dpi=req.dpi,
        )
