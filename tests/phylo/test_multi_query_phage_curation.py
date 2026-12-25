# -*- coding: utf-8 -*-
"""
多查询跨属噬菌体联合建树回归测试：
验证按查询轮询 Mash 初筛、按查询主属投票汇总、按宿主多样性抽样与去冗余锚点保护。
"""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.phylo.engines.ani.inphared_index import InpharedIndex, InpharedRecord
from src.phylo.engines.ani.mash_screener import MashScreener
from src.phylo.engines.ani.viridic_ani import ViridicAniCalculator
from src.phylo.engines.reference.dereplicator import PhageDereplicator
from src.phylo.engines.reference.ref_curator import PhageReferenceCurator
from src.phylo.models.schemas import AniHitRecord, AniScreenResult, DeliveryScopeConfig, ReferenceCandidate
from src.phylo.pipeline import phage_workflow

pytestmark = pytest.mark.offline


def test_mash_parse_round_robin_protects_distant_query(tmp_path: Path):
    """多查询混扫时，即使大基因组查询拥有更多低距离命中，远缘/短基因组查询也必须保留保底名额。"""
    tsv = tmp_path / "mash.tsv"
    lines = []
    # Q_A 有 12 个极近命中（dist 0.010..0.021）
    for i in range(12):
        lines.append(f"REF_A_{i:02d}\tQ_A\t{0.010 + i * 0.001:.4f}\t0\t{500 - i}/1000\n")
    # Q_B 有 10 个次近命中（dist 0.025..0.034）
    for i in range(10):
        lines.append(f"REF_B_{i:02d}\tQ_B\t{0.025 + i * 0.001:.4f}\t0\t{350 - i}/1000\n")
    # Q_C 命中距离稍远（dist 0.040..0.044），按全局距离排序会被彻底挤出 Top-10
    for i in range(5):
        lines.append(f"REF_C_{i:02d}\tQ_C\t{0.040 + i * 0.001:.4f}\t0\t{250 - i}/1000\n")
    tsv.write_text("".join(lines), encoding="utf-8")

    hits = MashScreener._parse_mash_tsv(tsv, top_k=10)
    hit_ids = {h.ref_accession for h in hits}

    assert len(hits) == 10
    # 三个查询都应拿到各自最优的至少 3 条近邻（轮询 10 / 3）
    assert "REF_A_00" in hit_ids
    assert "REF_B_00" in hit_ids
    assert "REF_C_00" in hit_ids
    assert sum(1 for acc in hit_ids if acc.startswith("REF_C_")) >= 3

    # 原始单查询排行应保留每条查询独立最优命中
    per_query = MashScreener.parse_mash_tsv_per_query(tsv, per_query_limit=3)
    assert [h.ref_accession for h in per_query["Q_C"]] == ["REF_C_00", "REF_C_01", "REF_C_02"]
    assert [h.ref_accession for h in per_query["Q_A"]] == ["REF_A_00", "REF_A_01", "REF_A_02"]


