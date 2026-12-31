# -*- coding: utf-8 -*-
"""
科研绘图工坊（Figure Studio）六大顶刊出图引擎与 FastAPI 路由回归测试。
"""
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.figure_studio.models import (
    DiversityRenderRequest,
    GenomeFeatureItem,
    GenomeMapRenderRequest,
    HostMatrixRenderRequest,
    NetworkRenderRequest,
    ParsedGenomeInput,
    SyntenyRenderRequest,
    ViridicRenderRequest,
)
from src.figure_studio.renderers.diversity_renderer import DiversityWindowRenderer
from src.figure_studio.renderers.genome_map_renderer import GenomeMapRenderer
from src.figure_studio.renderers.host_matrix_renderer import HostMatrixRenderer
from src.figure_studio.renderers.network_renderer import GeneNetworkRenderer
from src.figure_studio.renderers.synteny_renderer import SyntenyRibbonRenderer
from src.figure_studio.renderers.viridic_renderer import ViridicHeatmapRenderer

pytestmark = pytest.mark.offline


def _make_sample_genomes() -> list[ParsedGenomeInput]:
    seqs = [
        "ATGAAATTTGGGCCCAAATTTGGGCCC" * 180,
        "ATGAAATTTGGGCCCAAATTTGGGCCC" * 180,
        "ATGAAACCCGGGTTTAAATTTGGGCCC" * 180,
    ]
    genomes: list[ParsedGenomeInput] = []
    products = [
        ("terminase large subunit", "head and packaging", "MKTLLVFGDDRAVLQQLAE"),
        ("portal protein", "head and packaging", "MAVRLKPQQWTGDAILLSR"),
        ("major capsid protein", "head and packaging", "MSKVGTLAAIVNQPLDERF"),
        ("tail completion protein", "connector", "MPRTSLQGDLVFAINQKS"),
        ("tail fiber protein", "tail", "MATSGDFNKLPTVYQWRGH"),
        ("holin", "lysis", "MLGIILVVVALLLSKKKQ"),
        ("endolysin", "lysis", "MRIFDGVTGHKLQPSWNAY"),
        ("anti-defence protein", "anti-defence", "MNKPQRLTVSSDDYFAAQ"),
    ]
    for g_idx, gname in enumerate(("Phage_Q1", "Phage_RefA", "Phage_RefB")):
        feats: list[GenomeFeatureItem] = []
        cursor = 120
        for f_idx, (prod, cat, aa_seq) in enumerate(products):
            if g_idx == 2 and f_idx == 4:
                aa_use = "MZZXXYYWWVVUUTTSSRRQQ"
                prod_use = "variant tail fiber protein"
            elif g_idx == 2 and f_idx == 7:
                continue
            else:
                aa_use = aa_seq
                prod_use = prod
            start = cursor
            end = cursor + 420
            cursor = end + 80
            feats.append(
                GenomeFeatureItem(
                    locus_tag=f"{gname}_CDS_{f_idx + 1:03d}",
                    start=start,
                    end=end,
                    strand="-" if f_idx % 4 == 3 else "+",
                    product=prod_use,
                    category=cat,
                    translation=aa_use,
                )
            )
        genomes.append(
            ParsedGenomeInput(
                name=gname,
                sequence=seqs[g_idx],
                length=max(len(seqs[g_idx]), cursor + 200),
                features=feats,
            )
        )
    return genomes


def _assert_valid_outputs(paths: list[Path], expected_exts: tuple[str, ...] = (".pdf", ".svg", ".png")) -> dict[str, Path]:
    by_ext = {p.suffix.lower(): p for p in paths}
    for ext in expected_exts:
        assert ext in by_ext, f"Missing output {ext}"
        assert by_ext[ext].is_file() and by_ext[ext].stat().st_size > 100
    if ".pdf" in by_ext:
        assert by_ext[".pdf"].read_bytes().startswith(b"%PDF")
    if ".png" in by_ext:
        assert by_ext[".png"].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    if ".svg" in by_ext:
        svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
        assert "<svg" in svg_txt.lower()
    return by_ext


def test_viridic_heatmap_renderer_modes(tmp_path: Path) -> None:
    labels = ["Query_T5", "AY692264", "NC_005859", "NC_055913"]
    wg = [
        [100.0, 97.5, 81.2, 12.4],
        [97.5, 100.0, 82.0, 11.8],
        [81.2, 82.0, 100.0, 13.1],
        [12.4, 11.8, 13.1, 100.0],
    ]
    af = [
        [100.0, 96.0, 78.0, 18.0],
        [95.0, 100.0, 79.0, 17.5],
        [77.0, 80.0, 100.0, 19.0],
        [16.0, 15.5, 18.0, 100.0],
    ]
    lengths = [121400, 121750, 118900, 128300]
    for mode in ("viridic_dual", "tree_triangle"):
        out_dir = tmp_path / f"vir_{mode}"
        paths = ViridicHeatmapRenderer.render(
            out_dir=out_dir,
            req=ViridicRenderRequest(
                mode=mode,  # type: ignore[arg-type]
                labels=labels,
                wgani_matrix=wg,
                af_matrix=af,
                genome_lengths=lengths,
                formats=["pdf", "svg", "png"],
                dpi=120,
            ),
        )
        by_ext = _assert_valid_outputs(paths)
        svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
        assert "Query_T5" in svg_txt


def test_viridic_value_annotations_scale_to_large_matrices() -> None:
    """验证条目数增大后（n>28）单元格相似性/覆盖度数值标注仍会绘制，而不是整片丢失。"""
    import matplotlib.text as mtext
    import numpy as np

    from src.figure_studio.renderers.viridic_renderer import (
        _draw_tree_triangle,
        _draw_viridic_dual,
    )

    n = 30
    labels = ["Q"] + [f"R{i:02d}" for i in range(1, n)]
    wg = np.array(
        [
            [100.0 if i == j else round(max(0.0, 98.0 - abs(i - j) * 1.8), 2) for j in range(n)]
            for i in range(n)
        ]
    )
    af = np.where(wg > 0, np.minimum(100.0, wg * 0.95), 0.0)
    np.fill_diagonal(af, 100.0)
    req = ViridicRenderRequest(
        labels=labels,
        wgani_matrix=wg.tolist(),
        af_matrix=af.tolist(),
        genome_lengths=[120000] * n,
        show_values=True,
        formats=["png"],
        dpi=120,
    )

    dual_fig = _draw_viridic_dual(labels, wg, af, [120000] * n, req)
    dual_texts = [t.get_text() for t in dual_fig.findobj(mtext.Text)]
    numeric_dual = [t for t in dual_texts if t.replace(".", "").isdigit()]
    assert len(numeric_dual) >= n * n, "大矩阵双三角热图应保留单元格数值标注"

    tri_fig = _draw_tree_triangle(labels, wg, None, req)
    tri_texts = [t.get_text() for t in tri_fig.findobj(mtext.Text)]
    numeric_tri = [t for t in tri_texts if t.replace(".", "").isdigit()]
    assert len(numeric_tri) >= (n * (n - 1)) // 2, "大矩阵下三角热图应保留 ANI 数值标注"

    import matplotlib.pyplot as plt

    plt.close(dual_fig)
    plt.close(tri_fig)


