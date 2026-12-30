# -*- coding: utf-8 -*-
"""
GeneAbundanceRenderer - 出版级分面水平条形图渲染器（基因类别丰度 / GO 分布 / 多样本功能基因对比）。
版式参考经典 ggplot2 facet_grid(Group ~ Metric, scales="free") 出版风格：
- 顶部浅灰分面列标题栏（支持双指标或多样本分栏）
- 右侧顺时针 90° 竖排浅灰分组栏（按大类色系区分条形颜色）
- 左侧条目名左对齐并支持关键功能条目标红高亮
- 柱端精确数值标注 + 自适应右边界留白，底部按独立或共享尺度输出刻度与 X 轴总标题
"""
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.ticker import MaxNLocator

from ..models import GeneAbundanceRenderRequest, GeneAbundanceRow
from ..palette import (
    apply_journal_rcparams,
    draw_suptitle,
    draw_text,
    save_publication_figure,
)

# 按期刊色板映射行分组条形配色：nature 默认对齐经典 GO/功能基因三原色（珊瑚红 / 黄绿 / 钢蓝）
_GROUP_PALETTE_COLORS: Dict[str, Tuple[str, ...]] = {
    "nature": (
        "#ff5252",
        "#8ec41c",
        "#297eb8",
        "#f58518",
        "#9467bd",
        "#17becf",
        "#b07aa1",
        "#64748b",
    ),
    "lancet": (
        "#ed0000",
        "#00468b",
        "#42b540",
        "#0099b4",
        "#925e9f",
        "#fdaf91",
        "#ad002a",
        "#64748b",
    ),
    "okabe_ito": (
        "#d55e00",
        "#009e73",
        "#0072b2",
        "#e69f00",
        "#cc79a7",
        "#56b4e9",
        "#b59f00",
        "#475569",
    ),
    "monochrome": (
        "#1e293b",
        "#475569",
        "#64748b",
        "#94a3b8",
        "#334155",
        "#0f172a",
        "#7c8798",
        "#52525b",
    ),
}

_STRIP_BG = "#d9d9d9"
_STRIP_TEXT = "#111827"
_HIGHLIGHT_COLOR = "#dc2626"
_NORMAL_TEXT = "#111827"


def _format_bar_value(value: float) -> str:
    if abs(value) < 1e-9:
        return "0"
    if abs(value - round(value)) < 1e-6:
        return f"{round(value):.0f}"
    if abs(value) >= 100:
        return f"{value:.0f}"
    if abs(value) >= 10:
        return f"{value:.1f}"
    return f"{value:.2g}"


def _estimate_visual_width(text: str) -> float:
    """估算中英文混排字符串的视觉宽度（以英文字符为单位，CJK 字符按 1.75 倍计）。"""
    width = 0.0
    for ch in text:
        width += 1.75 if ord(ch) > 127 else 1.0
    return width


def _is_highlighted_term(term: str, highlight_terms: Sequence[str]) -> bool:
    if not highlight_terms:
        return False
    low = term.strip().lower()
    for raw_hl in highlight_terms:
        token = raw_hl.strip().lower()
        if not token:
            continue
        if low == token or token in low:
            return True
    return False