def test_viridic_primary_genera_majority_vote_filters_misannotated_singleton():
    """按每个查询的主属多数投票汇总 candidate_genera，防止单条错标属记录挤掉真实属。"""
    mock_index = MagicMock()
    mock_index.is_available.return_value = True
    mock_index.get_by_accessions.return_value = {}
    mock_index.find_outgroup_candidates.return_value = []

    def _rec(acc: str, genus: str, family: str, host: str = "Escherichia") -> InpharedRecord:
        return InpharedRecord(
            accession=acc,
            description=f"{host} phage {acc}",
            genome_length=90000,
            gc_content=39.0,
            host=host,
            genus=genus,
            family=family,
        )

    per_query_hits = {
        "Q_Dhaka": [
            ("D1", 0.020, 98.0, _rec("D1", "Dhakavirus", "Straboviridae", "Escherichia")),
            ("D2", 0.021, 97.9, _rec("D2", "Dhakavirus", "Straboviridae", "Escherichia")),
            ("D3", 0.022, 97.8, _rec("D3", "Dhakavirus", "Straboviridae", "Shigella")),
        ],
        "Q_Felix": [
            ("F1", 0.029, 97.1, _rec("F1", "Felixounavirus", "", "Escherichia")),
            ("F2", 0.030, 97.0, _rec("F2", "Felixounavirus", "", "Salmonella")),
            ("F_BAD", 0.031, 96.9, _rec("F_BAD", "Tequintavirus", "Demerecviridae", "Escherichia")),
            ("F3", 0.032, 96.8, _rec("F3", "Felixounavirus", "", "Shigella")),
        ],
        "Q_Berlin": [
            ("B1", 0.039, 96.1, _rec("B1", "Berlinvirus", "Autographiviridae", "Shigella")),
            ("B2", 0.045, 95.5, _rec("B2", "Berlinvirus", "Autographiviridae", "Escherichia")),
            ("B3", 0.046, 95.4, _rec("B3", "Berlinvirus", "Autographiviridae", "Escherichia")),
        ],
    }
    mash_map = {}
    for rows in per_query_hits.values():
        for acc, d, mani, meta in rows:
            mash_map[acc] = (d, mani, meta)

    calc = ViridicAniCalculator(index=mock_index)
    res = calc.build_screen_result(
        query_ids=["Q_Dhaka", "Q_Felix", "Q_Berlin"],
        mash_hits_map=mash_map,
        matrix_labels=["Q_Dhaka", "Q_Felix", "Q_Berlin", "D1", "F1", "B1"],
        wgani_matrix=[[100.0] * 6 for _ in range(6)],
        af_matrix=[[100.0] * 6 for _ in range(6)],
        pair_details={
            ("Q_Dhaka", "D1"): (93.0, 96.0, 95.0, 95.0),
            ("Q_Felix", "F1"): (91.0, 95.0, 94.0, 94.0),
            ("Q_Berlin", "B1"): (90.0, 94.0, 93.0, 93.0),
        },
        scope=DeliveryScopeConfig(max_target_genera=3),
        engine_used="viridic_blastn",
        engine_version="2.15",
        command_preview="blastn",
        per_query_hits=per_query_hits,
    )

    assert res.query_primary_genera == {
        "Q_Dhaka": "Dhakavirus",
        "Q_Felix": "Felixounavirus",
        "Q_Berlin": "Berlinvirus",
    }
    # 前 3 个候选属必须精确覆盖 3 个查询的主属，不会被错标的 Tequintavirus 挤占
    assert set(res.candidate_genera[:3]) == {"Dhakavirus", "Felixounavirus", "Berlinvirus"}
    assert "Tequintavirus" not in res.candidate_genera[:3]

    hit_map = {h.accession: h for h in res.top_hits}
    assert hit_map["D1"].is_query_anchor is True
    assert hit_map["F1"].is_query_anchor is True
    assert hit_map["B1"].is_query_anchor is True
    assert hit_map["B1"].best_query_id == "Q_Berlin"


def test_inphared_find_ictv_reps_diversifies_hosts(tmp_path: Path):
    """目标属代表株抽样应按宿主属轮询交错，避免非 NC_ 的少数宿主代表被排到末尾完全漏选。"""
    tsv = tmp_path / "test_data.tsv"
    rows = [
        "Accession\tDescription\tGenome Length (bp)\tmolGC (%)\tHost\tLowest Taxa\tGenus\tSub-family\tFamily\tOrder\tClass\tRealm"
    ]
    for i in range(6):
        rows.append(
            f"NC_0000{i}1\tEscherichia phage E{i}\t170{i}00\t39.5\tEscherichia\tDhakavirus\tDhakavirus\tTevenvirinae\tStraboviridae\t\tCaudoviricetes\tDuplodnaviria"
        )
    rows.append(
        "OR100001\tSalmonella phage S1\t171000\t39.4\tSalmonella\tDhakavirus\tDhakavirus\tTevenvirinae\tStraboviridae\t\tCaudoviricetes\tDuplodnaviria"
    )
    rows.append(
        "MZ561532\tShigella phage PSD9\t169768\t39.5\tShigella\tDhakavirus\tDhakavirus\tTevenvirinae\tStraboviridae\t\tCaudoviricetes\tDuplodnaviria"
    )
    tsv.write_text("\n".join(rows) + "\n", encoding="utf-8")

    idx = InpharedIndex(tsv_path=tsv, db_path=tmp_path / "inphared.db")
    reps = idx.find_ictv_representatives(
        genera=["Dhakavirus"], families=["Straboviridae"], per_genus=4, max_total=4
    )
    hosts = {r.host for r in reps}
    accs = {r.accession for r in reps}
    assert "MZ561532" in accs
    assert "OR100001" in accs
    assert {"Escherichia", "Salmonella", "Shigella"}.issubset(hosts)