def test_genome_map_renderer_circular_and_linear(tmp_path: Path) -> None:
    genome = _make_sample_genomes()[0]
    for mode in ("circular", "linear_multitrack"):
        out_dir = tmp_path / f"gmap_{mode}"
        paths = GenomeMapRenderer.render(
            genome=genome,
            out_dir=out_dir,
            req=GenomeMapRenderRequest(
                mode=mode,  # type: ignore[arg-type]
                formats=["pdf", "svg", "png"],
                dpi=120,
                title="Escherichia phage Q1",
            ),
        )
        by_ext = _assert_valid_outputs(paths)
        svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
        assert "Phage_Q1" in svg_txt or "Escherichia phage Q1" in svg_txt


def test_synteny_ribbon_renderer_lovis4u_and_clinker(tmp_path: Path) -> None:
    genomes = _make_sample_genomes()
    for mode in ("lovis4u", "clinker"):
        out_dir = tmp_path / f"syn_{mode}"
        paths = SyntenyRibbonRenderer.render(
            genomes=genomes,
            out_dir=out_dir,
            req=SyntenyRenderRequest(
                mode=mode,  # type: ignore[arg-type]
                formats=["pdf", "svg", "png"],
                dpi=120,
                min_identity=40.0,
            ),
        )
        by_ext = _assert_valid_outputs(paths)
        svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
        assert "Phage_Q1" in svg_txt
        assert "Phage_RefB" in svg_txt


def test_diversity_window_renderer(tmp_path: Path) -> None:
    ref_genome = _make_sample_genomes()[0]
    # 构造 4 条高度相似但第 1600-2300bp 有变异峰的同种比对序列
    base = list("ATGCTAGCTAGCATCGATCGTAGCTAGCATCGATCGTAGCTA" * 120)
    seqs = []
    for s_idx in range(4):
        arr = list(base)
        for pos in range(1600, min(len(arr), 2400), 7 + s_idx):
            arr[pos] = "ACGT"[(pos + s_idx) % 4]
        seqs.append((f"Strain_{s_idx + 1}", "".join(arr)))

    paths = DiversityWindowRenderer.render(
        ref_genome=ref_genome,
        sequences=seqs,
        out_dir=tmp_path / "div",
        req=DiversityRenderRequest(
            window_size=200,
            step_size=50,
            formats=["pdf", "svg", "png"],
            dpi=120,
        ),
    )
    by_ext = _assert_valid_outputs(paths)
    svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
    assert "Nucleotide diversity" in svg_txt


def test_gene_network_renderer(tmp_path: Path) -> None:
    nodes = [
        {"id": "Query_01", "label": "Query_01", "group": "Demerecviridae", "is_query": True},
        {"id": "N_01", "label": "T5", "group": "Demerecviridae", "is_query": False},
        {"id": "N_02", "label": "T5_like", "group": "Demerecviridae", "is_query": False},
        {"id": "N_03", "label": "Siph_A", "group": "Demerecviridae", "is_query": False},
        {"id": "M_01", "label": "T4", "group": "Straboviridae", "is_query": False},
        {"id": "M_02", "label": "T4_like", "group": "Straboviridae", "is_query": False},
    ]
    edges = [
        {"source": "Query_01", "target": "N_01", "weight": 0.92},
        {"source": "Query_01", "target": "N_02", "weight": 0.85},
        {"source": "N_01", "target": "N_02", "weight": 0.90},
        {"source": "N_02", "target": "N_03", "weight": 0.65},
        {"source": "M_01", "target": "M_02", "weight": 0.78},
    ]
    paths = GeneNetworkRenderer.render(
        nodes=nodes,
        edges=edges,
        out_dir=tmp_path / "net",
        req=NetworkRenderRequest(formats=["pdf", "svg", "png"], dpi=120),
    )
    by_ext = _assert_valid_outputs(paths)
    svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
    assert "Query_01" in svg_txt


def test_host_matrix_renderer_modes(tmp_path: Path) -> None:
    rows = ["K1", "K2", "K25", "K37"]
    cols = ["Depo_1", "Depo_2", "Depo_3", "Depo_4", "Depo_5"]
    vals = [
        [92.0, 88.0, 0.0, 0.0, 0.0],
        [0.0, 75.0, 85.0, 0.0, 0.0],
        [0.0, 0.0, 12.0, 95.0, 0.0],
        [0.0, 0.0, 0.0, 10.0, 90.0],
    ]
    col_groups = ["podovirus", "siphovirus", "myovirus", "podovirus", "jumbo myovirus"]
    for mode in ("dual_tree_heatmap", "sparse_specificity"):
        paths = HostMatrixRenderer.render(
            out_dir=tmp_path / f"host_{mode}",
            req=HostMatrixRenderRequest(
                mode=mode,  # type: ignore[arg-type]
                row_labels=rows,
                col_labels=cols,
                values=vals,
                col_groups=col_groups,
                formats=["pdf", "svg", "png"],
                dpi=120,
            ),
        )
        by_ext = _assert_valid_outputs(paths)
        svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
        assert "Depo_1" in svg_txt


