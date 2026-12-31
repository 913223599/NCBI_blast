# -*- coding: utf-8 -*-
"""全仓公共矢量图导出工具 src/utils/figure_export.py 的单元测试与静态防回流守卫。"""
from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.offline

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_save_matplotlib_figure_preserves_editable_svg_text(tmp_path: Path) -> None:
    """即使全局 rcParams 被污染为 path，公共导出函数仍须输出原生可编辑 <text> 元素。"""
    import matplotlib.pyplot as plt

    from src.utils.figure_export import (
        PDF_VECTOR_RCPARAMS,
        SVG_EDITABLE_RCPARAMS,
        save_matplotlib_figure,
    )

    assert SVG_EDITABLE_RCPARAMS["svg.fonttype"] == "none"
    assert PDF_VECTOR_RCPARAMS["pdf.fonttype"] == 42
    assert PDF_VECTOR_RCPARAMS["ps.fonttype"] == 42

    plt.rcParams["svg.fonttype"] = "path"
    fig, ax = plt.subplots(figsize=(4.0, 2.5), dpi=120)
    ax.text(0.5, 0.5, "COMMON_EXPORT_TEXT", ha="center", va="center")
    paths = save_matplotlib_figure(
        fig,
        out_dir=tmp_path / "common_out",
        prefix="demo_fig",
        formats=("pdf", "svg", "png"),
        dpi=150,
        max_png_dim=400,
    )
    by_ext = {p.suffix.lower(): p for p in paths}
    assert set(by_ext.keys()) == {".pdf", ".svg", ".png"}

    svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
    assert "<text " in svg_txt and "COMMON_EXPORT_TEXT" in svg_txt
    assert "glyph-" not in svg_txt

    # close_figure=False 时图形应仍由调用方负责关闭
    fig2, ax2 = plt.subplots(figsize=(2.0, 2.0))
    ax2.plot([0, 1], [0, 1])
    try:
        out2 = save_matplotlib_figure(
            fig2,
            out_dir=tmp_path / "keep_open",
            prefix="keep",
            formats=("svg",),
            close_figure=False,
        )
        assert out2[0].exists()
        assert plt.fignum_exists(fig2.number)
    finally:
        plt.close(fig2)


def test_all_backend_renderers_reuse_figure_export_and_never_outline_svg_text() -> None:
    """静态防回流守卫：严禁 figure_studio / phylo 写死 svg.fonttype=path 或散落直接 savefig。"""
    targets = [
        *(REPO_ROOT / "src" / "figure_studio").rglob("*.py"),
        *(REPO_ROOT / "src" / "phylo").rglob("*.py"),
    ]
    bad_fonttype: list[str] = []
    direct_savefig: list[str] = []
    for fpath in targets:
        rel = fpath.relative_to(REPO_ROOT).as_posix()
        txt = fpath.read_text(encoding="utf-8")
        if '"svg.fonttype": "path"' in txt or "'svg.fonttype': 'path'" in txt or '= "path"' in txt and "svg.fonttype" in txt:
            bad_fonttype.append(rel)
        if ".savefig(" in txt:
            direct_savefig.append(rel)

    assert not bad_fonttype, f"以下模块违规将 SVG 文本设为 path: {bad_fonttype}"
    assert not direct_savefig, f"以下模块应统一复用 src.utils.figure_export.save_matplotlib_figure: {direct_savefig}"
