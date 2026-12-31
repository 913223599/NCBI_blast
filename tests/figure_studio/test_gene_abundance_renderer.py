# -*- coding: utf-8 -*-
"""
基因类别丰度分面条形图（GeneAbundanceRenderer）与 FastAPI 路由回归测试。
"""
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.text as mtext
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.figure_studio import data_bridge
from src.figure_studio.models import (
    GeneAbundanceRenderRequest,
    GeneAbundanceRow,
    GenomeFeatureItem,
    ParsedGenomeInput,
)
from src.figure_studio.renderers.gene_abundance_renderer import (
    GeneAbundanceRenderer,
    _build_gene_abundance_figure,
)

pytestmark = pytest.mark.offline


def _assert_valid_outputs(
    paths: list[Path],
    expected_exts: tuple[str, ...] = (".pdf", ".svg", ".png"),
) -> dict[str, Path]:
    by_ext = {p.suffix.lower(): p for p in paths}
    for ext in expected_exts:
        assert ext in by_ext, f"Missing output {ext}"
        assert by_ext[ext].is_file() and by_ext[ext].stat().st_size > 100
    if ".pdf" in by_ext:
        assert by_ext[".pdf"].read_bytes().startswith(b"%PDF")
    if ".png" in by_ext:
        assert by_ext[".png"].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    if ".svg" in by_ext:
        assert "<svg" in by_ext[".svg"].read_text(encoding="utf-8").lower()
    return by_ext


def _make_annotated_phages() -> list[ParsedGenomeInput]:
    defs = [
        ("z4-27", [("major capsid protein", "head and packaging", 9), ("tail fiber protein", "tail", 20), ("DNA polymerase", "DNA, RNA and nucleotide metabolism", 8), ("endolysin", "lysis", 6), ("hypothetical protein", "unknown function", 12)]),
        ("k13-2", [("major capsid protein", "head and packaging", 10), ("tail fiber protein", "tail", 12), ("DNA polymerase", "DNA, RNA and nucleotide metabolism", 9), ("endolysin", "lysis", 3), ("hypothetical protein", "unknown function", 8)]),
        ("3-12", [("major capsid protein", "head and packaging", 24), ("tail fiber protein", "tail", 31), ("DNA polymerase", "DNA, RNA and nucleotide metabolism", 33), ("endolysin", "lysis", 11), ("hypothetical protein", "unknown function", 15)]),
    ]
    genomes: list[ParsedGenomeInput] = []
    for gname, specs in defs:
        feats: list[GenomeFeatureItem] = []
        cursor = 100
        idx = 1
        for prod, cat, count in specs:
            for k in range(count):
                feats.append(
                    GenomeFeatureItem(
                        locus_tag=f"{gname}_{idx:03d}",
                        start=cursor,
                        end=cursor + 300,
                        strand="+",
                        feature_type="CDS",
                        product=f"{prod} {k + 1}" if prod != "hypothetical protein" else prod,
                        category=cat,
                    )
                )
                cursor += 350
                idx += 1
        genomes.append(ParsedGenomeInput(name=gname, sequence="ATGC" * 500, length=cursor + 100, features=feats))
    return genomes


def test_parse_gene_abundance_csv_grouped_and_ungrouped() -> None:
    grouped_csv = (
        "Ontology,Term,GO Number,Gene Number\n"
        "biological process,metabolic process,217,\"1,043\"\n"
        "biological process,cellular process,135,452\n"
        "molecular function,antioxidant activity,12,140\n"
    )
    cols, rows = data_bridge.parse_gene_abundance_csv(grouped_csv)
    assert cols == ["GO Number", "Gene Number"]
    assert len(rows) == 3
    assert rows[0].group == "biological process"
    assert rows[0].term == "metabolic process"
    assert rows[0].values == [217.0, 1043.0]
    assert rows[2].group == "molecular function"
    assert rows[2].term == "antioxidant activity"

    # 无分组列的多样本丰度表（对应 Pharokka 基因功能分类统计表）
    ungrouped_tsv = (
        "功能分类\tz4-27\tk13-2\t3-12\n"
        "头部与包装\t9\t10\t24\n"
        "尾部与宿主相互作用\t20\t12\t31\n"
        "裂解相关\t6\t3\t11\n"
        "合计\t35\t25\t66\n"
    )
    cols2, rows2 = data_bridge.parse_gene_abundance_csv(ungrouped_tsv)
    assert cols2 == ["z4-27", "k13-2", "3-12"]
    # 合计/Total 汇总行应被自动忽略，避免压扁各功能分类条形
    assert [r.term for r in rows2] == ["头部与包装", "尾部与宿主相互作用", "裂解相关"]
    assert rows2[1].values == [20.0, 12.0, 31.0]