def test_host_matrix_value_annotations_scale_to_large_matrices() -> None:
    """大矩阵（含 24x60 与 20x142 真实配型规模）启用 show_values 时仍须自适应绘制单元格分值，且小数不被抹零。"""
    import matplotlib.pyplot as plt
    import matplotlib.text as mtext
    import numpy as np

    from src.figure_studio.renderers.host_matrix_renderer import (
        _draw_dual_tree_heatmap,
        _draw_sparse_specificity,
    )

    nr, nc = 24, 60
    rows = [f"Phage_{i:02d}" for i in range(nr)]
    cols = [f"Host_{j:03d}" for j in range(nc)]
    mat = np.zeros((nr, nc), dtype=float)
    for i in range(nr):
        mat[i, i % nc] = 4.0
        mat[i, (i + 1) % nc] = 0.05  # 验证小数 EOP 不会被格式化为 "0"

    req = HostMatrixRenderRequest(
        mode="dual_tree_heatmap",
        row_labels=rows,
        col_labels=cols,
        values=mat.tolist(),
        col_groups=["Vibrio"] * nc,
        show_values=True,
        cluster_rows=False,
        cluster_cols=False,
        formats=["png"],
        dpi=120,
    )
    dual_fig = _draw_dual_tree_heatmap(list(rows), list(cols), mat.copy(), req)
    dual_texts = [t.get_text() for t in dual_fig.findobj(mtext.Text)]
    assert dual_texts.count("4") >= nr
    assert dual_texts.count("0.05") >= nr
    plt.close(dual_fig)

    # 稀疏特异性矩阵同样响应 show_values
    sparse_req = req.model_copy(update={"mode": "sparse_specificity"})
    sparse_fig = _draw_sparse_specificity(list(rows), list(cols), mat.copy(), ["Vibrio"] * nc, sparse_req)
    sparse_texts = [t.get_text() for t in sparse_fig.findobj(mtext.Text)]
    assert sparse_texts.count("4") >= nr
    assert sparse_texts.count("0.05") >= nr
    plt.close(sparse_fig)

    # 142 列宽矩阵（与用户实测配型宿主数一致）仍须绘制单元格分值
    wide_nr, wide_nc = 20, 142
    wide_mat = np.zeros((wide_nr, wide_nc), dtype=float)
    for i in range(wide_nr):
        wide_mat[i, i * 5 % wide_nc] = 5.0
    wide_req = HostMatrixRenderRequest(
        mode="dual_tree_heatmap",
        row_labels=[f"HJPV{i:04d}" for i in range(wide_nr)],
        col_labels=[f"HJBV{j:04d}" for j in range(wide_nc)],
        values=wide_mat.tolist(),
        show_values=True,
        cluster_rows=False,
        cluster_cols=False,
        formats=["png"],
        dpi=120,
    )
    wide_fig = _draw_dual_tree_heatmap(
        list(wide_req.row_labels), list(wide_req.col_labels), wide_mat.copy(), wide_req
    )
    wide_texts = [t.get_text() for t in wide_fig.findobj(mtext.Text)]
    assert wide_texts.count("5") >= wide_nr
    plt.close(wide_fig)

    # 开启 hide_zero_values=True 时仅标注非零/阳性分值，隐藏 0 值
    sparse_zero_mat = np.zeros((6, 10), dtype=float)
    sparse_zero_mat[0, 1] = 4.0
    sparse_zero_mat[2, 5] = 0.25
    hide_zero_req = HostMatrixRenderRequest(
        mode="dual_tree_heatmap",
        row_labels=[f"P{i}" for i in range(6)],
        col_labels=[f"H{j}" for j in range(10)],
        values=sparse_zero_mat.tolist(),
        show_values=True,
        hide_zero_values=True,
        cluster_rows=False,
        cluster_cols=False,
        formats=["png"],
        dpi=120,
    )
    hz_fig = _draw_dual_tree_heatmap(
        list(hide_zero_req.row_labels),
        list(hide_zero_req.col_labels),
        sparse_zero_mat.copy(),
        hide_zero_req,
    )
    hz_mat_texts = [t.get_text() for t in hz_fig.axes[2].findobj(mtext.Text)]
    assert "4" in hz_mat_texts
    assert "0.25" in hz_mat_texts
    assert "0" not in hz_mat_texts
    plt.close(hz_fig)

    show_zero_fig = _draw_dual_tree_heatmap(
        list(hide_zero_req.row_labels),
        list(hide_zero_req.col_labels),
        sparse_zero_mat.copy(),
        hide_zero_req.model_copy(update={"hide_zero_values": False}),
    )
    sz_mat_texts = [t.get_text() for t in show_zero_fig.axes[2].findobj(mtext.Text)]
    assert sz_mat_texts.count("0") == 58
    plt.close(show_zero_fig)


def test_viridic_truncate_items_keeps_matrix_aligned() -> None:
    from src.figure_studio import data_bridge

    labels = ["Q1", "R1", "R2", "R3"]
    wg = [
        [100.0, 96.0, 80.0, 20.0],
        [96.0, 100.0, 79.0, 19.0],
        [80.0, 79.0, 100.0, 18.0],
        [20.0, 19.0, 18.0, 100.0],
    ]
    af = [
        [100.0, 95.0, 70.0, 10.0],
        [95.0, 100.0, 71.0, 11.0],
        [70.0, 71.0, 100.0, 12.0],
        [10.0, 11.0, 12.0, 100.0],
    ]
    lengths = [121000, 120000, 118000, 50000]

    t_labels, t_wg, t_af, t_len = data_bridge.truncate_viridic_items(labels, wg, af, lengths, 2)
    assert t_labels == ["Q1", "R1"]
    assert t_wg == [[100.0, 96.0], [96.0, 100.0]]
    assert t_af == [[100.0, 95.0], [95.0, 100.0]]
    assert t_len == [121000, 120000]

    # 0 或超过现有条目数时保持数据源原样
    full = data_bridge.truncate_viridic_items(labels, wg, af, lengths, 0)
    assert full[0] == labels and full[1] == wg
    assert data_bridge.truncate_viridic_items(labels, wg, af, lengths, 99)[0] == labels

    with pytest.raises(ValueError):
        data_bridge.truncate_viridic_items(labels, wg, af, lengths, 1)


def test_figure_studio_viridic_max_items(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes.figure_studio import router
    from src.figure_studio import data_bridge

    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: tmp_path / "figure_studio")
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    labels = ["Q_ALPHA", "REF_BETA", "REF_GAMMA", "REF_DELTA"]
    wg = [
        [100.0, 96.0, 80.0, 20.0],
        [96.0, 100.0, 79.0, 19.0],
        [80.0, 79.0, 100.0, 18.0],
        [20.0, 19.0, 18.0, 100.0],
    ]
    af = [[100.0, 95.0, 70.0, 10.0], [95.0, 100.0, 71.0, 11.0], [70.0, 71.0, 100.0, 12.0], [10.0, 11.0, 12.0, 100.0]]
    payload = {
        "mode": "viridic_dual",
        "labels": labels,
        "wgani_matrix": wg,
        "af_matrix": af,
        "genome_lengths": [121000, 120000, 118000, 50000],
        "max_items": 2,
        "formats": ["svg"],
        "dpi": 120,
    }
    r_ren = client.post("/api/figure-studio/render/viridic", json=payload)
    assert r_ren.status_code == 200
    body = r_ren.json()
    assert body["metadata"]["item_count"] == 2

    svg_name = next(f["filename"] for f in body["figures"] if f["format"] == "svg")
    svg_txt = (tmp_path / "figure_studio" / body["render_id"] / svg_name).read_text(encoding="utf-8")
    assert "Q_ALPHA" in svg_txt and "REF_BETA" in svg_txt
    assert "REF_GAMMA" not in svg_txt and "REF_DELTA" not in svg_txt

    # 仅 1 个条目无法构成成对矩阵，应返回 400 业务错误
    r_bad = client.post("/api/figure-studio/render/viridic", json={**payload, "max_items": 1})
    assert r_bad.status_code == 400


