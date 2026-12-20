# -*- coding: utf-8 -*-
"""
HostMatrixRenderer - 双进化树联动宿主裂解谱热图 & 对角化稀疏特异性矩阵渲染器。
借鉴文献：
- Quinones-Olvera et al., Nature Communications (2024) 10.1038/s41467-024-47416-z Fig. 4c（双树联动热图）
- DepoCatalog, Nature Communications (2026) 10.1038/s41467-026-73570-7 Fig. 2（对角化血清型×解聚酶/噬菌体稀疏矩阵）
"""
import logging
from pathlib import Path
from typing import Dict, List, Tuple

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.figure import Figure
from matplotlib.patches import Patch, Rectangle

from ..models import HostMatrixRenderRequest
from ..palette import (
    apply_journal_rcparams,
    draw_suptitle,
    draw_text,
    get_continuous_colormap,
    get_journal_palette,
    save_publication_figure,
)

logger = logging.getLogger(__name__)


def _try_import_scipy_hierarchy():
    try:
        from scipy.cluster.hierarchy import dendrogram, leaves_list, linkage
        return dendrogram, leaves_list, linkage
    except ImportError:
        logger.warning("未安装 scipy，HostMatrixRenderer 将降级跳过层次聚类与树状图绘制")
        return None, None, None

def _format_cell_value(value: float, *, compact: bool = False) -> str:
    """格式化单元格分值：整数去小数点，小数（如 EOP=0.05）保留有效数字避免被四舍五入为 0。"""
    if abs(value) < 1e-12:
        return "0"
    if abs(value - round(value)) < 1e-6:
        return f"{round(value):.0f}"
    if abs(value) >= 10:
        return f"{value:.0f}" if compact else f"{value:.1f}"
    if abs(value) >= 1:
        return f"{value:.1f}"
    return f"{value:.2g}"


def _compute_matrix_cell_metrics(
    fig_w: float,
    fig_h: float,
    mat_w_ratio: float,
    mat_h_ratio: float,
    nr: int,
    nc: int,
) -> Tuple[float, float, float]:
    """估算热图主网格单个格子的物理尺寸 (pt)、自适应标注字号与边线宽度。"""
    cell_w_pt = (fig_w * mat_w_ratio / max(1, nc)) * 72.0
    cell_h_pt = (fig_h * mat_h_ratio / max(1, nr)) * 72.0
    cell_pt = min(cell_w_pt, cell_h_pt)
    val_fsize = max(2.6, min(7.2, cell_pt * 0.44))
    edge_lw = max(0.25, min(0.9, cell_pt * 0.04))
    return cell_pt, val_fsize, edge_lw


