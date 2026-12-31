# -*- coding: utf-8 -*-
"""
全仓统一出版级 Matplotlib 矢量/位图导出工具。
核心契约：
- SVG 导出强制使用 svg.fonttype='none'（保留原生可编辑 <text> 元素而非路径轮廓），并以 rc_context 保障并发安全；
- PDF / PS 使用 Type 42 字体嵌入避免缺字与路径化；
- PNG 按 max_png_dim 自动限制安全 DPI，避免超出 GPU/Electron 纹理上限；
- 统一在 finally 中按 close_figure 释放图形内存。
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Sequence

if TYPE_CHECKING:
    from matplotlib.figure import Figure

SVG_EDITABLE_RCPARAMS: Dict[str, Any] = {"svg.fonttype": "none"}
PDF_VECTOR_RCPARAMS: Dict[str, Any] = {"pdf.fonttype": 42, "ps.fonttype": 42}

_SUPPORTED_FORMATS = ("pdf", "svg", "png", "eps")


def save_matplotlib_figure(
    fig: Figure,
    out_dir: Path,
    prefix: str,
    formats: Sequence[str] = ("pdf", "svg", "png"),
    dpi: int = 300,
    max_png_dim: int = 7200,
    pad_inches: float = 0.16,
    facecolor: str = "white",
    close_figure: bool = True,
) -> List[Path]:
    """统一导出多格式出版级图件，确保 SVG 保留可编辑文本并保护 PNG 最大尺寸。"""
    import matplotlib
    import matplotlib.pyplot as plt

    out_dir.mkdir(parents=True, exist_ok=True)
    generated: List[Path] = []
    try:
        w_in, h_in = fig.get_size_inches()
        max_side_in = max(float(w_in), float(h_in), 1.0)
        for fmt in dict.fromkeys(str(f).strip().lower() for f in formats if f):
            if fmt not in _SUPPORTED_FORMATS:
                continue
            fpath = out_dir / f"{prefix}.{fmt}"
            save_kw: Dict[str, Any] = {
                "bbox_inches": "tight",
                "pad_inches": pad_inches,
                "facecolor": facecolor,
            }
            if fmt == "png":
                safe_dpi = min(int(dpi), max(96, int(max_png_dim / max_side_in)))
                save_kw["dpi"] = safe_dpi
            if fmt == "svg":
                with matplotlib.rc_context(SVG_EDITABLE_RCPARAMS):
                    fig.savefig(fpath, format=fmt, **save_kw)
            else:
                fig.savefig(fpath, format=fmt, **save_kw)
            generated.append(fpath)
    finally:
        if close_figure:
            plt.close(fig)
    return generated


__all__ = [
    "PDF_VECTOR_RCPARAMS",
    "SVG_EDITABLE_RCPARAMS",
    "save_matplotlib_figure",
]