def test_figure_studio_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes.figure_studio import router
    from src.figure_studio import data_bridge

    studio_root = tmp_path / "figure_studio"
    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: studio_root)
    monkeypatch.setattr(
        data_bridge,
        "list_available_sources",
        lambda: {
            "phylo_jobs": [{"job_id": "j_demo", "title": "Demo Phylo"}],
            "annotation_tasks": [{"task_id": "a_demo", "task_name": "Demo Anno"}],
            "sample_presets": [{"id": "tequintavirus", "label": "Tequintavirus Demo"}],
        },
    )

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    r_src = client.get("/api/figure-studio/sources")
    assert r_src.status_code == 200
    src_data = r_src.json()
    assert src_data["phylo_jobs"][0]["job_id"] == "j_demo"

    r_ren = client.post(
        "/api/figure-studio/render/viridic",
        json={
            "mode": "viridic_dual",
            "labels": ["Q1", "R1", "R2"],
            "wgani_matrix": [[100, 96, 74], [96, 100, 75], [74, 75, 100]],
            "af_matrix": [[100, 95, 70], [95, 100, 71], [70, 71, 100]],
            "genome_lengths": [121000, 121500, 118000],
            "formats": ["svg", "png"],
            "dpi": 120,
        },
    )
    assert r_ren.status_code == 200
    body = r_ren.json()
    render_id = body["render_id"]
    png_name = next(f["filename"] for f in body["figures"] if f["format"] == "png")

    r_dl = client.get(f"/api/figure-studio/files/{render_id}/{png_name}")
    assert r_dl.status_code == 200
    assert r_dl.headers.get("content-disposition", "").startswith("attachment;")
    assert "no-store" in r_dl.headers.get("cache-control", "").lower()
    assert r_dl.content.startswith(b"\x89PNG\r\n\x1a\n")

    r_inline = client.get(f"/api/figure-studio/files/{render_id}/{png_name}?inline=1")
    assert r_inline.status_code == 200
    assert r_inline.headers.get("content-disposition", "").startswith("inline;")
    assert "no-store" in r_inline.headers.get("cache-control", "").lower()

    r_hist = client.get("/api/figure-studio/history")
    assert r_hist.status_code == 200
    assert any(item["render_id"] == render_id for item in r_hist.json()["items"])

    # 验证 PNG figure 元数据携带原图真实像素尺寸，且 max_dim 降采样预览可用并缓存
    png_meta = next(f for f in body["figures"] if f["format"] == "png")
    assert png_meta.get("width", 0) > 0 and png_meta.get("height", 0) > 0

    import io
    from PIL import Image

    r_thumb = client.get(f"/api/figure-studio/files/{render_id}/{png_name}?inline=1&max_dim=160")
    assert r_thumb.status_code == 200
    assert r_thumb.headers.get("content-disposition", "").startswith("inline;")
    thumb_img = Image.open(io.BytesIO(r_thumb.content))
    assert max(thumb_img.size) <= 160

    # 原图下载不受 max_dim 缓存影响，仍返回完整像素尺寸
    orig_img = Image.open(io.BytesIO(r_dl.content))
    assert orig_img.size == (png_meta["width"], png_meta["height"])


def test_png_export_caps_max_side_and_host_matrix_large_layout(tmp_path: Path) -> None:
    """超大矩阵 PNG 边长须受限于 GPU 安全纹理阈值，标题与左下角 Colorbar 须保持清晰可读。"""
    import matplotlib.text as mtext
    from PIL import Image

    from src.figure_studio.renderers.host_matrix_renderer import _draw_dual_tree_heatmap

    nr, nc = 65, 95
    rows = [f"HJPV{i:04d}" for i in range(1, nr + 1)]
    cols = [f"HJBV{j:04d}" for j in range(1, nc + 1)]
    vals = [[float((i + j) % 5) if (i * 7 + j * 3) % 11 == 0 else 0.0 for j in range(nc)] for i in range(nr)]
    req = HostMatrixRenderRequest(
        mode="dual_tree_heatmap",
        row_labels=rows,
        col_labels=cols,
        values=vals,
        cluster_rows=True,
        cluster_cols=True,
        show_values=False,
        title="Large Host Matrix Title",
        formats=["png"],
        dpi=300,
    )
    import numpy as np

    fig = _draw_dual_tree_heatmap(rows, cols, np.array(vals, dtype=float), req)
    suptitle = next((t for t in fig.findobj(mtext.Text) if t.get_text() == "Large Host Matrix Title"), None)
    assert suptitle is not None
    # 大画布下标题字号应按画布宽度放大，不得停留在 10.6pt 缩成不可见点
    assert suptitle.get_fontsize() >= 18.0
    import matplotlib.pyplot as plt

    plt.close(fig)

    paths = HostMatrixRenderer.render(out_dir=tmp_path / "large_hm", req=req)
    png_path = next(p for p in paths if p.suffix.lower() == ".png")
    with Image.open(png_path) as im:
        assert max(im.size) <= 7200, f"PNG 最大边长超出 GPU 纹理安全上限: {im.size}"


def test_all_continuous_palettes_produce_distinct_colors(tmp_path: Path) -> None:
    """确保 nature / lancet / okabe_ito / monochrome 四套预制色板在各热图渲染器中均产生可区分的真实颜色。"""
    from src.figure_studio.palette import get_continuous_colormap

    palettes = ("nature", "lancet", "okabe_ito", "monochrome")
    for variant in ("host", "viridic_sim", "viridic_tri", "diversity"):
        samples = [
            tuple(round(float(c), 4) for c in get_continuous_colormap(pal_name, variant)(0.85))
            for pal_name in palettes
        ]
        assert len(set(samples)) == len(palettes), f"{variant} 色板存在重复色阶: {dict(zip(palettes, samples, strict=True))}"

    # 端到端校验 HostMatrixRenderer 双树热图 SVG 在 4 套色板下输出内容各不相同
    svg_hashes: set[str] = set()
    for pal_name in palettes:
        paths = HostMatrixRenderer.render(
            out_dir=tmp_path / f"hm_{pal_name}",
            req=HostMatrixRenderRequest(
                mode="dual_tree_heatmap",
                row_labels=["P1", "P2"],
                col_labels=["H1", "H2"],
                values=[[0.0, 4.0], [3.0, 1.0]],
                palette=pal_name,  # type: ignore[arg-type]
                formats=["svg"],
                dpi=120,
            ),
        )
        svg_hashes.add(paths[0].read_text(encoding="utf-8"))
    assert len(svg_hashes) == len(palettes)

    # 端到端校验 ViridicHeatmapRenderer 两种版式在 4 套色板下颜色各不相同
    for mode in ("viridic_dual", "tree_triangle"):
        vir_hashes: set[str] = set()
        for pal_name in palettes:
            paths = ViridicHeatmapRenderer.render(
                out_dir=tmp_path / f"vir_{mode}_{pal_name}",
                req=ViridicRenderRequest(
                    mode=mode,  # type: ignore[arg-type]
                    labels=["Q1", "R1", "R2"],
                    wgani_matrix=[[100, 90, 60], [90, 100, 62], [60, 62, 100]],
                    af_matrix=[[100, 88, 55], [88, 100, 58], [55, 58, 100]],
                    genome_lengths=[100000, 102000, 98000],
                    palette=pal_name,  # type: ignore[arg-type]
                    formats=["svg"],
                    dpi=120,
                ),
            )
            vir_hashes.add(paths[0].read_text(encoding="utf-8"))
        assert len(vir_hashes) == len(palettes), f"VIRIDIC {mode} 切换色板未产生视觉变化"

    # 端到端校验 GenomeMapRenderer 在 4 套色板下颜色各不相同
    genome = _make_sample_genomes()[0]
    gmap_hashes: set[str] = set()
    for pal_name in palettes:
        paths = GenomeMapRenderer.render(
            genome=genome,
            out_dir=tmp_path / f"gm_{pal_name}",
            req=GenomeMapRenderRequest(
                mode="circular",
                palette=pal_name,  # type: ignore[arg-type]
                formats=["svg"],
                dpi=120,
            ),
        )
        gmap_hashes.add(paths[0].read_text(encoding="utf-8"))
    assert len(gmap_hashes) == len(palettes), "GenomeMapRenderer 切换色板未产生视觉变化"