def _prepare_grouped_rows(
    req: GeneAbundanceRenderRequest,
) -> Tuple[List[str], List[Tuple[str, List[GeneAbundanceRow]]]]:
    if not req.rows:
        raise ValueError("缺少可绘制的基因丰度数据行")

    max_len = max((len(r.values) for r in req.rows), default=0)
    col_count = max(len(req.column_names), max_len)
    if col_count <= 0:
        raise ValueError("基因丰度数据至少需要 1 个数值列")

    col_names = list(req.column_names[:col_count])
    while len(col_names) < col_count:
        col_names.append(f"Metric {len(col_names) + 1}")

    grouped: "OrderedDict[str, List[GeneAbundanceRow]]" = OrderedDict()
    for gname in req.group_order:
        if gname.strip():
            grouped.setdefault(gname.strip(), [])

    for row in req.rows:
        vals = [max(0.0, float(v)) for v in row.values[:col_count]]
        while len(vals) < col_count:
            vals.append(0.0)
        if req.hide_zero_rows and all(v <= 0.0 for v in vals):
            continue
        grp = row.group.strip()
        grouped.setdefault(grp, []).append(
            GeneAbundanceRow(group=grp, term=row.term.strip() or "Unnamed", values=vals)
        )

    result_groups: List[Tuple[str, List[GeneAbundanceRow]]] = []
    for grp, items in grouped.items():
        if not items:
            continue
        if req.sort_mode == "primary_desc":
            items = sorted(items, key=lambda r: (r.values[0], sum(r.values)), reverse=True)
        elif req.sort_mode == "total_desc":
            items = sorted(items, key=lambda r: (sum(r.values), r.values[0]), reverse=True)
        items = items[: req.max_items_per_group]
        result_groups.append((grp, items))

    if not result_groups:
        raise ValueError("过滤后没有剩余的非零基因丰度数据，请关闭「隐藏全零行」或检查输入数据")
    return col_names, result_groups


def _compute_column_limits(
    groups: List[Tuple[str, List[GeneAbundanceRow]]],
    col_count: int,
    x_scale_mode: str,
) -> Tuple[List[float], List[bool]]:
    col_max = [0.0] * col_count
    col_is_int = [True] * col_count
    for _, items in groups:
        for row in items:
            for c_idx in range(col_count):
                val = row.values[c_idx]
                if val > col_max[c_idx]:
                    col_max[c_idx] = val
                if abs(val - round(val)) > 1e-6:
                    col_is_int[c_idx] = False

    if x_scale_mode == "shared":
        shared_max = max(col_max) if col_max else 1.0
        col_max = [shared_max] * col_count
        all_int = all(col_is_int)
        col_is_int = [all_int] * col_count

    col_xlims: List[float] = []
    for mv in col_max:
        if mv <= 0.0:
            col_xlims.append(1.0)
        else:
            # 柱端数字最大字符宽度自适应预留右侧空间，避免数值紧贴或溢出右侧灰条
            max_str_len = len(_format_bar_value(mv))
            pad_ratio = 1.14 + min(0.18, max_str_len * 0.025)
            col_xlims.append(mv * pad_ratio)
    return col_xlims, col_is_int


def _resolve_group_color(palette: str, group_idx: int) -> str:
    colors = _GROUP_PALETTE_COLORS.get((palette or "nature").strip().lower(), _GROUP_PALETTE_COLORS["nature"])
    return colors[group_idx % len(colors)]


def _wrap_strip_label(label: str, avail_pt: float, base_fontsize: float) -> Tuple[str, float, int]:
    """
    按竖排灰条可用物理高度 (pt) 自动折行并自适应缩窄字号，彻底杜绝短分组长标题上下溢出或撞车。
    返回 (处理后的标签文本, 实际字号, 行数)。
    """
    text = " ".join(label.strip().split())
    if not text:
        return "", base_fontsize, 1
    char_w_factor = 0.56  # 粗体单字符宽度相对字号的比例估算
    single_w = _estimate_visual_width(text) * base_fontsize * char_w_factor
    if single_w <= avail_pt:
        return text, base_fontsize, 1

    # 优先在空格处尽量均衡折为 2 行（若仍长则尝试 3 行）
    words = text.split(" ")
    best_text = text
    best_lines = 1
    if len(words) >= 2:
        for target_lines in (2, 3):
            if len(words) < target_lines:
                continue
            lines_acc: List[str] = []
            max_line_chars = max(1.0, _estimate_visual_width(text) / target_lines)
            cur = words[0]
            for w in words[1:]:
                cand = f"{cur} {w}"
                if _estimate_visual_width(cand) <= max_line_chars * 1.18 or len(lines_acc) >= target_lines - 1:
                    cur = cand
                else:
                    lines_acc.append(cur)
                    cur = w
            lines_acc.append(cur)
            longest_w = max(_estimate_visual_width(ln) for ln in lines_acc) * base_fontsize * char_w_factor
            best_text = "\n".join(lines_acc)
            best_lines = len(lines_acc)
            if longest_w <= avail_pt:
                return best_text, base_fontsize, best_lines

    longest_vis = max((_estimate_visual_width(ln) for ln in best_text.splitlines()), default=1.0)
    fit_fsize = avail_pt / max(1.0, longest_vis * char_w_factor)
    final_fsize = max(5.8, min(base_fontsize, fit_fsize))
    return best_text, final_fsize, best_lines


