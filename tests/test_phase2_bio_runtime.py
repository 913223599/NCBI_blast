# -*- coding: utf-8 -*-
"""
Phase 2 Wave 2A (W2.1-Core) 离线单元测试：
全面覆盖 src/core/bio_runtime 公共生信运行时底座各子模块契约、边界条件与架构隔离约束。
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

import numpy as np
import pytest

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BIO_RUNTIME_DIR = PROJECT_ROOT / "src" / "core" / "bio_runtime"


# ---------------------------------------------------------------------------
# 1. wsl_paths.py
# ---------------------------------------------------------------------------
def test_wsl_paths_project_link_and_fallback(tmp_path: Path) -> None:
    from src.core.bio_runtime.wsl_paths import (
        build_wsl_scratch_dir,
        reset_wsl_distro_cache,
        to_wsl_path,
        wsl_get_best_distro,
        wsl_is_available,
    )

    assert callable(wsl_is_available)
    assert callable(wsl_get_best_distro)
    assert callable(reset_wsl_distro_cache)

    mock_root = tmp_path / "project_root"
    sub_file = mock_root / "database" / "phold_db" / "all_phold_structures.index"
    sub_file.parent.mkdir(parents=True, exist_ok=True)
    sub_file.write_text("idx", encoding="utf-8")

    # prefer_project_link=True 且在 project_root 内 -> /ncbi_blast_link/<rel>
    mapped = to_wsl_path(sub_file, prefer_project_link=True, project_root=mock_root)
    assert mapped == "/ncbi_blast_link/database/phold_db/all_phold_structures.index"

    # 若位于 project_root 同级前缀目录（防止前缀误匹配）或 prefer_project_link=False -> 委托 core.wsl_runtime.to_wsl_path
    sibling = tmp_path / "project_root_other" / "a.txt"
    sibling.parent.mkdir(parents=True, exist_ok=True)
    sibling.write_text("x", encoding="utf-8")
    with patch("src.core.bio_runtime.wsl_paths._core_to_wsl_path", return_value="/mnt/d/mock/a.txt") as mock_core:
        res_sibling = to_wsl_path(sibling, prefer_project_link=True, project_root=mock_root)
        assert res_sibling == "/mnt/d/mock/a.txt"
        mock_core.assert_called_once()

    with patch("src.core.bio_runtime.wsl_paths._core_to_wsl_path", return_value="/mnt/d/mock/sub") as mock_core:
        res_no_link = to_wsl_path(sub_file, prefer_project_link=False, project_root=mock_root)
        assert res_no_link == "/mnt/d/mock/sub"
        mock_core.assert_called_once()

    # build_wsl_scratch_dir 清洗非法字符并保证唯一性
    d1 = build_wsl_scratch_dir("phold run!", "sample#01/contig")
    d2 = build_wsl_scratch_dir("phold run!", "sample#01/contig")
    assert d1.startswith("/tmp/ncbi_bio_station/phold_run_sample_01_contig_")
    assert d1 != d2
    assert ".." not in d1
    assert build_wsl_scratch_dir("").startswith("/tmp/ncbi_bio_station/job_")


# ---------------------------------------------------------------------------
# 2. blast_runner.py
# ---------------------------------------------------------------------------
def test_blast_runner_prepare_short_db_and_wsl_fallback(tmp_path: Path) -> None:
    from src.core.bio_runtime.blast_runner import prepare_short_db_target, run_blast_cli

    db_dir = tmp_path / "dir with space"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_prefix = db_dir / "swissprot"

    with patch("src.core.bio_runtime.blast_runner.get_short_path_name", return_value="D:/SHORT~1") as mock_short:
        short_dir, db_name = prepare_short_db_target(db_prefix)
        assert db_name == "swissprot"
        assert str(short_dir).replace("\\", "/") == "D:/SHORT~1"
        mock_short.assert_called_once()

    with pytest.raises(ValueError):
        prepare_short_db_target("")

    # 原生成功时不触发 WSL 回退
    ok_proc = subprocess.CompletedProcess(["blastp", "-version"], 0, stdout="blastp 2.15", stderr="")
    with patch("src.core.bio_runtime.blast_runner.subprocess.run", return_value=ok_proc) as mock_run:
        res = run_blast_cli("blastp", ["-version"], timeout=30.0, wsl_fallback_cmd=["blastp", "-version"])
        assert res.returncode == 0
        assert res.stdout == "blastp 2.15"
        mock_run.assert_called_once()
        kwargs = mock_run.call_args.kwargs
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        assert kwargs["timeout"] == 30.0
        assert "shell" not in kwargs or kwargs["shell"] is False

    # 原生失败且存在 wsl_fallback_cmd + wsl_is_available()=True 时自动回退
    fail_proc = subprocess.CompletedProcess(["blastp", "-query", "a"], 1, stdout="", stderr="space error")
    wsl_ok = subprocess.CompletedProcess(["wsl", "-d", "Ubuntu", "blastp", "-version"], 0, stdout="wsl ok", stderr="")
    with (
        patch("src.core.bio_runtime.blast_runner.subprocess.run", side_effect=[fail_proc, wsl_ok]) as mock_run,
        patch("src.core.bio_runtime.blast_runner.wsl_is_available", return_value=True),
        patch("src.core.bio_runtime.blast_runner.wsl_get_best_distro", return_value="Ubuntu"),
    ):
        res = run_blast_cli(
            "blastp",
            ["-query", "a"],
            cwd=db_dir,
            timeout=60.0,
            wsl_fallback_cmd=["blastp", "-version"],
        )
        assert res.returncode == 0
        assert res.stdout == "wsl ok"
        assert mock_run.call_count == 2
        second_cmd = mock_run.call_args_list[1].args[0]
        assert second_cmd == ["wsl", "-d", "Ubuntu", "blastp", "-version"]

    # 原生异常且无回退时 check=True 抛错
    with patch("src.core.bio_runtime.blast_runner.subprocess.run", side_effect=FileNotFoundError("no blastp")):
        with pytest.raises(FileNotFoundError):
            run_blast_cli("missing_blastp", ["-version"], check=True)


# ---------------------------------------------------------------------------
# 3. phold_adapter.py
# ---------------------------------------------------------------------------
def test_phold_adapter_markers_cmds_and_tsv_parser(tmp_path: Path) -> None:
    from src.core.bio_runtime.phold_adapter import (
        build_phold_proteins_compare_cmd,
        build_phold_proteins_predict_cmd,
        check_phold_db_ready,
        parse_phold_predictions_tsv,
        release_gpu_memory,
    )
    from src.core.bio_db_markers import PHOLD_DB_MARKERS

    assert callable(release_gpu_memory)

    db_dir = tmp_path / "phold_db"
    ready, missing = check_phold_db_ready(db_dir)
    assert ready is False
    assert set(missing) == set(PHOLD_DB_MARKERS)

    db_dir.mkdir(parents=True, exist_ok=True)
    (db_dir / PHOLD_DB_MARKERS[0]).write_text("ok", encoding="utf-8")
    ready2, missing2 = check_phold_db_ready(db_dir)
    assert ready2 is False
    assert PHOLD_DB_MARKERS[0] not in missing2

    for name in PHOLD_DB_MARKERS:
        (db_dir / name).write_text("ok", encoding="utf-8")
    ready3, missing3 = check_phold_db_ready(db_dir)
    assert ready3 is True
    assert missing3 == []

    pred_cmd = build_phold_proteins_predict_cmd(
        "/tmp/in.faa", "/tmp/pred", "/tmp/db", threads=6, cpu_only=True
    )
    assert pred_cmd[:2] == ["phold", "proteins-predict"]
    assert "-i" in pred_cmd and "/tmp/in.faa" in pred_cmd
    assert "-t" in pred_cmd and "6" in pred_cmd
    assert "--cpu" in pred_cmd

    cmp_cmd = build_phold_proteins_compare_cmd(
        "/tmp/in.faa", "/tmp/pred", "/tmp/cmp", "/tmp/db", threads=4, evalue=1e-5
    )
    assert cmp_cmd[:2] == ["phold", "proteins-compare"]
    assert "--predictions_dir" in cmp_cmd and "/tmp/pred" in cmp_cmd
    assert "-e" in cmp_cmd

    tsv_path = tmp_path / "phold_per_cds_predictions.tsv"
    tsv_path.write_text(
        "cds_id\tphrog\tfunction\tproduct\tannotation_confidence\tbitscore\tevalue\tprostt5_confidence\ttophit_protein\n"
        "cds_1\t1234\thead and packaging\tmajor capsid protein\thigh\t245.5\t1e-65\t0.92\tref_1\n"
        "cds_2\tvfdb_99\tmoron, auxiliary metabolic gene and host takeover\themolysin\tmedium\t88.0\t2e-12\t0.81\tref_2\n"
        "cds_3\tNo_PHROG\tunknown function\thypothetical protein\tlow\t0\t1.0\t0.4\t\n",
        encoding="utf-8",
    )
    parsed = parse_phold_predictions_tsv(tsv_path)
    assert "cds_1" in parsed
    assert parsed["cds_1"]["product"] == "major capsid protein"
    assert parsed["cds_1"]["category"] == "head and packaging"
    assert parsed["cds_1"]["phrog_category"] == "head and packaging"
    assert parsed["cds_1"]["phrog"] == "1234"
    assert parsed["cds_1"]["phrog_id"] == "phrog_1234"
    assert parsed["cds_1"]["bitscore"] == pytest.approx(245.5)
    assert parsed["cds_1"]["score"] == pytest.approx(245.5)
    assert parsed["cds_1"]["evalue"] == pytest.approx(1e-65)
    assert parsed["cds_1"]["prostt5_confidence"] == pytest.approx(0.92)
    assert parsed["cds_1"]["source_type"] == "phrog"

    assert "cds_2" in parsed
    assert parsed["cds_2"]["source_type"] == "vfdb"
    assert "cds_3" not in parsed


# ---------------------------------------------------------------------------
# 4. phrog_catalog.py
# ---------------------------------------------------------------------------
def test_core_phrog_catalog_loading_lookup_and_cache(tmp_path: Path) -> None:
    from src.core.bio_runtime.phrog_catalog import (
        CorePhrogCatalog,
        clear_core_phrog_catalog_cache,
        get_core_phrog_catalog,
    )

    clear_core_phrog_catalog_cache()
    phrog_tsv = tmp_path / "phrog_annot_v4.tsv"
    phold_tsv = tmp_path / "phold_annots_updated.tsv"
    phrog_tsv.write_text(
        "phrog\tcolor\tannot\tcategory\n"
        "10\tblue\tterminase large subunit\thead and packaging\n"
        "20\tgrey\tNA\tunknown function\n"
        "phrog_30\tred\tNA\ttail\n",
        encoding="utf-8",
    )
    phold_tsv.write_text(
        "phrog\tfunction\tproduct\n"
        "30\ttail\ttail fiber protein\n"
        "40\tlysis\tNA\n",
        encoding="utf-8",
    )

    cat1 = get_core_phrog_catalog(phrog_tsv, phold_tsv)
    cat2 = get_core_phrog_catalog(phrog_tsv, phold_tsv)
    assert cat1 is cat2
    assert isinstance(cat1, CorePhrogCatalog)

    assert cat1.get_entry("10") == ("head and packaging", "terminase large subunit")
    assert cat1.get_entry("phrog_10") == ("head and packaging", "terminase large subunit")
    assert cat1.get_entry("20") == ("unknown function", "")
    assert cat1.get_entry("30") == ("tail", "tail fiber protein")
    assert cat1.get_entry("missing") == ("", "")

    hits = cat1.find_by_annot_keyword("Terminase Large")
    assert "phrog_10" in hits
    assert len(hits) == 1

    tuple_map = cat1.to_tuple_map()
    assert tuple_map["phrog_10"] == ("head and packaging", "terminase large subunit")
    assert tuple_map["phrog_20"] == ("unknown function", "")
    clear_core_phrog_catalog_cache()


# ---------------------------------------------------------------------------
# 5. upgma.py
# ---------------------------------------------------------------------------
def test_upgma_distance_and_similarity_edge_and_cluster_cases() -> None:
    from src.core.bio_runtime.upgma import (
        upgma_cluster_from_distance,
        upgma_cluster_from_similarity,
    )

    # n == 0
    r0 = upgma_cluster_from_distance([], [])
    assert r0["ordered_indices"] == []
    assert r0["ordered_labels"] == []
    assert r0["linkage_matrix"] == []
    assert r0["merge_steps"] == []
    assert r0["tree_dict"] is None
    assert r0["newick"] == ";"

    # n == 1
    r1 = upgma_cluster_from_distance([[0.0]], ["phage_A"])
    assert r1["ordered_indices"] == [0]
    assert r1["ordered_labels"] == ["phage_A"]
    assert r1["linkage_matrix"] == []
    assert r1["tree_dict"]["name"] == "phage_A"
    assert r1["tree_dict"]["count"] == 1
    assert r1["newick"].endswith(";")

    # n == 2
    r2 = upgma_cluster_from_distance([[0.0, 4.0], [4.0, 0.0]], ["A", "B"])
    assert r2["ordered_indices"] == [0, 1]
    assert r2["ordered_labels"] == ["A", "B"]
    assert len(r2["linkage_matrix"]) == 1
    assert r2["linkage_matrix"][0] == [0.0, 1.0, 4.0, 2.0]
    assert r2["tree_dict"]["count"] == 2
    assert r2["tree_dict"]["height"] == pytest.approx(2.0)
    assert "(A:2.000000,B:2.000000);" == r2["newick"]

    # n == 4
    dist4 = np.array(
        [
            [0.0, 2.0, 10.0, 10.0],
            [2.0, 0.0, 10.0, 10.0],
            [10.0, 10.0, 0.0, 4.0],
            [10.0, 10.0, 4.0, 0.0],
        ],
        dtype=float,
    )
    r4 = upgma_cluster_from_distance(dist4, ["A", "B", "C", "D"], use_gpu=False)
    assert len(r4["linkage_matrix"]) == 3
    assert len(r4["merge_steps"]) == 3
    assert set(r4["ordered_labels"]) == {"A", "B", "C", "D"}
    assert r4["tree_dict"]["count"] == 4
    assert r4["linkage_matrix"][0][:2] == [0.0, 1.0]
    assert r4["linkage_matrix"][1][:2] == [2.0, 3.0]
    assert r4["linkage_matrix"][2][2] == pytest.approx(10.0)
    assert r4["linkage_matrix"][2][3] == 4.0
    assert r4["newick"].startswith("(") and r4["newick"].endswith(";")

    # 非法维度抛出标准 ValueError
    with pytest.raises(ValueError):
        upgma_cluster_from_distance([[0.0, 1.0]], ["A", "B"])
    with pytest.raises(ValueError):
        upgma_cluster_from_distance([[0.0, 1.0], [1.0, 0.0]], ["A"])
    with pytest.raises(ValueError):
        upgma_cluster_from_distance([[0.0, np.nan], [np.nan, 0.0]], ["A", "B"])

    # similarity 包装
    sim = {
        "S1": {"S1": 100.0, "S2": 96.0, "S3": 10.0},
        "S2": {"S1": 96.0, "S2": 100.0, "S3": 10.0},
        "S3": {"S1": 10.0, "S2": 10.0, "S3": None},
    }
    ordered, sim_res = upgma_cluster_from_similarity(sim, ["S1", "S2", "S3"])
    assert set(ordered) == {"S1", "S2", "S3"}
    assert len(sim_res["linkage_matrix"]) == 2
    assert sim_res["ordered_labels"] == ordered


# ---------------------------------------------------------------------------
# 6. ictv_thresholds.py
# ---------------------------------------------------------------------------
def test_ictv_thresholds_and_ortho_classification() -> None:
    from src.core.bio_runtime.ictv_thresholds import (
        ICTV_GENUS_AMBIGUOUS_MARGIN,
        ICTV_GENUS_ANI_THRESHOLD,
        ICTV_MOSAIC_ALIGNED_ANI,
        ICTV_MOSAIC_MIN_AF,
        ICTV_SPECIES_ANI_THRESHOLD,
        ORTHO_AAI_GENUS_AF,
        ORTHO_AAI_GENUS_THRESHOLD,
        ORTHO_AAI_SPECIES_AF,
        ORTHO_ANI_GENUS_AF,
        ORTHO_ANI_SPECIES_AF,
        classify_ictv_threshold,
        classify_ortho_pair,
    )

    assert ICTV_SPECIES_ANI_THRESHOLD == 95.0
    assert ICTV_GENUS_ANI_THRESHOLD == 70.0
    assert ICTV_GENUS_AMBIGUOUS_MARGIN == 5.0
    assert ICTV_MOSAIC_MIN_AF == 50.0
    assert ICTV_MOSAIC_ALIGNED_ANI == 80.0
    assert ORTHO_ANI_SPECIES_AF == 85.0
    assert ORTHO_ANI_GENUS_AF == 20.0
    assert ORTHO_AAI_GENUS_THRESHOLD == 65.0
    assert ORTHO_AAI_SPECIES_AF == 80.0
    assert ORTHO_AAI_GENUS_AF == 25.0

    sp = classify_ictv_threshold(96.2, 90.0, 91.0, 97.5)
    assert sp["status"] == "same_species"
    assert sp["mosaic_warning"] is False

    gen = classify_ictv_threshold(80.0, 60.0, 75.0, 88.0)
    assert gen["status"] == "same_genus_new_species"
    assert gen["mosaic_warning"] is False

    amb = classify_ictv_threshold(72.0, 30.0, 60.0, 85.0)
    assert amb["status"] == "genus_boundary_ambiguous"
    assert amb["mosaic_warning"] is True

    nov = classify_ictv_threshold(40.0, 10.0, 12.0, 60.0)
    assert nov["status"] == "novel_genus_candidate"
    assert nov["mosaic_warning"] is False

    assert "Same Species" in classify_ortho_pair(96.0, 90.0)
    assert "Same Genus" in classify_ortho_pair(75.0, 30.0)
    assert "Distinct Genus" in classify_ortho_pair(75.0, 10.0)
    assert "Same Genus" in classify_ortho_pair(
        66.0,
        30.0,
        genus_threshold=ORTHO_AAI_GENUS_THRESHOLD,
        species_af=ORTHO_AAI_SPECIES_AF,
        genus_af=ORTHO_AAI_GENUS_AF,
    )


# ---------------------------------------------------------------------------
# 7. category_classifier.py
# ---------------------------------------------------------------------------
def test_category_classifier_rules_and_edge_cases() -> None:
    from src.core.bio_runtime.category_classifier import (
        clean_product_text,
        infer_category,
        is_generic_hypothetical,
        is_unannotated,
    )

    assert clean_product_text(None) == "hypothetical protein"
    assert clean_product_text("  'putative%20phage%20protein'  ") == "hypothetical protein"
    assert clean_product_text("major%20capsid%20protein") == "major capsid protein"

    assert is_generic_hypothetical("uncharacterized phage protein") is True
    assert is_generic_hypothetical("major capsid protein") is False

    # gp\d+ 含未表征蛋白与 DUF 家族均识别为未注释
    assert is_unannotated("gp42 hypothetical protein") is True
    assert is_unannotated("gp12.1 uncharacterized protein") is True
    assert is_unannotated("DUF1234 domain-containing protein") is True
    assert is_unannotated("endolysin") is False

    assert infer_category("gp42 hypothetical protein") == "Hypothetical"
    assert infer_category("baseplate hub subunit and tail lysozyme") == "Tail & Host Interaction"
    assert infer_category("internal virion protein with endolysin domain") == "Head & Packaging"
    assert infer_category("endolysin") == "Lysis"
    assert infer_category("site-specific integrase") == "Integration & Excision"
    # heat capacity 伪词排除规则
    assert infer_category("heat capacity regulator") != "Transcription & Regulation"
    assert infer_category("transcriptional regulator") == "Transcription & Regulation"
    assert infer_category("DNA polymerase I") == "Replication & Repair"
    assert infer_category("anti-CRISPR AcrIIA4") == "Defense & Host Interaction"
    assert infer_category("thymidylate synthase") == "Metabolism & AMG"
    assert infer_category("novel globular protein", notes="category: tail") == "Tail & Host Interaction"
    assert infer_category("novel globular protein") == "Other Functional"


# ---------------------------------------------------------------------------
# 8. 静态架构隔离检查：src/core/bio_runtime 严禁引用任何上层包与禁用 API
# ---------------------------------------------------------------------------
def test_bio_runtime_layer_purity_and_static_hygiene() -> None:
    forbidden_pkgs = {"utils", "backend", "analysis", "assembly", "blast", "phylo", "workbench"}
    py_files = sorted(BIO_RUNTIME_DIR.glob("*.py"))
    expected_modules = {
        "__init__.py",
        "blast_runner.py",
        "category_classifier.py",
        "gpu_lease.py",
        "ictv_thresholds.py",
        "phold_adapter.py",
        "phrog_catalog.py",
        "upgma.py",
        "wsl_paths.py",
    }
    assert expected_modules.issubset({p.name for p in py_files})

    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    second = alias.name.split(".")[1] if len(alias.name.split(".")) > 1 else ""
                    assert top not in forbidden_pkgs and second not in forbidden_pkgs, f"{py_file}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                parts = node.module.split(".")
                if node.level == 0:
                    assert parts[0] not in forbidden_pkgs and (len(parts) < 2 or parts[1] not in forbidden_pkgs)
            elif isinstance(node, ast.ExceptHandler):
                assert node.type is not None, f"禁止 bare except: {py_file}:{node.lineno}"

    # 确认 PureWindowsPath mock 测试路径未遗漏导入检查
    assert PureWindowsPath("D:/a").name == "a"