def _draw_dual_tree_heatmap(
    row_labels: List[str],
    col_labels: List[str],
    mat: np.ndarray,
    req: HostMatrixRenderRequest,
) -> Figure:
    nr, nc = mat.shape
    pal = get_journal_palette(req.palette)
    cmap = get_continuous_colormap(req.palette, "host")

    dendrogram, leaves_list, linkage = _try_import_scipy_hierarchy()

    r_link = linkage(mat, method="average") if (linkage is not None and req.cluster_rows and nr >= 2) else None
    if r_link is not None and leaves_list is not None:
        r_ord = list(leaves_list(r_link))
        row_labels = [row_labels[i] for i in r_ord]
        mat = mat[r_ord, :]

    c_link = linkage(mat.T, method="average") if (linkage is not None and req.cluster_cols and nc >= 2) else None
    if c_link is not None and leaves_list is not None:
        c_ord = list(leaves_list(c_link))
        col_labels = [col_labels[i] for i in c_ord]
        mat = mat[:, c_ord]

    # 大矩阵随行列规模适度放大画布（对齐 VIRIDIC 自适应策略），保证 100+ 列时单元格仍可清晰标注分值
    max_w = 16.0 if nc <= 32 else min(34.0, 16.0 + (nc - 32) * 0.16)
    max_h = 14.0 if nr <= 28 else min(28.0, 14.0 + (nr - 28) * 0.22)
    fig_w = max(9.6, min(max_w, 4.2 + nc * 0.28))
    fig_h = max(7.2, min(max_h, 4.0 + nr * 0.32))
    fig = plt.figure(figsize=(fig_w, fig_h), dpi=req.dpi, facecolor="white")
    w_ratios = [1.2, 1.35, max(3.6, nc * 0.34)]
    h_ratios = [max(3.0, nr * 0.30), 0.95, 1.05]
    gs = fig.add_gridspec(
        3,
        3,
        width_ratios=w_ratios,
        height_ratios=h_ratios,
        wspace=0.04,
        hspace=0.04,
    )

    ax_rtree = fig.add_subplot(gs[0, 0])
    ax_rlbl = fig.add_subplot(gs[0, 1])
    ax_mat = fig.add_subplot(gs[0, 2])
    ax_corner1 = fig.add_subplot(gs[1, 0])
    ax_corner2 = fig.add_subplot(gs[1, 1])
    ax_clbl = fig.add_subplot(gs[1, 2])
    ax_corner3 = fig.add_subplot(gs[2, 0])
    ax_corner4 = fig.add_subplot(gs[2, 1])
    ax_ctree = fig.add_subplot(gs[2, 2])

    ax_corner1.axis("off")
    ax_corner2.axis("off")
    ax_corner3.axis("off")
    ax_corner4.axis("off")

    # 1. 左侧宿主树
    ax_rtree.axis("off")
    if r_link is not None and dendrogram is not None:
        dendrogram(r_link, orientation="left", ax=ax_rtree, no_labels=True, color_threshold=0.0, above_threshold_color=pal.backbone_color)
        ax_rtree.set_ylim(0, nr * 10)
        ax_rtree.invert_yaxis()
        for col_obj in ax_rtree.collections:
            col_obj.set_linewidth(1.0)

    # 2. 行名（菌株）
    ax_rlbl.set_xlim(0, 1)
    ax_rlbl.set_ylim(-0.5, nr - 0.5)
    ax_rlbl.invert_yaxis()
    ax_rlbl.axis("off")
    mat_w_ratio = 0.92 * (w_ratios[2] / sum(w_ratios))
    mat_h_ratio = 0.84 * (h_ratios[0] / sum(h_ratios))
    cell_pt, val_fsize, edge_lw = _compute_matrix_cell_metrics(fig_w, fig_h, mat_w_ratio, mat_h_ratio, nr, nc)
    rf = max(3.6, min(8.6, ((fig_h * mat_h_ratio) / max(1, nr)) * 72.0 * 0.58))
    for i, lbl in enumerate(row_labels):
        draw_text(ax_rlbl, 0.94, i, lbl, fontsize=rf, fontstyle="italic", ha="right", va="center", color="#0f172a")
        ax_rlbl.plot([0.96, 1.0], [i, i], color="#cbd5e1", linewidth=0.5, linestyle=":")

    # 3. 主连续热图
    vmax = float(np.max(mat)) if float(np.max(mat)) > 0 else 100.0
    vmin = float(np.min(mat))
    span = max(1e-6, vmax - vmin)
    ax_mat.set_xlim(0, nc)
    ax_mat.set_ylim(nr, 0)
    ax_mat.axis("off")
    show_nums = req.show_values and cell_pt >= 4.5
    compact_nums = cell_pt < 10.0
    for i in range(nr):
        for j in range(nc):
            v = float(mat[i, j])
            norm = float(np.clip((v - vmin) / span, 0.0, 1.0))
            rgba = cmap(norm)
            ax_mat.add_patch(Rectangle((j, i), 1.0, 1.0, facecolor=rgba, edgecolor="#ffffff", linewidth=edge_lw))
            if show_nums and (not req.hide_zero_values or abs(v) > 1e-12):
                t_col = "#ffffff" if norm >= 0.52 else "#0f172a"
                draw_text(
                    ax_mat,
                    j + 0.5,
                    i + 0.5,
                    _format_cell_value(v, compact=compact_nums),
                    fontsize=val_fsize,
                    ha="center",
                    va="center",
                    color=t_col,
                )

    # 4. 列名独立空白带（位于热图与底部噬菌体树之间，彻底零碰撞）
    ax_clbl.set_xlim(0, nc)
    ax_clbl.set_ylim(0, 1)
    ax_clbl.axis("off")
    cf = max(3.2, min(8.2, ((fig_w * mat_w_ratio) / max(1, nc)) * 72.0 * 0.58))
    for j, clbl in enumerate(col_labels):
        ax_clbl.plot([j + 0.5, j + 0.5], [0.95, 1.0], color="#cbd5e1", linewidth=0.5, linestyle=":")
        draw_text(ax_clbl, j + 0.5, 0.90, clbl, fontsize=cf, rotation=90, ha="center", va="top", color="#0f172a", fontweight="bold")
        ax_clbl.plot([j + 0.5, j + 0.5], [0.0, 0.06], color="#cbd5e1", linewidth=0.5, linestyle=":")

    # 5. 底部噬菌体聚类树（完整保留 scipy bottom 反转方向）
    ax_ctree.axis("off")
    if c_link is not None and dendrogram is not None:
        dendrogram(c_link, orientation="bottom", ax=ax_ctree, no_labels=True, color_threshold=0.0, above_threshold_color=pal.backbone_color)
        ax_ctree.set_xlim(0, nc * 10)
        for col_obj in ax_ctree.collections:
            col_obj.set_linewidth(1.0)

    # 6. 左下独立渐变 Colorbar（垂直分离于底部聚类树，避免大矩阵下被压缩为点状或文字溢出）
    cbar_w = min(0.24, max(0.11, 3.2 / fig_w))
    cbar_h = min(0.055, max(0.036, 0.9 / fig_h))
    cbar_fs = max(7.2, min(14.0, fig_w * 0.42))
    ax_cbar = fig.add_axes((0.035, 0.015, cbar_w, cbar_h))
    ax_cbar.axis("off")
    ax_cbar.set_xlim(0, 1)
    ax_cbar.set_ylim(0, 1)
    draw_text(ax_cbar, 0.0, 0.72, "Inhibition / Activity Score", fontsize=cbar_fs, fontweight="bold", ha="left", va="bottom", color="#0f172a")
    for k in range(36):
        ax_cbar.add_patch(Rectangle(((k / 36) * 0.92, 0.36), 0.92 / 35, 0.24, facecolor=cmap((k + 0.5) / 36), edgecolor="none"))
    ax_cbar.add_patch(Rectangle((0.0, 0.36), 0.92, 0.24, facecolor="none", edgecolor="#64748b", linewidth=0.6))
    draw_text(ax_cbar, 0.0, 0.26, _format_cell_value(vmin), fontsize=cbar_fs * 0.88, ha="left", va="top", color="#334155")
    draw_text(ax_cbar, 0.92, 0.26, _format_cell_value(vmax), fontsize=cbar_fs * 0.88, ha="right", va="top", color="#334155")

    if req.title:
        title_fs = max(11.0, min(28.0, fig_w * 0.85))
        draw_suptitle(fig, req.title, fontsize=title_fs, fontweight="bold", color="#0f172a", y=0.985)
    fig.subplots_adjust(left=0.04, right=0.98, top=0.945, bottom=0.085)
    return fig