def _draw_strip_box(
    ax: Axes,
    label: str,
    *,
    vertical: bool = False,
    fontsize: float = 9.5,
) -> None:
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")
    ax.add_patch(Rectangle((0.0, 0.0), 1.0, 1.0, facecolor=_STRIP_BG, edgecolor="none"))
    if vertical:
        draw_text(
            ax,
            0.5,
            0.5,
            label,
            fontsize=fontsize,
            fontweight="bold",
            color=_STRIP_TEXT,
            ha="center",
            va="center",
            rotation=270,
            linespacing=1.08,
            clip_on=True,
        )
    else:
        draw_text(
            ax,
            0.5,
            0.5,
            label,
            fontsize=fontsize,
            fontweight="bold",
            color=_STRIP_TEXT,
            ha="center",
            va="center",
            clip_on=True,
        )


def _draw_label_axis(
    ax: Axes,
    items: List[GeneAbundanceRow],
    highlight_terms: Sequence[str],
    fontsize: float,
) -> None:
    n = len(items)
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(-0.55, n - 0.45)
    ax.invert_yaxis()
    ax.axis("off")
    for idx, row in enumerate(items):
        is_hl = _is_highlighted_term(row.term, highlight_terms)
        color = _HIGHLIGHT_COLOR if is_hl else _NORMAL_TEXT
        draw_text(
            ax,
            0.0,
            float(idx),
            row.term,
            fontsize=fontsize,
            fontweight="bold",
            color=color,
            ha="left",
            va="center",
        )
        # 对齐示例图 2 左侧条目标签末端的精致圆点刻度提示
        ax.plot(0.985, float(idx), marker="s", markersize=1.6, color="#1f2937", clip_on=False)


def _draw_bar_panel(
    ax: Axes,
    items: List[GeneAbundanceRow],
    col_idx: int,
    bar_color: str,
    xlim_hi: float,
    is_int_col: bool,
    is_bottom_group: bool,
    show_values: bool,
    val_fontsize: float,
) -> None:
    n = len(items)
    y_pos = list(range(n))
    vals = [r.values[col_idx] for r in items]

    ax.barh(
        y_pos,
        vals,
        height=0.76,
        color=bar_color,
        edgecolor="none",
        align="center",
    )
    ax.set_xlim(0.0, xlim_hi)
    ax.set_ylim(-0.55, n - 0.45)
    ax.invert_yaxis()
    ax.set_facecolor("white")

    for spine_name in ("top", "right", "left"):
        ax.spines[spine_name].set_visible(False)

    ax.yaxis.set_visible(False)
    if is_bottom_group:
        ax.spines["bottom"].set_visible(True)
        ax.spines["bottom"].set_color("#94a3b8")
        ax.spines["bottom"].set_linewidth(0.6)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=is_int_col))
        ax.tick_params(
            axis="x",
            which="both",
            bottom=True,
            top=False,
            labelbottom=True,
            labelsize=max(7.2, val_fontsize - 0.4),
            colors="#111827",
            length=2.8,
            width=0.75,
            pad=3,
        )
        for lbl in ax.get_xticklabels():
            lbl.set_fontweight("bold")
    else:
        ax.spines["bottom"].set_visible(False)
        ax.tick_params(axis="x", which="both", bottom=False, top=False, labelbottom=False)

    if show_values:
        offset = xlim_hi * 0.016
        for idx, val in enumerate(vals):
            txt = _format_bar_value(val)
            draw_text(
                ax,
                val + offset,
                float(idx),
                txt,
                fontsize=val_fontsize,
                fontweight="bold",
                color=_NORMAL_TEXT,
                ha="left",
                va="center",
            )