def test_build_gene_abundance_from_genomes_multi_and_single() -> None:
    phages = _make_annotated_phages()

    # 多样本：按功能分类聚合，每列为一个样本
    cols_multi, rows_multi, title_multi, _ = data_bridge.build_gene_abundance_from_genomes(
        phages, granularity="category", include_hypothetical=False
    )
    assert cols_multi == ["z4-27", "k13-2", "3-12"]
    assert all("unknown" not in r.term.lower() and "hypothetical" not in r.term.lower() for r in rows_multi)
    tail_row = next(r for r in rows_multi if "tail" in r.term.lower())
    assert tail_row.values == [20.0, 12.0, 31.0]
    assert "3" in title_multi or "Abundance" in title_multi

    # 单样本：生成双指标分面（Unique Products & Gene Count）
    cols_single, rows_single, _, _ = data_bridge.build_gene_abundance_from_genomes(
        [phages[0]], granularity="category", include_hypothetical=True
    )
    assert len(cols_single) == 2
    assert len(rows_single) >= 4
    assert any(r.values[1] == 20.0 for r in rows_single if "tail" in r.term.lower())


def test_gene_abundance_renderer_example_style_and_highlights(tmp_path: Path) -> None:
    demo = data_bridge.get_demo_gene_abundance_payload("go_distribution")
    req = GeneAbundanceRenderRequest(
        column_names=demo["column_names"],
        rows=[GeneAbundanceRow(**r) for r in demo["rows"]],
        highlight_terms=demo["highlight_terms"],
        x_scale_mode="free",
        sort_mode="primary_desc",
        show_values=True,
        show_row_strips=True,
        x_label="Number",
        title=demo["title"],
        palette="nature",
        formats=["pdf", "svg", "png"],
        dpi=150,
    )

    fig = _build_gene_abundance_figure(req)
    all_texts = list(fig.findobj(mtext.Text))
    text_values = [t.get_text() for t in all_texts]
    assert "GO Number" in text_values
    assert "Gene Number" in text_values
    assert "biological process" in text_values
    assert "molecular function" in text_values
    assert "cellular component" in text_values
    assert "217" in text_values
    assert "1043" in text_values

    # 验证高亮条目 antioxidant activity 使用醒目红色
    hl_text = next((t for t in all_texts if t.get_text() == "antioxidant activity"), None)
    assert hl_text is not None
    assert str(hl_text.get_color()).lower() in ("#dc2626", "#e11d48", "#d62728", "#b91c1c")
    plt.close(fig)

    paths = GeneAbundanceRenderer.render(out_dir=tmp_path / "go_demo", req=req)
    by_ext = _assert_valid_outputs(paths)
    svg_txt = by_ext[".svg"].read_text(encoding="utf-8")
    assert "<text " in svg_txt and "biological process" in svg_txt
    assert "glyph-" not in svg_txt


def test_gene_abundance_palettes_and_shared_scale(tmp_path: Path) -> None:
    demo = data_bridge.get_demo_gene_abundance_payload("phage_functions")
    svg_hashes: set[str] = set()
    for pal in ("nature", "lancet", "okabe_ito", "monochrome"):
        req = GeneAbundanceRenderRequest(
            column_names=demo["column_names"],
            rows=[GeneAbundanceRow(**r) for r in demo["rows"]],
            x_scale_mode="shared",
            palette=pal,  # type: ignore[arg-type]
            title=demo["title"],
            formats=["svg"],
            dpi=120,
        )
        paths = GeneAbundanceRenderer.render(out_dir=tmp_path / f"pal_{pal}", req=req)
        svg_hashes.add(paths[0].read_text(encoding="utf-8"))
    assert len(svg_hashes) == 4, "4 套期刊色板应输出可区分的 SVG 图形"


def test_gene_abundance_route_demo_table_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.routes.figure_studio import router

    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: tmp_path / "figure_studio")
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    # 1. 示例图模式
    r_demo = client.post(
        "/api/figure-studio/render/gene-abundance",
        json={
            "use_demo": True,
            "demo_preset": "go_distribution",
            "formats": ["svg", "png"],
            "dpi": 120,
        },
    )
    assert r_demo.status_code == 200
    body = r_demo.json()
    assert body["tool_id"] == "gene_abundance"
    assert body["metadata"]["is_demo"] is True
    assert len(body["figures"]) == 2

    # 2. 自定义表格模式 + 高亮词
    csv_payload = (
        "Group,Category,z4-27,k13-2,3-12\n"
        "Structural,Head & Packaging,9,10,24\n"
        "Structural,Tail & Host Interaction,20,12,31\n"
        "Lysis,Lysis Related,6,3,11\n"
    )
    r_csv = client.post(
        "/api/figure-studio/render/gene-abundance",
        json={
            "source_mode": "table",
            "table_csv": csv_payload,
            "highlight_terms": ["Tail & Host Interaction"],
            "x_scale_mode": "shared",
            "title": "Phage Functional Gene Abundance",
            "formats": ["svg"],
            "dpi": 120,
        },
    )
    assert r_csv.status_code == 200
    assert r_csv.json()["metadata"]["row_count"] == 3
    assert r_csv.json()["metadata"]["col_count"] == 3

    # 3. 缺输入应返回 400
    r_bad = client.post(
        "/api/figure-studio/render/gene-abundance",
        json={"source_mode": "table", "formats": ["svg"]},
    )
    assert r_bad.status_code == 400