def _draw_sparse_specificity(
    row_labels: List[str],
    col_labels: List[str],
    mat: np.ndarray,
    col_groups: List[str],
    req: HostMatrixRenderRequest,
) -> Figure:
    nr, nc = mat.shape
    pal = get_journal_palette(req.palette)

    # 计算每列的非零质心行并按对角线阶梯重排
    centroids: List[Tuple[float, int]] = []
    for j in range(nc):
        nz = np.where(mat[:, j] > 0)[0]
        cent = float(np.mean(nz)) if len(nz) else float(nr + j)
        centroids.append((cent, j))
    col_ord = [j for _, j in sorted(centroids, key=lambda x: x[0])]
    col_labels = [col_labels[j] for j in col_ord]
    col_groups = [col_groups[j] for j in col_ord]
    mat = mat[:, col_ord]

    uniq_groups = list(dict.fromkeys(g for g in col_groups if g))
    grp_colors: Dict[str, str] = {
        g: pal.taxon_colors[i % len(pal.taxon_colors)] for i, g in enumerate(uniq_groups)
    }

    max_w = 16.0 if nc <= 32 else min(34.0, 16.0 + (nc - 32) * 0.16)
    max_h = 12.5 if nr <= 28 else min(26.0, 12.5 + (nr - 28) * 0.22)
    fig_w = max(9.6, min(max_w, 3.6 + nc * 0.28))
    fig_h = max(5.6, min(max_h, 2.4 + nr * 0.28))
    fig = plt.figure(figsize=(fig_w, fig_h), dpi=req.dpi, facecolor="white")
    w_ratios = [4.2, 1.15]
    gs = fig.add_gridspec(1, 2, width_ratios=w_ratios, wspace=0.04)
    ax = fig.add_subplot(gs[0, 0])
    ax_leg = fig.add_subplot(gs[0, 1])

    mat_w_ratio = 0.82 * (w_ratios[0] / sum(w_ratios))
    mat_h_ratio = 0.72
    cell_pt, val_fsize, edge_lw = _compute_matrix_cell_metrics(fig_w, fig_h, mat_w_ratio, mat_h_ratio, nr, nc)
    show_nums = req.show_values and cell_pt >= 4.5
    compact_nums = cell_pt < 10.0

    ax.set_xlim(0, nc)
    ax.set_ylim(nr, 0)
    for i in range(nr):
        for j in range(nc):
            v = float(mat[i, j])
            grp = col_groups[j]
            if v > 0:
                fc = grp_colors.get(grp, pal.taxon_colors[0])
                alpha = 1.0 if v >= 1 else 0.7
            else:
                fc = "#f8fafc"
                alpha = 1.0
            ax.add_patch(Rectangle((j, i), 1.0, 1.0, facecolor=fc, alpha=alpha, edgecolor="#e2e8f0", linewidth=edge_lw))
            if show_nums and v > 0:
                draw_text(
                    ax,
                    j + 0.5,
                    i + 0.5,
                    _format_cell_value(v, compact=compact_nums),
                    fontsize=val_fsize,
                    ha="center",
                    va="center",
                    color="#ffffff",
                )

    ax.set_yticks(np.arange(nr) + 0.5)
    ax.set_yticklabels(row_labels, fontsize=max(3.6, min(8.2, ((fig_h * mat_h_ratio) / max(1, nr)) * 72.0 * 0.58)), color="#0f172a")
    ax.set_xticks(np.arange(nc) + 0.5)
    ax.set_xticklabels(col_labels, rotation=90, fontsize=max(3.2, min(8.0, ((fig_w * mat_w_ratio) / max(1, nc)) * 72.0 * 0.58)), color="#0f172a")
    ax.tick_params(length=0)
    for sp in ax.spines.values():
        sp.set_edgecolor("#cbd5e1")
        sp.set_linewidth(0.7)

    ax_leg.axis("off")
    handles = [Patch(facecolor=grp_colors[g], edgecolor="none", label=g) for g in uniq_groups]
    if not handles:
        handles = [Patch(facecolor=pal.taxon_colors[0], edgecolor="none", label="Active Lysis / Activity")]
    handles.append(Patch(facecolor="#f8fafc", edgecolor="#cbd5e1", label="No activity / Negative"))
    ax_leg.legend(handles=handles, loc="upper left", frameon=False, fontsize=7.8, title="Morphotype / Group", title_fontsize=8.4)

    if req.title:
        draw_suptitle(fig, req.title, fontsize=10.5, fontweight="bold", color="#0f172a", y=0.975)
    fig.subplots_adjust(left=0.14, right=0.98, top=0.91, bottom=0.18)
    return fig


class HostMatrixRenderer:
    """双树联动宿主裂解谱热图 & 对角化稀疏特异性矩阵渲染入口。"""

    @staticmethod
    def render(out_dir: Path, req: HostMatrixRenderRequest) -> List[Path]:
        apply_journal_rcparams()
        nr = len(req.row_labels)
        nc = len(req.col_labels)
        if nr == 0 or nc == 0:
            raise ValueError("宿主/特异性矩阵行列不能为空")
        mat = np.array(req.values, dtype=float)
        if mat.shape != (nr, nc):
            raise ValueError(f"矩阵维度应为 ({nr}, {nc})，当前为 {mat.shape}")

        col_groups = list(req.col_groups) if len(req.col_groups) == nc else ["Phage / Enzyme"] * nc
        if req.mode == "sparse_specificity":
            fig = _draw_sparse_specificity(list(req.row_labels), list(req.col_labels), mat, col_groups, req)
        else:
            fig = _draw_dual_tree_heatmap(list(req.row_labels), list(req.col_labels), mat, req)

        return save_publication_figure(
            fig,
            out_dir=out_dir,
            prefix=f"host_matrix_{req.mode}",
            formats=req.formats,
            dpi=req.dpi,
        )