def _build_gene_abundance_figure(req: GeneAbundanceRenderRequest) -> Figure:
    apply_journal_rcparams()
    col_names, groups = _prepare_grouped_rows(req)
    n_cols = len(col_names)
    n_groups = len(groups)
    total_rows = sum(len(items) for _, items in groups)
    has_row_strips = bool(req.show_row_strips and any(g_name for g_name, _ in groups))

    col_xlims, col_is_int = _compute_column_limits(groups, n_cols, req.x_scale_mode)

    max_term_w = max(
        (_estimate_visual_width(r.term) for _, items in groups for r in items),
        default=16.0,
    )
    row_h_in = 0.28 if total_rows <= 14 else (0.235 if total_rows <= 34 else max(0.165, 8.2 / total_rows))
    header_in = 0.34
    gap_in = 0.14 * max(0, n_groups - 1)
    body_in = max(2.6, total_rows * row_h_in + gap_in)
    top_pad_in = 0.56 if req.title.strip() else 0.16
    bottom_pad_in = 0.72 if req.x_label.strip() else 0.40
    fig_h = max(4.6, min(20.0, body_in + header_in + top_pad_in + bottom_pad_in))

    # 预先按每组真实物理高度折行右侧竖排标题，使右侧灰条宽度随最大行数自适应扩展
    base_strip_fsize = max(7.5, min(9.5, 9.2 - max(0, n_groups - 4) * 0.25))
    body_usable_in = max(1.8, body_in - gap_in)
    wrapped_strips: List[Tuple[str, float, int]] = []
    max_strip_lines = 1
    for grp_name, items in groups:
        if has_row_strips and grp_name:
            grp_h_in = body_usable_in * (len(items) / max(1, total_rows))
            avail_pt = max(24.0, grp_h_in * 72.0 * 0.90)
            w_lbl, w_fs, w_lines = _wrap_strip_label(grp_name, avail_pt, base_strip_fsize)
            wrapped_strips.append((w_lbl, w_fs, w_lines))
            max_strip_lines = max(max_strip_lines, w_lines)
        else:
            wrapped_strips.append(("", base_strip_fsize, 1))

    label_in = max(2.2, min(4.6, 0.45 + max_term_w * 0.088))
    bar_col_in = max(2.15, min(3.7, 7.6 / max(1, n_cols)))
    strip_in = (0.34 + (max_strip_lines - 1) * 0.17) if has_row_strips else 0.0
    fig_w = max(8.2, min(22.0, label_in + bar_col_in * n_cols + strip_in + 0.55))

    fig = plt.figure(figsize=(fig_w, fig_h), dpi=req.dpi, facecolor="white")

    # 按物理英寸换算顶部/底部版心，确保紧凑图与长图的标题/底轴间距恒定且不碰撞
    top_margin = max(0.80, min(0.975, 1.0 - top_pad_in / fig_h))
    bottom_margin = max(0.055, min(0.22, bottom_pad_in / fig_h))
    outer = fig.add_gridspec(
        2,
        1,
        height_ratios=[header_in, body_in],
        hspace=0.025,
        left=0.03,
        right=0.985,
        top=top_margin,
        bottom=bottom_margin,
    )

    width_ratios: List[float] = [label_in] + [bar_col_in] * n_cols
    if has_row_strips:
        width_ratios.append(strip_in)
    total_grid_cols = len(width_ratios)
    wspace = 0.05 if n_cols <= 4 else 0.035

    gs_head = outer[0].subgridspec(1, total_grid_cols, width_ratios=width_ratios, wspace=wspace)
    ax_head_blank = fig.add_subplot(gs_head[0, 0])
    ax_head_blank.axis("off")

    head_fsize = max(8.2, min(10.5, 10.2 - max(0, n_cols - 3) * 0.35))
    for c_idx, cname in enumerate(col_names):
        ax_col_head = fig.add_subplot(gs_head[0, c_idx + 1])
        _draw_strip_box(ax_col_head, cname, vertical=False, fontsize=head_fsize)

    if has_row_strips:
        ax_head_corner = fig.add_subplot(gs_head[0, total_grid_cols - 1])
        ax_head_corner.axis("off")

    height_ratios = [float(len(items)) for _, items in groups]
    body_hspace = 0.11 if n_groups > 1 else 0.02
    gs_body = outer[1].subgridspec(
        n_groups,
        total_grid_cols,
        height_ratios=height_ratios,
        width_ratios=width_ratios,
        wspace=wspace,
        hspace=body_hspace,
    )

    label_fsize = max(7.4, min(9.6, row_h_in * 36.0))
    val_fsize = max(7.2, min(9.2, row_h_in * 34.0))

    for g_idx, (grp_name, items) in enumerate(groups):
        bar_color = _resolve_group_color(req.palette, g_idx)
        ax_lbl = fig.add_subplot(gs_body[g_idx, 0])
        _draw_label_axis(ax_lbl, items, req.highlight_terms, label_fsize)

        is_bottom = g_idx == n_groups - 1
        for c_idx in range(n_cols):
            ax_bar = fig.add_subplot(gs_body[g_idx, c_idx + 1])
            _draw_bar_panel(
                ax=ax_bar,
                items=items,
                col_idx=c_idx,
                bar_color=bar_color,
                xlim_hi=col_xlims[c_idx],
                is_int_col=col_is_int[c_idx],
                is_bottom_group=is_bottom,
                show_values=req.show_values,
                val_fontsize=val_fsize,
            )

        if has_row_strips:
            ax_strip = fig.add_subplot(gs_body[g_idx, total_grid_cols - 1])
            w_lbl, w_fs, _ = wrapped_strips[g_idx]
            if grp_name and w_lbl:
                _draw_strip_box(ax_strip, w_lbl, vertical=True, fontsize=w_fs)
            else:
                ax_strip.axis("off")

    if req.title.strip():
        title_fsize = max(10.5, min(14.0, fig_w * 1.05))
        data_center_x = 0.03 + 0.955 * ((label_in + 0.5 * bar_col_in * n_cols) / sum(width_ratios))
        title_y = min(0.985, 1.0 - (top_pad_in * 0.36) / fig_h)
        draw_suptitle(
            fig,
            req.title.strip(),
            x=min(0.62, max(0.50, data_center_x)),
            y=title_y,
            fontsize=title_fsize,
            fontweight="bold",
            color=_NORMAL_TEXT,
        )

    if req.x_label.strip():
        data_center_x = 0.03 + 0.955 * ((label_in + 0.5 * bar_col_in * n_cols) / sum(width_ratios))
        xlabel_y = max(0.012, (bottom_pad_in * 0.22) / fig_h)
        fig.text(
            data_center_x,
            xlabel_y,
            req.x_label.strip(),
            ha="center",
            va="bottom",
            fontsize=max(8.8, min(10.6, val_fsize + 0.8)),
            fontweight="bold",
            color=_NORMAL_TEXT,
        )

    return fig


class GeneAbundanceRenderer:
    @staticmethod
    def render(out_dir: Path, req: GeneAbundanceRenderRequest) -> List[Path]:
        fig = _build_gene_abundance_figure(req)
        return save_publication_figure(
            fig,
            out_dir=out_dir,
            prefix="gene_abundance",
            formats=req.formats,
            dpi=req.dpi,
        )