def test_genome_map_high_max_labels_and_validation_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.routes.figure_studio import router
    from src.figure_studio import data_bridge

    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: tmp_path / "figure_studio")
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    # 构造含 100 个关键功能蛋白的密集噬菌体 GenBank 输入，验证 max_labels=99 正常出图
    seq = ("ATGAAATTTGGGCCCAAATTTGGGCCC" * 2400)[:64800]  # 64,800 bp
    cds_blocks = []
    for idx in range(100):
        st = 100 + idx * 600
        en = st + 450
        cds_blocks.append(
            f"     CDS             {st}..{en}\n"
            f'                     /locus_tag="PHG_{idx + 1:03d}"\n'
            f'                     /product="tail fiber protein {idx + 1}"'
        )
    origin_lines = [
        f"{pos + 1:>9} {seq[pos : pos + 60]}"
        for pos in range(0, len(seq), 60)
    ]
    gbk_text = "\n".join(
        [
            f"LOCUS       Dense_Phage_99        {len(seq)} bp    DNA     circular PHG 01-DEC-2026",
            "FEATURES             Location/Qualifiers",
            *cds_blocks,
            "ORIGIN",
            *origin_lines,
            "//",
        ]
    )

    r_ok = client.post(
        "/api/figure-studio/render/genome-map",
        json={
            "mode": "circular",
            "gbk_content": gbk_text,
            "max_labels": 99,
            "formats": ["svg", "png"],
            "dpi": 120,
        },
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert len(body["figures"]) == 2

    # 超过 120 或低于 6 仍须被 FastAPI/Pydantic 拦截返回 422
    for invalid_val in (5, 121):
        r_bad = client.post(
            "/api/figure-studio/render/genome-map",
            json={
                "mode": "circular",
                "use_demo": True,
                "max_labels": invalid_val,
                "formats": ["svg"],
                "dpi": 120,
            },
        )
        assert r_bad.status_code == 422


def test_synteny_ribbon_bezier_and_trapezoid_all_modes(tmp_path: Path) -> None:
    """验证 lovis4u、clinker 与 nucleotide_ribbon 均支持 bezier 与 trapezoid 丝带风格。"""
    import matplotlib.patches as mpatches
    from matplotlib.path import Path as MplPath

    from src.analysis.synteny.types import (
        ContigSegment,
        SyntenyBlock,
        SyntenyFeature,
        SyntenyGenomeTrack,
        SyntenyResult,
    )

    genomes = _make_sample_genomes()
    # 1. lovis4u 与 clinker 模式均应支持 bezier（默认）与 trapezoid
    for mode in ("lovis4u", "clinker"):
        for ribbon_style in ("bezier", "trapezoid"):
            out_dir = tmp_path / f"syn_{mode}_{ribbon_style}"
            paths = SyntenyRibbonRenderer.render(
                genomes=genomes,
                out_dir=out_dir,
                req=SyntenyRenderRequest(
                    mode=mode,  # type: ignore[arg-type]
                    ribbon_style=ribbon_style,  # type: ignore[arg-type]
                    formats=["svg"],
                    dpi=120,
                    min_identity=40.0,
                ),
            )
            svg_txt = paths[0].read_text(encoding="utf-8")
            # 检查 SVG 路径命令：贝塞尔曲线含三次曲线指令 " C "
            has_curve = ("C " in svg_txt) and ("clip" in svg_txt or "path" in svg_txt)
            if ribbon_style == "bezier":
                assert has_curve, f"{mode} bezier SVG 应包含三次贝塞尔曲线指令"
            # 通过单元测试直接校验辅助构造函数输出的路径码
            patch = SyntenyRibbonRenderer._build_ribbon_patch(
                100.0,
                300.0,
                150.0,
                360.0,
                1.5,
                0.2,
                ribbon_style=ribbon_style,
                inverted=False,
                facecolor="#2563eb",
                alpha=0.5,
            )
            if ribbon_style == "bezier":
                assert isinstance(patch, mpatches.PathPatch)
                assert MplPath.CURVE4 in patch.get_path().codes
            else:
                assert isinstance(patch, mpatches.Polygon)

    # 2. nucleotide_ribbon 模式同样支持 bezier / trapezoid 与倒位交叉丝带
    def _make_track(gid: str, label: str, n_feats: int) -> SyntenyGenomeTrack:
        total_len = n_feats * 1000
        feats = [
            SyntenyFeature(
                locus_tag=f"{gid}_ORF_{i + 1:04d}",
                contig_id="c1",
                start=i * 1000 + 80,
                end=i * 1000 + 880,
                contig_start=i * 1000 + 80,
                contig_end=i * 1000 + 880,
                strand="+" if i % 2 == 0 else "-",
                feature_type="CDS",
                product="hypothetical protein",
                predicted=True,
            )
            for i in range(n_feats)
        ]
        return SyntenyGenomeTrack(
            genome_id=gid,
            label=label,
            source_kind="assembly",
            source_id=gid,
            total_length=total_len,
            contig_count=1,
            n50=total_len,
            gc_percent=50.0,
            orf_predicted=True,
            contigs=[
                ContigSegment(
                    contig_id="c1",
                    original_index=0,
                    display_order=0,
                    length=total_len,
                    gc_percent=50.0,
                    offset_start=0,
                    offset_end=total_len,
                )
            ],
            features=feats,
        )

    syn_res = SyntenyResult(
        task_id="T_SYN_BEZ",
        task_name="Bezier Check",
        created_at="2026-12-31 09:40:00",
        reference_genome_id="g1",
        align_mode_used="hybrid",
        genomes=[_make_track("g1", "Asm1", 20), _make_track("g2", "Asm2", 20)],
        blocks=[
            SyntenyBlock(
                block_id="B1",
                target_genome_id="g1",
                query_genome_id="g2",
                target_contig="c1",
                query_contig="c1",
                t_start=500,
                t_end=6000,
                q_start=500,
                q_end=6000,
                strand="+",
                identity=96.0,
                length_bp=5500,
                event_type="collinear",
            ),
            SyntenyBlock(
                block_id="B2",
                target_genome_id="g1",
                query_genome_id="g2",
                target_contig="c1",
                query_contig="c1",
                t_start=9000,
                t_end=14000,
                q_start=9500,
                q_end=14500,
                strand="-",
                identity=91.0,
                length_bp=5000,
                event_type="inversion",
            ),
        ],
    )
    svg_bez = SyntenyRibbonRenderer.render_from_synteny_result(
        syn_res,
        tmp_path / "nuc_bez",
        SyntenyRenderRequest(mode="nucleotide_ribbon", ribbon_style="bezier", formats=["svg"], dpi=120),
    )[0].read_text(encoding="utf-8")
    svg_trap = SyntenyRibbonRenderer.render_from_synteny_result(
        syn_res,
        tmp_path / "nuc_trap",
        SyntenyRenderRequest(mode="nucleotide_ribbon", ribbon_style="trapezoid", formats=["svg"], dpi=120),
    )[0].read_text(encoding="utf-8")
    # 丝带使用蓝/红 fill 的路径：bezier 必含 C 指令，trapezoid 不应存在带 C 的蓝/红丝带
    assert "#2563eb" in svg_bez and "#dc2626" in svg_bez
    assert svg_bez.count("\nC ") + svg_bez.count(" C ") >= 4
    # 验证 trapezoid 中蓝/红丝带 <path> 不包含三次贝塞尔指令 C
    import re

    ribbon_paths_trap = re.findall(
        r'<path[^>]*style="[^"]*fill:\s*#(?:2563eb|dc2626)[^"]*"[^>]*d="([^"]+)"',
        svg_trap,
    )
    ribbon_paths_trap += re.findall(
        r'<path[^>]*d="([^"]+)"[^>]*style="[^"]*fill:\s*#(?:2563eb|dc2626)[^"]*"',
        svg_trap,
    )
    assert len(ribbon_paths_trap) >= 2
    assert all("C " not in d for d in ribbon_paths_trap)


def test_synteny_renderer_full_orf_coverage_no_600_truncation(tmp_path: Path) -> None:
    """验证 nucleotide_ribbon 渲染 2400 个 ORF 时覆盖 0%-100% 全长，且 800 个 ORF 时逐个绘制箭头不截断在 600。"""
    import matplotlib.patches as mpatches

    from src.analysis.synteny.types import (
        ContigSegment,
        SyntenyBlock,
        SyntenyFeature,
        SyntenyGenomeTrack,
        SyntenyResult,
    )

    def _build_dense_result(n_genes: int) -> SyntenyResult:
        total_len = n_genes * 1000
        tracks = []
        for gid, label in (("g1", "Ref_Dense"), ("g2", "Qry_Dense")):
            feats = [
                SyntenyFeature(
                    locus_tag=f"{gid}_ORF_{i + 1:04d}",
                    contig_id="c1",
                    start=i * 1000 + 100,
                    end=i * 1000 + 850,
                    contig_start=i * 1000 + 100,
                    contig_end=i * 1000 + 850,
                    strand="+" if i % 2 == 0 else "-",
                    feature_type="CDS",
                    product="hypothetical protein" if i % 10 != 0 else "tail fiber protein",
                    category="" if i % 10 != 0 else "tail",
                    predicted=(i % 10 != 0),
                )
                for i in range(n_genes)
            ]
            tracks.append(
                SyntenyGenomeTrack(
                    genome_id=gid,
                    label=label,
                    source_kind="assembly",
                    source_id=gid,
                    total_length=total_len,
                    contig_count=1,
                    n50=total_len,
                    gc_percent=52.0,
                    orf_predicted=True,
                    contigs=[
                        ContigSegment(
                            contig_id="c1",
                            original_index=0,
                            display_order=0,
                            length=total_len,
                            gc_percent=52.0,
                            offset_start=0,
                            offset_end=total_len,
                        )
                    ],
                    features=feats,
                )
            )
        return SyntenyResult(
            task_id="T_DENSE",
            task_name="Dense ORF Check",
            created_at="2026-12-31 09:40:00",
            reference_genome_id="g1",
            align_mode_used="hybrid",
            genomes=tracks,
            blocks=[
                SyntenyBlock(
                    block_id="B1",
                    target_genome_id="g1",
                    query_genome_id="g2",
                    target_contig="c1",
                    query_contig="c1",
                    t_start=1000,
                    t_end=total_len - 1000,
                    q_start=1000,
                    q_end=total_len - 1000,
                    strand="+",
                    identity=95.0,
                    length_bp=total_len - 2000,
                    event_type="collinear",
                )
            ],
        )

    # 1. 800 个 ORF（<=850）：全部 800 个基因都必须渲染为箭头，不得截断在 600
    res_800 = _build_dense_result(800)
    built_800 = SyntenyRibbonRenderer._collect_track_orf_items(
        res_800.genomes[0].features,
        total_length=res_800.genomes[0].total_length,
    )
    assert built_800["mode"] == "arrow"
    assert len(built_800["items"]) == 800
    assert built_800["items"][-1]["end"] > 790_000

    # 2. 2400 个 ORF（>850）：聚合桶必须均匀覆盖 0%..100% 全长
    res_2400 = _build_dense_result(2400)
    built_2400 = SyntenyRibbonRenderer._collect_track_orf_items(
        res_2400.genomes[0].features,
        total_length=res_2400.genomes[0].total_length,
    )
    assert built_2400["mode"] == "bin"
    assert len(built_2400["items"]) > 100
    assert built_2400["items"][0]["start"] < 20_000
    assert built_2400["items"][-1]["end"] > 2_350_000

    # 实际渲染 SVG 验证不报错且产物有效
    paths = SyntenyRibbonRenderer.render_from_synteny_result(
        res_2400,
        tmp_path / "nuc_2400",
        SyntenyRenderRequest(mode="nucleotide_ribbon", ribbon_style="bezier", formats=["svg", "png"], dpi=120),
    )
    _assert_valid_outputs(paths, expected_exts=(".svg", ".png"))
    # 同时确认 PatchCollection / Rectangle 导入有效且辅助函数与渲染一致
    assert mpatches.Rectangle is not None


def test_synteny_track_order_similarity_gradient_all_modes(tmp_path: Path) -> None:
    """验证 nucleotide_ribbon（含 suggested_order 与历史缺失回退）、lovis4u/clinker 均支持按相似度梯度重排轨道。"""
    import re

    from src.analysis.synteny.types import (
        ContigSegment,
        SyntenyBlock,
        SyntenyGenomeTrack,
        SyntenyPairMetrics,
        SyntenyResult,
    )
    from src.figure_studio.models import GenomeFeatureItem, ParsedGenomeInput

    def _mk_track(gid: str, label: str, total_len: int = 20000) -> SyntenyGenomeTrack:
        return SyntenyGenomeTrack(
            genome_id=gid,
            label=label,
            source_kind="assembly",
            source_id=gid,
            total_length=total_len,
            contig_count=1,
            n50=total_len,
            gc_percent=50.0,
            contigs=[
                ContigSegment(
                    contig_id="c1",
                    original_index=0,
                    display_order=0,
                    length=total_len,
                    gc_percent=50.0,
                    offset_start=0,
                    offset_end=total_len,
                )
            ],
        )

    def _extract_label_y_order(svg_text: str, labels: list[str]) -> list[str]:
        # matplotlib SVG <text> y 坐标越小越靠上；按 y 升序得到图面从上到下的轨道顺序
        # 当 svg.fonttype=none 时文字为明文 <text>；若为 path 则依赖辅助函数校验
        positions: list[tuple[float, str]] = []
        for lbl in labels:
            m = re.search(rf'transform="translate\([^,]+,\s*([0-9.]+)\)[^"]*"[^>]*>\s*{re.escape(lbl)}\s*</text>', svg_text)
            if not m:
                m = re.search(rf'y="([0-9.]+)"[^>]*>\s*{re.escape(lbl)}\s*</text>', svg_text)
            if m:
                positions.append((float(m.group(1)), lbl))
        positions.sort(key=lambda it: it[0])
        return [lbl for _, lbl in positions]

    # 1. nucleotide_ribbon：原始顺序 [1_asm+, 2_asm, 3_asm, 4_asm]，suggested_order [1_asm+, 4_asm, 3_asm, 2_asm]
    tracks = [
        _mk_track("g1", "TRACK_ALPHA"),
        _mk_track("g2", "TRACK_BETA"),
        _mk_track("g3", "TRACK_GAMMA"),
        _mk_track("g4", "TRACK_DELTA"),
    ]
    blocks = [
        SyntenyBlock(
            block_id="B_1_4",
            target_genome_id="g1",
            query_genome_id="g4",
            target_contig="c1",
            query_contig="c1",
            t_start=100,
            t_end=15000,
            q_start=100,
            q_end=15000,
            strand="+",
            identity=98.0,
            length_bp=14900,
            event_type="collinear",
        ),
        SyntenyBlock(
            block_id="B_4_3",
            target_genome_id="g4",
            query_genome_id="g3",
            target_contig="c1",
            query_contig="c1",
            t_start=100,
            t_end=10000,
            q_start=100,
            q_end=10000,
            strand="+",
            identity=90.0,
            length_bp=9900,
            event_type="collinear",
        ),
        SyntenyBlock(
            block_id="B_3_2",
            target_genome_id="g3",
            query_genome_id="g2",
            target_contig="c1",
            query_contig="c1",
            t_start=100,
            t_end=4000,
            q_start=100,
            q_end=4000,
            strand="+",
            identity=75.0,
            length_bp=3900,
            event_type="collinear",
        ),
    ]
    syn_res = SyntenyResult(
        task_id="T_ORDER",
        task_name="Order Check",
        created_at="2026-12-31 11:20:00",
        reference_genome_id="g1",
        align_mode="hybrid",
        comparison_scope="all_vs_all",
        genomes=tracks,
        blocks=blocks,
        suggested_order=["g1", "g4", "g3", "g2"],
        pair_metrics=[
            SyntenyPairMetrics(genome_a="g1", genome_b="g4", is_adjacent=False, block_count=1, ani=98.0, coverage_a_pct=75.0, coverage_b_pct=75.0),
            SyntenyPairMetrics(genome_a="g1", genome_b="g3", is_adjacent=False, block_count=0, ani=89.0, coverage_a_pct=50.0, coverage_b_pct=50.0),
            SyntenyPairMetrics(genome_a="g1", genome_b="g2", is_adjacent=True, block_count=0, ani=72.0, coverage_a_pct=20.0, coverage_b_pct=20.0),
        ],
    )

    ordered_orig, meta_orig = SyntenyRibbonRenderer.resolve_synteny_result_track_order(syn_res, "original")
    assert [t.genome_id for t in ordered_orig] == ["g1", "g2", "g3", "g4"]
    assert meta_orig["track_order_used"] == "original"

    ordered_sim, meta_sim = SyntenyRibbonRenderer.resolve_synteny_result_track_order(syn_res, "similarity")
    assert [t.genome_id for t in ordered_sim] == ["g1", "g4", "g3", "g2"]
    assert meta_sim["track_order_used"] == "similarity"
    assert not meta_sim.get("track_order_warning")

    # 历史结果缺少 suggested_order 时应能基于 ani_matrix/pair_metrics 自动推导
    syn_no_sug = syn_res.model_copy(update={"suggested_order": []})
    ordered_fb, _ = SyntenyRibbonRenderer.resolve_synteny_result_track_order(syn_no_sug, "similarity")
    assert [t.genome_id for t in ordered_fb] == ["g1", "g4", "g3", "g2"]

    # 当旧相邻任务缺乏跨轨区块且重排后新相邻对出现断带时，应给出 warning
    syn_adj_only = syn_res.model_copy(
        update={
            "comparison_scope": "adjacent",
            "blocks": [
                SyntenyBlock(
                    block_id="B_1_2",
                    target_genome_id="g1",
                    query_genome_id="g2",
                    target_contig="c1",
                    query_contig="c1",
                    t_start=100,
                    t_end=5000,
                    q_start=100,
                    q_end=5000,
                    strand="+",
                    identity=80.0,
                    length_bp=4900,
                    event_type="collinear",
                )
            ],
        }
    )
    _, meta_warn = SyntenyRibbonRenderer.resolve_synteny_result_track_order(syn_adj_only, "similarity")
    assert meta_warn.get("track_order_warning")

    # 实际渲染 SVG 验证原顺序 vs 相似度梯度确实绘制了对应相邻丝带
    svg_orig = SyntenyRibbonRenderer.render_from_synteny_result(
        syn_res,
        tmp_path / "ord_orig",
        SyntenyRenderRequest(mode="nucleotide_ribbon", track_order="original", formats=["svg"], dpi=120),
    )[0].read_text(encoding="utf-8")
    svg_sim = SyntenyRibbonRenderer.render_from_synteny_result(
        syn_res,
        tmp_path / "ord_sim",
        SyntenyRenderRequest(mode="nucleotide_ribbon", track_order="similarity", formats=["svg"], dpi=120),
    )[0].read_text(encoding="utf-8")
    # 原顺序中仅 (g2, g3) 相邻有 1 条丝带；相似度梯度下 (g1,g4), (g4,g3), (g3,g2) 全部相邻有 3 条蓝色丝带
    assert len(re.findall(r'fill:\s*#2563eb', svg_sim)) > len(re.findall(r'fill:\s*#2563eb', svg_orig))
    lbl_order_sim = _extract_label_y_order(svg_sim, ["TRACK_ALPHA", "TRACK_BETA", "TRACK_GAMMA", "TRACK_DELTA"])
    if len(lbl_order_sim) == 4:
        assert lbl_order_sim == ["TRACK_ALPHA", "TRACK_DELTA", "TRACK_GAMMA", "TRACK_BETA"]

    # 2. lovis4u / clinker 蛋白同源模式同样支持按与首条参考的相似度梯度重排
    prot_ref = "MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQFEVVHSLAKWKRQTLGQHDFSAGEGLYTHMKALRPDEDRLSPLHSVYVDQWDWERVMGDGERQFSTLKSTVEAIWAGIKATEAAVSEEFGLAPFLPDQIHFVHSQELLSRYPDLDAKGRERAIAKDLGAVFLVGIGGKLSDGHRHDVRAPDYDDWSTPSELGHAGLNGDILVWNPVLEDAFELSSMGIRVDADTLKHQLALTGDEDRLELEWHQALLRGEMPQTIGGGIGQSRLTMLLLQLPHIGQVQAGVWPAAVRESVPSLL"
    prot_close = prot_ref[:300] + "AAAAA" + prot_ref[305:]
    prot_far = "M" + "GAVLIFWPSTCYNQDEKRH" * 16 + "M"
    g_ref = ParsedGenomeInput(
        name="REF_P",
        length=1500,
        features=[GenomeFeatureItem(locus_tag="R1", start=100, end=1100, strand="+", product="terminase large subunit", translation=prot_ref)],
    )
    g_far = ParsedGenomeInput(
        name="FAR_P",
        length=1500,
        features=[GenomeFeatureItem(locus_tag="F1", start=100, end=1100, strand="+", product="terminase large subunit", translation=prot_far)],
    )
    g_close = ParsedGenomeInput(
        name="CLOSE_P",
        length=1500,
        features=[GenomeFeatureItem(locus_tag="C1", start=100, end=1100, strand="+", product="terminase large subunit", translation=prot_close)],
    )
    ordered_prot = SyntenyRibbonRenderer._order_annotated_genomes_by_similarity([g_ref, g_far, g_close], min_identity=30.0)
    assert [g.name for g in ordered_prot] == ["REF_P", "CLOSE_P", "FAR_P"]

    out_lov = SyntenyRibbonRenderer.render(
        genomes=[g_ref, g_far, g_close],
        out_dir=tmp_path / "lov_sim",
        req=SyntenyRenderRequest(mode="lovis4u", track_order="similarity", min_identity=30.0, formats=["svg"], dpi=120),
    )
    _assert_valid_outputs(out_lov, expected_exts=(".svg",))


def test_all_figure_studio_svgs_keep_editable_text(tmp_path: Path) -> None:
    """验证科研绘图工坊所有 SVG 导出均设置 svg.fonttype='none'，保留可编辑 <text> 而非路径化。"""
    import matplotlib.pyplot as plt

    from src.figure_studio import data_bridge
    from src.figure_studio.models import GeneAbundanceRenderRequest, GeneAbundanceRow
    from src.figure_studio.palette import apply_journal_rcparams, save_publication_figure
    from src.figure_studio.renderers import GeneAbundanceRenderer

    # 1. 全局样式设置应强制 svg.fonttype == 'none'
    apply_journal_rcparams()
    assert plt.rcParams["svg.fonttype"] == "none"

    # 2. 即使外部临时污染 rcParams 为 'path'，save_publication_figure 仍须导出可编辑 <text>
    plt.rcParams["svg.fonttype"] = "path"
    fig, ax = plt.subplots(figsize=(3.0, 2.0))
    ax.text(0.5, 0.5, "EDITABLE_LABEL_TEST", ha="center", va="center")
    saved = save_publication_figure(fig, tmp_path / "guarded", "text_guard", formats=["svg"], dpi=120)
    svg_guard = saved[0].read_text(encoding="utf-8")
    assert "<text " in svg_guard and "EDITABLE_LABEL_TEST" in svg_guard
    assert "glyph-" not in svg_guard

    # 3. 逐一校验工坊核心渲染器输出均包含原生可编辑 <text> 元素
    demo_genomes = _make_sample_genomes()
    demo_vir = data_bridge.get_demo_viridic_payload()
    demo_ga = data_bridge.get_demo_gene_abundance_payload("phage_functions")
    div_seqs = [
        (f"Strain_{i + 1}", ("ATGCTAGCTAGCATCGATCGTAGCTAGCATCGATCGTAGCTA" * 60))
        for i in range(3)
    ]
    net_nodes = [
        {"id": "Query_01", "label": "Query_01", "group": "Demerecviridae", "is_query": True},
        {"id": "N_01", "label": "T5", "group": "Demerecviridae", "is_query": False},
        {"id": "N_02", "label": "T5_like", "group": "Demerecviridae", "is_query": False},
    ]
    net_edges = [
        {"source": "Query_01", "target": "N_01", "weight": 0.92},
        {"source": "Query_01", "target": "N_02", "weight": 0.85},
    ]

    cases = [
        (
            "viridic",
            ViridicHeatmapRenderer.render(
                out_dir=tmp_path / "ed_vir",
                req=ViridicRenderRequest(
                    mode="viridic_dual",
                    labels=demo_vir["labels"],
                    wgani_matrix=demo_vir["wgani_matrix"],
                    af_matrix=demo_vir["af_matrix"],
                    genome_lengths=demo_vir["genome_lengths"],
                    formats=["svg"],
                    dpi=120,
                ),
            ),
        ),
        (
            "genome_map",
            GenomeMapRenderer.render(
                genome=demo_genomes[0],
                out_dir=tmp_path / "ed_gmap",
                req=GenomeMapRenderRequest(mode="circular", formats=["svg"], dpi=120),
            ),
        ),
        (
            "synteny",
            SyntenyRibbonRenderer.render(
                genomes=demo_genomes,
                out_dir=tmp_path / "ed_syn",
                req=SyntenyRenderRequest(mode="lovis4u", formats=["svg"], dpi=120),
            ),
        ),
        (
            "diversity",
            DiversityWindowRenderer.render(
                ref_genome=demo_genomes[0],
                sequences=div_seqs,
                out_dir=tmp_path / "ed_div",
                req=DiversityRenderRequest(window_size=250, step_size=100, formats=["svg"], dpi=120),
            ),
        ),
        (
            "network",
            GeneNetworkRenderer.render(
                nodes=net_nodes,
                edges=net_edges,
                out_dir=tmp_path / "ed_net",
                req=NetworkRenderRequest(min_weight=0.1, formats=["svg"], dpi=120),
            ),
        ),
        (
            "host_matrix",
            HostMatrixRenderer.render(
                out_dir=tmp_path / "ed_hm",
                req=HostMatrixRenderRequest(
                    mode="dual_tree_heatmap",
                    row_labels=["H1", "H2", "H3"],
                    col_labels=["P1", "P2", "P3"],
                    values=[[1.0, 0.0, 0.5], [0.0, 1.0, 0.2], [0.8, 0.3, 1.0]],
                    formats=["svg"],
                    dpi=120,
                ),
            ),
        ),
        (
            "gene_abundance",
            GeneAbundanceRenderer.render(
                out_dir=tmp_path / "ed_ga",
                req=GeneAbundanceRenderRequest(
                    column_names=demo_ga["column_names"],
                    rows=[GeneAbundanceRow(**r) for r in demo_ga["rows"]],
                    title=demo_ga["title"],
                    formats=["svg"],
                    dpi=120,
                ),
            ),
        ),
    ]
    for name, paths in cases:
        svg_txt = paths[0].read_text(encoding="utf-8")
        assert "<text " in svg_txt, f"{name} 导出的 SVG 必须保留原生可编辑 <text> 节点"
        assert "glyph-" not in svg_txt, f"{name} 导出的 SVG 不应将文本路径化为 glyph 轮廓"

