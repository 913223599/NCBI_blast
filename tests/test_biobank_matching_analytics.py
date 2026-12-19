# -*- coding: utf-8 -*-
"""配型矩阵/覆盖度的属表与多物种过滤测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _seed(store) -> None:
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
            },
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h2",
                "host_name": "SMBS0002",
                "host_species": "沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h3",
                "host_name": "SMBS0003",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "+++",
                "lysis_score": 4,
            },
        ]
    )


def test_matrix_supports_multi_species_filter_and_genus_metadata(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    _seed(store)

    full = build_matching_matrix(store)
    assert full["available_species"] == ["沙门氏菌", "肠道沙门氏菌"]
    assert full["species_genera"]["沙门氏菌"] == "SMBS"
    assert full["species_host_counts"]["沙门氏菌"] == 2

    only_one = build_matching_matrix(store, host_species="沙门氏菌")
    assert len(only_one["col_ids"]) == 2

    both = build_matching_matrix(store, host_species="沙门氏菌,肠道沙门氏菌")
    assert len(both["col_ids"]) == 3
    assert both["species_genera"]["肠道沙门氏菌"] == "SMBS"


def test_coverage_supports_multi_species_and_exposes_genus(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import compute_coverage_and_set_cover

    store = None
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    _seed(store)

    report = compute_coverage_and_set_cover(store, host_species="肠道沙门氏菌,沙门氏菌")
    assert report["total_hosts"] == 3
    assert report["species_genera"]["沙门氏菌"] == "SMBS"
    genera = {row["species"]: row["genus_code"] for row in report["species_breakdown"]}
    assert genera["肠道沙门氏菌"] == "SMBS"

    filtered = compute_coverage_and_set_cover(store, host_species="肠道沙门氏菌")
    assert filtered["total_hosts"] == 1

def test_matrix_sorts_rows_and_columns_naturally_without_clustering(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p10",
                "phage_name": "SMPS0010",
                "host_strain_id": "h10",
                "host_name": "SMBS0010",
                "host_species": "沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h2",
                "host_name": "SMBS0002",
                "host_species": "沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
            },
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
            },
        ]
    )

    matrix = build_matching_matrix(store)
    assert matrix["row_labels"] == ["SMPS0001", "SMPS0002", "SMPS0010"]
    assert matrix["col_labels"] == ["SMBS0001", "SMBS0002", "SMBS0010"]
    # 值仍与排序后的行列对齐
    assert matrix["values"][0][0] == 0
    assert matrix["values"][2][2] == 3

def test_row_clustering_reorders_on_distinct_profiles(tmp_path: Path) -> None:
    """行聚类应按裂解谱重排噬菌体行（与自然顺序不同），并返回 Newick。"""
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    patterns = {
        "p1": [5, 5, 0, 0],
        "p2": [0, 0, 5, 5],
        "p3": [5, 0, 5, 0],
    }
    items = []
    for pid, values in patterns.items():
        for idx, value in enumerate(values):
            items.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": pid.upper(),
                    "host_strain_id": f"h{idx}",
                    "host_name": f"H{idx}",
                    "host_species": "种A",
                    "lysis_score": value,
                    "spot_grade": "CL" if value == 5 else "-",
                }
            )
    store.upsert_assays_batch(items)

    plain = build_matching_matrix(store)
    clustered = build_matching_matrix(store, cluster_rows=True)
    assert clustered["row_newick"]
    assert clustered["row_labels"] != plain["row_labels"]
    assert set(clustered["row_labels"]) == set(plain["row_labels"])
    # 行重排后数值跟随标签对齐：P2 的整行应全为 5/5 在后两列
    p2_idx = clustered["row_labels"].index("P2")
    assert clustered["values"][p2_idx] == [0, 0, 5, 5]


def test_species_genus_uses_standard_code_majority_and_ignores_free_text_prefix(tmp_path: Path) -> None:
    """外源自由命名不应被截取前 2-6 字母冒充属码，同物种应按有效标准属码众数归类。"""
    from src.backend.services.biobank.matching_analytics import build_matching_matrix, compute_coverage_and_set_cover
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "Vibrio-01", "host_species": "副溶血弧菌", "lysis_score": 3},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "HJBV0001", "host_species": "副溶血弧菌", "lysis_score": 4},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "HJBV0002", "host_species": "副溶血弧菌", "lysis_score": 5},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "Ecoli-K12", "host_species": "大肠杆菌", "lysis_score": 2},
        ]
    )

    matrix = build_matching_matrix(store)
    assert matrix["species_genera"]["副溶血弧菌"] == "HJBV"
    assert matrix["species_genera"]["大肠杆菌"] == "其他"

    cov = compute_coverage_and_set_cover(store)
    assert cov["species_genera"]["副溶血弧菌"] == "HJBV"
    assert cov["species_genera"]["大肠杆菌"] == "其他"


def test_species_filter_handles_species_names_containing_commas(tmp_path: Path) -> None:
    """包含英文逗号的物种名在单选与 JSON 数组多选下均应精确命中。"""
    import json

    from src.backend.services.biobank.matching_analytics import build_matching_matrix, compute_coverage_and_set_cover
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    sp_comma = "Vibrio sp., strain X"
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "HJBV0001", "host_species": sp_comma, "lysis_score": 5},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "SMBS0001", "host_species": "沙门氏菌", "lysis_score": 4},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "QDBA0001", "host_species": "嗜水气单胞菌", "lysis_score": 3},
        ]
    )

    single = build_matching_matrix(store, host_species=sp_comma)
    assert single["col_labels"] == ["HJBV0001"]

    multi_json = json.dumps([sp_comma, "沙门氏菌"], ensure_ascii=False)
    multi = build_matching_matrix(store, host_species=multi_json)
    assert set(multi["col_labels"]) == {"HJBV0001", "SMBS0001"}

    cov = compute_coverage_and_set_cover(store, host_species=multi_json)
    assert cov["total_hosts"] == 2


def test_set_cover_replicate_mean_redundancy_pruning_and_tie_break(tmp_path: Path) -> None:
    """验证复孔均值判阳、0分不判阳、冗余子集回剪、按新增宿主均分打破平局与平替株输出。"""
    from src.backend.services.biobank.matching_analytics import compute_coverage_and_set_cover
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    # 1. 复孔假阳性测试：P_NOISE 对 H_NOISE 做了 3 次复孔 (0, 0, 2 -> 均值 0.67 < 2)，不应判阳
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p_noise", "phage_name": "P_NOISE", "host_name": "HJBV0099", "host_species": "溶藻弧菌", "lysis_score": 0, "replicate_index": 1},
            {"phage_sample_id": "p_noise", "phage_name": "P_NOISE", "host_name": "HJBV0099", "host_species": "溶藻弧菌", "lysis_score": 0, "replicate_index": 2},
            {"phage_sample_id": "p_noise", "phage_name": "P_NOISE", "host_name": "HJBV0099", "host_species": "溶藻弧菌", "lysis_score": 2, "replicate_index": 3},
        ]
    )
    cov_noise = compute_coverage_and_set_cover(store, min_lysis_score=2)
    assert cov_noise["covered_hosts_count"] == 0
    assert cov_noise["recommended_set"]["steps"] == []

    # min_lysis_score=0 也不应把纯 0 分阴性判为阳性
    cov_zero_thresh = compute_coverage_and_set_cover(store, min_lysis_score=0)
    assert cov_zero_thresh["covered_hosts_count"] == 1  # 均值 0.67 > 0 有效

    # 2. 冗余回剪 + 增益均分平局测试（新库）
    store2 = MatchingStore(db_path=tmp_path / "strain2.db")
    # P_EARLY 覆盖 {H1, H2, H3, H4}（4株，但均分仅 2）
    # P_LEFT  覆盖 {H1, H2, H5, H6}（4株，均分 5）
    # P_RIGHT 覆盖 {H3, H4, H7, H8}（4株，均分 5）
    # 若某场景先选 P_EARLY 再选 P_LEFT 与 P_RIGHT，P_EARLY 被完全覆盖应被回剪；
    # 此处强制让 P_EARLY 多覆盖 H9 但不覆盖 H5..H8？不对，经典构造：
    # P_EARLY 覆盖 H1,H2,H3 (3株), P_A 覆盖 H1,H4 (2株), P_B 覆盖 H2,H5 (2株), P_C 覆盖 H3,H6 (2株)
    # 贪心先选 P_EARLY(3)，再选 P_A(1:H4), P_B(1:H5), P_C(1:H6)，此时 {P_A,P_B,P_C} 已覆盖全部 H1..H6，P_EARLY 冗余应被回剪！
    records = []
    def _add(pid: str, pname: str, hosts: list[str], score: int, species: str = "溶藻弧菌") -> None:
        for h in hosts:
            records.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": pname,
                    "host_name": h,
                    "host_species": species,
                    "lysis_score": score,
                }
            )

    _add("p_early", "P_EARLY", ["HJBV0001", "HJBV0002", "HJBV0003"], 3)
    _add("p_a", "P_A", ["HJBV0001", "HJBV0004"], 5)
    _add("p_a_alt", "P_A_ALT", ["HJBV0001", "HJBV0004"], 4)  # 低分株不得替代 5 分最优株
    _add("p_a_same", "P_A_SAME", ["HJBV0001", "HJBV0004"], 5)  # 同为 5 分的无损平替株
    _add("p_b", "P_B", ["HJBV0002", "HJBV0005"], 5)
    _add("p_c", "P_C", ["HJBV0003", "HJBV0006"], 5)
    # 额外给 P_A 塞入大量 0 分宿主，验证平局比较优先新增宿主均分而不被全库 0 分稀释
    _add("p_a", "P_A", ["HJBV0010", "HJBV0011", "HJBV0012", "HJBV0013"], 0)
    # 加一株不同属宿主，验证跨属提示
    _add("p_c", "P_C", ["SMBS0001"], 0, species="沙门氏菌")

    store2.upsert_assays_batch(records)
    cov2 = compute_coverage_and_set_cover(store2, min_lysis_score=2)
    rec = cov2["recommended_set"]
    chosen = set(rec["phage_ids"])
    assert "p_early" not in chosen  # 低分冗余株不会入选
    assert "p_a_alt" not in chosen
    assert chosen == {"p_a", "p_b", "p_c"} or chosen == {"p_a_same", "p_b", "p_c"}
    assert rec["total_covered"] == 6
    assert cov2["cross_genus_warning"] is True

    # 5 分平替株出现在 alternatives 中，4 分低分株不得作为无损平替
    step_a = next(s for s in rec["steps"] if s["phage_sample_id"] in {"p_a", "p_a_same"})
    assert step_a["gain_mean_lysis_score"] == 5.0
    alt_ids = {alt["phage_sample_id"] for alt in step_a["alternatives"]}
    assert "p_a_alt" not in alt_ids
    assert ("p_a_same" in alt_ids) or ("p_a" in alt_ids)


def test_best_effect_set_cover_maximizes_breadth_and_best_score_dropping_score_one(tmp_path: Path) -> None:
    """最佳效果全覆盖 (≥2分)：仅看点滴裂解分、舍弃 1 分及以下、不设株数上限且每株宿主均命中全库最高分。"""
    from src.backend.services.biobank.matching_analytics import compute_coverage_and_set_cover
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    records: list[dict[str, object]] = []

    def _add(pid: str, pname: str, host: str, score: int, species: str = "溶藻弧菌") -> None:
        records.append(
            {
                "phage_sample_id": pid,
                "phage_name": pname,
                "host_name": host,
                "host_species": species,
                "lysis_score": score,
            }
        )

    # P_WIDE: 宽谱但都是 2 分（加 1 分和 0 分）
    _add("p_wide", "P_WIDE", "H1", 2)
    _add("p_wide", "P_WIDE", "H2", 2)
    _add("p_wide", "P_WIDE", "H3", 2)
    _add("p_wide", "P_WIDE", "H4", 1)
    _add("p_wide", "P_WIDE", "H5", 0)

    # P_STRONG_1 与同效无损平替 P_STRONG_1_ALT: H1/H2 均为 4 分
    _add("p_s1", "P_STRONG_1", "H1", 4)
    _add("p_s1", "P_STRONG_1", "H2", 4)
    _add("p_s1_alt", "P_STRONG_1_ALT", "H1", 4)
    _add("p_s1_alt", "P_STRONG_1_ALT", "H2", 4)

    # P_STRONG_2: 对 H2 仅 3 分（未达全库最高 4 分），对 H3 达 5 分
    _add("p_s2", "P_STRONG_2", "H2", 3)
    _add("p_s2", "P_STRONG_2", "H3", 5)

    # P_ONLY_TWO: 对 H6 最高仅 2 分，仅在 >=2 档纳入
    _add("p_two", "P_ONLY_TWO", "H6", 2)

    # P_ONLY_THREE: 对 H8 最高恰好 3 分，在 >=2 与 >=3 档纳入，在 >=4 档剔除
    _add("p_three", "P_ONLY_THREE", "H8", 3)

    # P_ONLY_EOP: 对 H7 仅 EOP 无点滴分，按“只看点滴裂解分”应排除
    records.append(
        {
            "phage_sample_id": "p_eop",
            "phage_name": "P_ONLY_EOP",
            "host_name": "H7",
            "host_species": "溶藻弧菌",
            "assay_type": "eop",
            "spot_grade": "",
            "lysis_score": 0,
            "eop": 0.5,
        }
    )

    store.upsert_assays_batch(records)

    # recommended_set 始终等于对应底线的最优效果最大覆盖组合（不再提供最简覆盖）
    cov_t3 = compute_coverage_and_set_cover(store, min_lysis_score=3, min_eop=0.01)
    best_sets = cov_t3["best_effect_sets"]
    assert set(best_sets.keys()) == {"2", "3", "4"}
    assert cov_t3["best_effect_set"] == best_sets["2"]
    assert cov_t3["recommended_set"] == best_sets["3"]

    best_2 = best_sets["2"]
    assert best_2["min_score_floor"] == 2
    assert best_2["metric"] == "lysis_score"
    assert best_2["total_covered"] == 5
    assert best_2["refractory_hosts_count"] == 3
    assert best_2["score_tier_counts"] == {"5": 1, "4": 2, "3": 1, "2": 1}
    assert best_2["mean_best_lysis_score"] == 3.6

    chosen_2 = set(best_2["phage_ids"])
    assert "p_wide" not in chosen_2
    assert "p_eop" not in chosen_2
    assert "p_s2" in chosen_2
    assert "p_two" in chosen_2
    assert "p_three" in chosen_2
    assert ("p_s1" in chosen_2) or ("p_s1_alt" in chosen_2)

    # 核对每株命中宿主的最高分与平替株（P_WIDE 未达 4 分不得进入平替）
    covered_scores = {
        entry["host_name"]: entry["best_score"]
        for step in best_2["steps"]
        for entry in step["newly_covered_host_scores"]
    }
    assert covered_scores == {"H1": 4, "H2": 4, "H3": 5, "H6": 2, "H8": 3}
    step_s1 = next(s for s in best_2["steps"] if s["phage_sample_id"] in {"p_s1", "p_s1_alt"})
    assert step_s1["score_breakdown"] == {"5": 0, "4": 2, "3": 0, "2": 0}
    alt_ids = {alt["phage_sample_id"] for alt in step_s1["alternatives"]}
    assert "p_wide" not in alt_ids
    assert ("p_s1_alt" in alt_ids) or ("p_s1" in alt_ids)

    # >=3 档剔除最高仅 2 分的 H6 与 P_ONLY_TWO
    best_3 = best_sets["3"]
    assert best_3["min_score_floor"] == 3
    assert best_3["total_covered"] == 4
    assert best_3["refractory_hosts_count"] == 4
    assert best_3["score_tier_counts"] == {"5": 1, "4": 2, "3": 1, "2": 0}
    assert "p_two" not in set(best_3["phage_ids"])
    assert "p_three" in set(best_3["phage_ids"])

    # >=4 档进一步剔除最高 3 分的 H8 与 P_ONLY_THREE
    best_4 = best_sets["4"]
    assert best_4["min_score_floor"] == 4
    assert best_4["total_covered"] == 3
    assert best_4["refractory_hosts_count"] == 5
    assert best_4["score_tier_counts"] == {"5": 1, "4": 2, "3": 0, "2": 0}
    assert "p_two" not in set(best_4["phage_ids"])
    assert "p_three" not in set(best_4["phage_ids"])

    # min_lysis_score=2 时 recommended_set 同样直接是最优效果组合（不会选低分宽谱 P_WIDE）
    cov_t2 = compute_coverage_and_set_cover(store, min_lysis_score=2, min_eop=0.01)
    assert cov_t2["recommended_set"] == cov_t2["best_effect_sets"]["2"]
    assert "p_wide" not in set(cov_t2["recommended_set"]["phage_ids"])

    # 空库或仅 1 分数据时三档均返回空步骤且 mean_best_lysis_score 为 None
    store_one = MatchingStore(db_path=tmp_path / "strain_one.db")
    store_one.upsert_assays_batch(
        [{"phage_sample_id": "p1", "phage_name": "P1", "host_name": "H1", "host_species": "溶藻弧菌", "lysis_score": 1}]
    )
    cov_one = compute_coverage_and_set_cover(store_one, min_lysis_score=2)
    assert set(cov_one["best_effect_sets"].keys()) == {"2", "3", "4"}
    for floor_key in ("2", "3", "4"):
        entry = cov_one["best_effect_sets"][floor_key]
        assert entry["min_score_floor"] == int(floor_key)
        assert entry["steps"] == []
        assert entry["total_covered"] == 0
        assert entry["refractory_hosts_count"] == 1
        assert entry["mean_best_lysis_score"] is None