def test_ref_curator_covers_all_query_primary_genera_and_anchors(tmp_path: Path):
    """curate_candidates 必须覆盖全部 query_primary_genera，并优先纳入 is_query_anchor 锚点。"""
    mock_index = MagicMock()
    mock_index.is_available.return_value = True
    mock_index.find_outgroup_candidates.return_value = []
    captured_genera: list[str] = []

    def _fake_reps(genera, families, exclude_accessions=(), per_genus=3, max_total=60):
        captured_genera.extend(genera)
        return []

    mock_index.find_ictv_representatives.side_effect = _fake_reps
    curator = PhageReferenceCurator(index=mock_index, cache_dir=tmp_path / "ref_cache")

    ani = AniScreenResult(
        query_ids=["Q1", "Q2", "Q3"],
        query_primary_genera={"Q1": "Dhakavirus", "Q2": "Felixounavirus", "Q3": "Berlinvirus"},
        candidate_genera=["Dhakavirus", "Felixounavirus", "Berlinvirus", "Tequintavirus"],
        candidate_families=["Straboviridae", "Autographiviridae"],
        top_hits=[
            AniHitRecord(accession="D1", genus="Dhakavirus", wg_ani=93.0, host="Escherichia", is_query_anchor=True),
            AniHitRecord(accession="F1", genus="Felixounavirus", wg_ani=91.0, host="Escherichia", is_query_anchor=True),
            AniHitRecord(accession="B1", genus="Berlinvirus", mash_ani=96.0, host="Shigella", is_query_anchor=True),
        ],
    )
    # 即使 max_target_genera=2 小于 3 个查询主属，也必须覆盖全部 3 个主属
    cands = curator.curate_candidates(
        query_records=[("Q1", "ATGC" * 100), ("Q2", "ATGC" * 100), ("Q3", "ATGC" * 100)],
        ani_result=ani,
        scope=DeliveryScopeConfig(max_target_genera=2, ref_max_count=10, outgroup_count=0),
    )
    assert set(["Dhakavirus", "Felixounavirus", "Berlinvirus"]).issubset(set(captured_genera))
    by_acc = {c.accession: c for c in cands}
    assert by_acc["B1"].is_query_anchor is True
    assert by_acc["D1"].is_query_anchor is True
    assert by_acc["F1"].is_query_anchor is True


def test_dereplicator_protects_query_anchors_and_distinct_host_reps(tmp_path: Path):
    """去冗余不得删除 is_query_anchor 锚点，且同一高度相似簇内不同宿主属应各保留最优代表。"""
    genomes = {}
    cands = []
    specs = [
        ("Q_1", "query", "Dhakavirus", "Unspecified", True, False, 170000),
        ("NC_E1", "ictv_rep", "Dhakavirus", "Escherichia", True, True, 170500),
        ("E2", "ictv_rep", "Dhakavirus", "Escherichia", True, False, 169900),
        ("SHIG_1", "ictv_rep", "Dhakavirus", "Shigella", True, False, 169768),
        ("B_ANCHOR", "neighbor", "Berlinvirus", "Shigella", False, True, 40058),
        ("B_DUP", "neighbor", "Berlinvirus", "Shigella", False, False, 40000),
    ]
    for acc, role, genus, host, is_ictv, is_anchor, length in specs:
        p = tmp_path / f"{acc}.fasta"
        p.write_text(f">{acc}\n" + ("ATGC" * 500) + "\n", encoding="utf-8")
        genomes[acc] = p
        cands.append(
            ReferenceCandidate(
                accession=acc,
                role=role,  # type: ignore[arg-type]
                genus=genus,
                host=host,
                genome_length=length,
                is_ictv_classified=is_ictv,
                is_query_anchor=is_anchor,
            )
        )

    labels = [s[0] for s in specs]
    mat = [[100.0 if i == j else 20.0 for j in range(len(specs))] for i in range(len(specs))]
    # Dhakavirus 内部 3 条互为 >98% 高度相似
    for i in (1, 2, 3):
        for j in (1, 2, 3):
            if i != j:
                mat[i][j] = 98.5
    # Berlinvirus 内部 2 条同宿主且 >98% 相似
    mat[4][5] = mat[5][4] = 99.0

    derep = PhageDereplicator()
    # 测试 _build_protected_set + _fallback_ani_cluster
    protected = derep._build_protected_set(genome_paths=genomes, cand_map={c.accession: c for c in cands})
    assert "B_ANCHOR" in protected
    assert "NC_E1" in protected
    assert "SHIG_1" in protected
    assert "E2" not in protected
    assert "B_DUP" not in protected

    kept, _stats = derep._fallback_ani_cluster(
        genome_paths=genomes,
        protected=protected,
        cand_map={c.accession: c for c in cands},
        pa_threshold=0.98,
        min_length=1000,
        ani_matrix=(labels, mat),
    )
    assert {"Q_1", "NC_E1", "SHIG_1", "B_ANCHOR"}.issubset(set(kept.keys()))
    assert "E2" not in kept
    assert "B_DUP" not in kept


def test_run_ani_screening_balances_matrix_slots_across_queries(tmp_path: Path, monkeypatch):
    """多查询精算矩阵应按查询轮询分配参考槽位，确保远缘查询也能进入 wgANI 精算矩阵。"""
    from src.phylo.engines.ani.mash_screener import MashHit

    merged_hits = [
        MashHit(query_id="Q1", ref_accession="A1", distance=0.01, pvalue=0.0, shared_hashes=500, total_hashes=1000),
        MashHit(query_id="Q1", ref_accession="A2", distance=0.01, pvalue=0.0, shared_hashes=490, total_hashes=1000),
        MashHit(query_id="Q1", ref_accession="A3", distance=0.01, pvalue=0.0, shared_hashes=480, total_hashes=1000),
        MashHit(query_id="Q2", ref_accession="B1", distance=0.04, pvalue=0.0, shared_hashes=250, total_hashes=1000),
    ]
    per_query = {
        "Q1": merged_hits[:3],
        "Q2": [merged_hits[3]],
    }

    class _FakeScreener:
        def __init__(self, **_: object) -> None:
            self.last_per_query_top = per_query

        def screen_against_inphared(self, **_: object):
            return merged_hits, "mash dist"

    class _FakeCurator:
        def __init__(self, **_: object) -> None:
            pass

        def fetch_genomes(self, candidates, **_: object):
            return {c.accession: tmp_path / f"{c.accession}.fasta" for c in candidates if c.selected}, []

    captured: dict[str, object] = {}

    class _FakeCalc:
        def __init__(self, **_: object) -> None:
            pass

        def compute_matrix_from_fastas(self, genome_fastas, **_: object):
            labels = list(genome_fastas)
            n = len(labels)
            return labels, [[100.0] * n for _ in range(n)], [[100.0] * n for _ in range(n)], {}, "fake", "blastn"

        def build_screen_result(self, **kwargs):
            captured["per_query_hits"] = kwargs.get("per_query_hits")
            return AniScreenResult(
                query_ids=kwargs["query_ids"],
                matrix_labels=kwargs["matrix_labels"],
                wgani_matrix=kwargs["wgani_matrix"],
                af_matrix=kwargs["af_matrix"],
            )

    monkeypatch.setattr(phage_workflow, "MashScreener", _FakeScreener)
    monkeypatch.setattr(phage_workflow, "PhageReferenceCurator", _FakeCurator)
    monkeypatch.setattr(phage_workflow, "ViridicAniCalculator", _FakeCalc)

    res = phage_workflow.run_ani_screening(
        query_records=[("Q1", "ATGC" * 100), ("Q2", "ATGC" * 100)],
        scope=DeliveryScopeConfig(ani_matrix_max=4),  # 2 查询 + 2 近邻槽位
        ani_engine="viridic_blastn",
        work_dir=tmp_path / "ani_bal",
    )
    assert set(res.matrix_labels) == {"Q1", "Q2", "A1", "B1"}
    assert captured["per_query_hits"] is not None
    assert set(captured["per_query_hits"].keys()) == {"Q1", "Q2"}
