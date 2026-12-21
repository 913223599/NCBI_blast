# -*- coding: utf-8 -*-
"""
噬菌体生活史四态判定、生物安全门控与真实数据基准回归单元测试
"""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from src.analysis.lifestyle_classifier import _classify_single_feature, classify_phage_lifestyle
from src.analysis.pan_genomics.engine import PanGenomicsEngine
from src.analysis.pan_genomics.types import PanGenomicsRunRequest, SampleInputItem
from src.analysis.phage_structure.morphotype_classifier import classify_morphotype
from src.analysis.phage_structure.phrog_catalog import classify_structural_role
from src.analysis.phage_structure.types import StructureProteinItem

pytestmark = pytest.mark.offline

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_cds(
    locus_tag: str,
    product: str,
    *,
    length_aa: int = 250,
    notes: str = "",
    function: str = "",
    start: int = 1,
    end: int | None = None,
) -> dict[str, object]:
    computed_end = end if end is not None else (start + max(1, length_aa) * 3 - 1)
    return {
        "id": locus_tag,
        "locus_tag": locus_tag,
        "feature_type": "CDS",
        "product": product,
        "length_aa": length_aa,
        "start": start,
        "end": computed_end,
        "translation": "M" * length_aa,
        "notes": notes,
        "function": function,
    }


def test_classic_integrase_and_mock_coord_fallback() -> None:
    """经典 Tyr/Ser 整合酶或长坐标跨度整合酶均应明确判为 Temperate 且禁止治疗。"""
    feats = [
        _make_cds("G1", "major capsid protein", length_aa=320),
        _make_cds("G2", "tyrosine integrase", length_aa=380),
        _make_cds("G3", "endolysin", length_aa=160),
    ]
    res = classify_phage_lifestyle(feats, dna_length_bp=42000)
    assert res.lifestyle == "Temperate"
    assert res.safety_status == "risk"
    assert res.is_safe_for_therapy is False
    assert res.integrase_count == 1
    assert any(m["locus_tag"] == "G2" and m["pathway"] == "integrase_core" for m in res.markers)

    # 模拟测试样本常见的短字符串翻译 + 正常核酸跨度（如 start=1501, end=2200 -> 233 aa）
    mock_feats = [
        {
            "locus_tag": "B_004",
            "feature_type": "CDS",
            "product": "tyrosine integrase",
            "translation": "MINTEGRASEBBB",
            "start": 1501,
            "end": 2200,
        }
    ]
    mock_res = classify_phage_lifestyle(mock_feats)
    assert mock_res.lifestyle == "Temperate"
    assert mock_res.integrase_count == 1


def test_screenshot_regression_dna_transposition_protein() -> None:
    """回归 OG_0261 (DNA transposition protein, 240 aa)：不得误判为 Lytic + Safe。"""
    feats = [
        _make_cds("FHIFSTYD_CDS_0001", "major capsid protein", length_aa=330),
        _make_cds("FHIFSTYD_CDS_0002", "DNA transposition protein", length_aa=240, start=279, end=1001),
        _make_cds("FHIFSTYD_CDS_0003", "tail fiber protein", length_aa=520),
    ]
    res = classify_phage_lifestyle(feats, dna_length_bp=41000)
    assert res.lifestyle == "Uncertain"
    assert res.is_safe_for_therapy is False
    assert res.safety_status == "caution"
    assert res.transposase_count == 1
    assert any(
        m["locus_tag"] == "FHIFSTYD_CDS_0002" and m["pathway"] == "transposition_putative"
        for m in res.markers
    )
    assert "FHIFSTYD_CDS_0002" in res.explanation
    assert "DNA transposition protein" in res.explanation


def test_isolated_tier3_markers_do_not_false_flag_lytic_phages() -> None:
    """
    真实烈性基因组常见孤立 Tier 3 辅助基因与 YqaJ/RecA/DNA invertase/Cor/Sie/plasmid stability
    以及截短模糊 transposase-like 碎片，均不得单独将烈性株误打为 Uncertain 或 Temperate。
    """
    isolated_lytic_cases = [
        ("PB_1", "ParB-like partition protein", 272),
        ("ANT_1", "anti-repressor Ant", 344),
        ("XIS_1", "excisionase and transcriptional regulator", 81),
        ("REC_SHORT", "recombinase", 131),
        ("REC_LONG_ISO", "recombinase", 260),
        ("DNA_REC", "DNA recombinase", 280),
        ("YQAJ_1", "YqaJ-like viral recombinase domain", 310),
        ("RECA_1", "recombinase A", 340),
        ("PL_STAB", "plasmid stability", 180),
        ("PL_MAINT", "plasmid maintenance", 200),
        ("TR_LIKE", "transposase-like protein", 97),
        ("COR_1", "Cor superinfection exclusion protein", 78),
        ("SIE_1", "SieB superinfection exclusion", 140),
        ("INV_1", "DNA invertase", 200),
    ]
    for lt, prod, aa in isolated_lytic_cases:
        feats = [
            _make_cds("CAP_1", "major head protein", length_aa=340),
            _make_cds(lt, prod, length_aa=aa),
        ]
        res = classify_phage_lifestyle(feats, dna_length_bp=48000)
        assert res.lifestyle == "Lytic", f"{prod} ({aa} aa) 不应破坏 Lytic 判定"
        assert res.is_safe_for_therapy is True
        assert res.safety_status == "safe"
        assert res.markers == []
        assert res.integrase_count == 0
        assert res.repressor_count == 0
        assert res.plasmid_marker_count == 0

    # 长裸重组酶 (>= 220 aa) 与切除酶 RDF 共现时触发 Uncertain 人工复核
    recomb_exc_pair = classify_phage_lifestyle(
        [
            _make_cds("REC_LONG", "recombinase", length_aa=260),
            _make_cds("RDF_1", "site-specific recombination directionality factor RDF", length_aa=130),
        ],
        dna_length_bp=48000,
    )
    assert recomb_exc_pair.lifestyle == "Uncertain"
    assert recomb_exc_pair.safety_status == "caution"
    assert recomb_exc_pair.is_safe_for_therapy is False


def test_mu_like_transposable_and_plasmid_prophage_pathways() -> None:
    """验证 Mu-like 转座整合、截短碎片双计防护与 TelN / ParA+ParB / ParB+Maint 质粒前噬菌体途径。"""
    mu_feats = [
        _make_cds("MU_1", "bacteriophage MuA transposase", length_aa=660),
        _make_cds("MU_2", "transposition protein MuB", length_aa=310),
    ]
    mu_res = classify_phage_lifestyle(mu_feats, dna_length_bp=38000)
    assert mu_res.lifestyle == "Temperate"
    assert mu_res.safety_status == "risk"
    assert mu_res.is_safe_for_therapy is False

    paired_putative = classify_phage_lifestyle(
        [
            _make_cds("TP_1", "DNA transposition protein", length_aa=240),
            _make_cds("TP_2", "CI-like repressor", length_aa=210),
        ],
        dna_length_bp=39000,
    )
    assert paired_putative.lifestyle == "Temperate"
    assert paired_putative.is_safe_for_therapy is False

    # 双截短转座酶碎片 (<120 aa，例如 103aa + 97aa) 仅标 Uncertain，不得升级 Temperate
    frag_pair = classify_phage_lifestyle(
        [
            _make_cds("FR_T1", "transposase", length_aa=103, start=1, end=309),
            _make_cds("FR_T2", "transposase-like protein", length_aa=97, start=310, end=600),
        ],
        dna_length_bp=137000,
    )
    assert frag_pair.lifestyle == "Uncertain"
    assert frag_pair.safety_status == "caution"
    assert frag_pair.is_safe_for_therapy is False

    plasmid_feats = [
        _make_cds("PL_1", "partitioning protein ParA", length_aa=260),
        _make_cds("PL_2", "ParB-like partition protein", length_aa=272),
    ]
    plasmid_res = classify_phage_lifestyle(plasmid_feats, dna_length_bp=92000)
    assert plasmid_res.lifestyle == "Temperate"
    assert plasmid_res.plasmid_marker_count == 2

    plasmid_maint_pair = classify_phage_lifestyle(
        [
            _make_cds("PM_1", "ParB-like partition protein", length_aa=272),
            _make_cds("PM_2", "plasmid replication initiator RepA", length_aa=290),
        ],
        dna_length_bp=92000,
    )
    assert plasmid_maint_pair.lifestyle == "Temperate"
    assert plasmid_maint_pair.plasmid_marker_count == 2

    para_stab_pair = classify_phage_lifestyle(
        [
            _make_cds("PS_1", "ParA-like partition protein", length_aa=260),
            _make_cds("PS_2", "plasmid stability", length_aa=180),
        ],
        dna_length_bp=92000,
    )
    assert para_stab_pair.lifestyle == "Temperate"
    assert para_stab_pair.plasmid_marker_count == 2

    teln_res = classify_phage_lifestyle(
        [_make_cds("TN_1", "TelN protelomerase", length_aa=520)],
        dna_length_bp=46000,
    )
    assert teln_res.lifestyle == "Temperate"

    parb_nuc_res = classify_phage_lifestyle(
        [_make_cds("PN_1", "ParB-like nuclease domain protein", length_aa=290)],
        dna_length_bp=45000,
    )
    assert parb_nuc_res.lifestyle == "Lytic"
    assert parb_nuc_res.is_safe_for_therapy is True
    assert parb_nuc_res.plasmid_marker_count == 0


def test_repressor_switch_variants_and_multifield_scan() -> None:
    """扩展阻遏蛋白正则 (CI/CII/CIII/Arc-like/Cox-like/Cro-C1/HflD/immunity) 与协同升级逻辑。"""
    single_imm = classify_phage_lifestyle(
        [_make_cds("R1", "hypothetical protein", notes="Phage immunity repressor protein; transcriptional regulation")],
        dna_length_bp=40000,
    )
    assert single_imm.lifestyle == "Uncertain"
    assert single_imm.repressor_count == 1
    assert single_imm.is_safe_for_therapy is False

    # PVL 葡萄球菌前噬菌体典型组合：Arc-like repressor + excisionase + anti-repressor Ant
    pvl_switch = classify_phage_lifestyle(
        [
            _make_cds("PVL_1", "Arc-like repressor", length_aa=95, start=1, end=285),
            _make_cds("PVL_2", "excisionase and transcriptional regulator", length_aa=73, start=286, end=504),
            _make_cds("PVL_3", "anti-repressor Ant", length_aa=260),
        ],
        dna_length_bp=38000,
    )
    assert pvl_switch.lifestyle == "Temperate"
    assert pvl_switch.is_safe_for_therapy is False
    assert pvl_switch.repressor_count == 3

    switch_pair = classify_phage_lifestyle(
        [
            _make_cds("R2", "Cro/CI family transcriptional repressor", length_aa=110),
            _make_cds("R3", "hypothetical protein", function="excisionase protein Xis", length_aa=95),
        ],
        dna_length_bp=40000,
    )
    assert switch_pair.lifestyle == "Temperate"
    assert switch_pair.is_safe_for_therapy is False

    classic_ci_hth = classify_phage_lifestyle(
        [
            _make_cds("R4", "CI repressor", length_aa=210),
            _make_cds("R5", "Cro/C1-type HTH transcriptional regulator", length_aa=90),
        ],
        dna_length_bp=40000,
    )
    assert classic_ci_hth.lifestyle == "Temperate"
    assert classic_ci_hth.is_safe_for_therapy is False

    for kw in [
        "CII-like regulator",
        "CII-like transcriptional activator",
        "CIII anti-termination",
        "Cox-like excisionase and repressor",
        "high frequency lysogenization protein HflD",
    ]:
        hit = _classify_single_feature(_make_cds("KW_1", kw, length_aa=100))
        assert hit is not None and hit[0]["pathway"] == "repressor_switch", f"{kw} 应匹配 repressor_switch"


def test_lytic_annealing_recombinases_not_false_flagged() -> None:
    """Sak/Sak4/Erf/RecT/Red-beta/RecA/UvsX/RuvC 等烈性同源重组/单链退火酶不得误报温和型。"""
    lytic_recombinases = [
        "Sak4 single-strand annealing recombinase",
        "RecT recombination protein",
        "Erf family recombinase",
        "Red-beta single-stranded DNA annealing protein",
        "RecA homologous recombination protein",
        "UvsX recombinase",
        "RuvC Holliday junction resolvase",
        "recombination endonuclease",
    ]
    feats = [_make_cds(f"LR_{i}", prod, length_aa=280) for i, prod in enumerate(lytic_recombinases, 1)]
    res = classify_phage_lifestyle(feats, dna_length_bp=52000)
    assert res.lifestyle == "Lytic"
    assert res.is_safe_for_therapy is True
    assert res.safety_status == "safe"
    assert res.integrase_count == 0
    assert res.markers == []


def test_truncated_integrase_and_incomplete_genome_gating() -> None:
    """截短整合酶碎片应判为 Uncertain，无标志但极短不完整序列应判为 Unknown。"""
    frag_res = classify_phage_lifestyle(
        [_make_cds("FR_1", "phage integrase", length_aa=65, start=1, end=195)],
        dna_length_bp=44000,
    )
    assert frag_res.lifestyle == "Uncertain"
    assert frag_res.is_safe_for_therapy is False
    assert frag_res.markers[0]["pathway"] == "integrase_fragment"

    unknown_res = classify_phage_lifestyle(
        [
            _make_cds("U_1", "major capsid protein", length_aa=310),
            _make_cds("U_2", "terminase large subunit", length_aa=420),
        ],
        dna_length_bp=4200,
    )
    assert unknown_res.lifestyle == "Unknown"
    assert unknown_res.is_safe_for_therapy is False
    assert unknown_res.safety_status == "caution"


def test_amr_and_vfdb_joint_biosafety_gate() -> None:
    """即使烈性噬菌体无溶原基因，检出 AMR 或 VF 时必须拦截治疗安全性。"""
    feats = [_make_cds("L_1", "major capsid protein"), _make_cds("L_2", "endolysin")]
    amr_res = classify_phage_lifestyle(
        feats,
        dna_length_bp=48000,
        amr_genes=[{"gene": "blaTEM-1"}],
        vf_genes=[{"gene": "stx1"}, {"gene": "hlyA"}],
    )
    assert amr_res.lifestyle == "Lytic"
    assert amr_res.is_safe_for_therapy is False
    assert amr_res.safety_status == "risk"
    assert amr_res.amr_count == 1
    assert amr_res.vf_count == 2
    assert any("AMR" in r for r in amr_res.risk_reasons)
    assert any("VF" in r for r in amr_res.risk_reasons)


def test_pan_genomics_engine_and_phage_structure_agreement() -> None:
    """验证泛基因组引擎与噬菌体结构分类器对同一转座/耐药样本判定完全协同。"""
    engine = PanGenomicsEngine()
    s1 = SampleInputItem(sample_id="TRANSPOSON_PHAGE", sample_name="Transposon_Sample", source_type="task")
    s2 = SampleInputItem(sample_id="AMR_LYTIC_PHAGE", sample_name="Amr_Lytic_Sample", source_type="task")
    req = PanGenomicsRunRequest(samples=[s1, s2], identity_threshold=0.5, coverage_threshold=0.5, threads=None)

    def mock_load(s: SampleInputItem) -> dict[str, object]:
        if s.sample_id == "TRANSPOSON_PHAGE":
            return {
                "sample_id": s.sample_id,
                "sample_name": s.sample_name,
                "dna_sequence": "A" * 40000,
                "features": [
                    _make_cds("T1", "major capsid protein", length_aa=330),
                    _make_cds("FHIFSTYD_CDS_0002", "DNA transposition protein", length_aa=240, start=279, end=1001),
                    _make_cds("T3", "tail fiber protein", length_aa=450),
                ],
                "safety_audit": {"anti_crispr_genes": [], "amr_genes": [], "virulent_factors": []},
            }
        return {
            "sample_id": s.sample_id,
            "sample_name": s.sample_name,
            "dna_sequence": "G" * 42000,
            "features": [
                _make_cds("A1", "major capsid protein", length_aa=330),
                _make_cds("A2", "tail fiber protein", length_aa=450),
            ],
            "safety_audit": {
                "anti_crispr_genes": [],
                "amr_genes": [{"cds_id": "A1", "source": "tetA"}],
                "virulent_factors": [{"cds_id": "A2", "source": "tox"}],
            },
        }

    engine._load_sample_features = mock_load  # type: ignore[method-assign]
    res = engine.run_analysis(req)

    t_life = next(item for item in res.lifestyles if item.sample_id == "TRANSPOSON_PHAGE")
    a_life = next(item for item in res.lifestyles if item.sample_id == "AMR_LYTIC_PHAGE")
    assert t_life.lifestyle == "Uncertain"
    assert t_life.safety_status == "caution"
    assert t_life.is_safe_for_therapy is False
    assert t_life.transposase_count == 1

    assert a_life.lifestyle == "Lytic"
    assert a_life.safety_status == "risk"
    assert a_life.is_safe_for_therapy is False
    assert a_life.amr_count == 1
    assert a_life.vf_count == 1

    assert classify_structural_role("excisionase")[0] != "INTEGRASE"
    prots = [
        StructureProteinItem(
            locus_tag="S1",
            contig_id="c1",
            start=1,
            end=900,
            strand="+",
            length_aa=300,
            product="portal protein",
            structural_role="PORTAL",
            hmm_score=250.0,
            translation="M" * 300,
        ),
        StructureProteinItem(
            locus_tag="S2",
            contig_id="c1",
            start=901,
            end=1950,
            strand="+",
            length_aa=350,
            product="major head protein",
            structural_role="MCP",
            hmm_score=320.0,
            translation="M" * 350,
        ),
        StructureProteinItem(
            locus_tag="S3",
            contig_id="c1",
            start=2000,
            end=2722,
            strand="+",
            length_aa=240,
            product="DNA transposition protein",
            structural_role="OTHER",
            hmm_score=0.0,
            translation="M" * 240,
        ),
    ]
    pred = classify_morphotype(prots, [])
    assert pred.lifestyle_hint == "Uncertain"
    assert any("疑似溶原" in w for w in pred.warnings)


def test_phrog_and_phold_full_vocabulary_contract() -> None:
    """在本地完整 PHROG v4 与 Phold 词表存在时执行全量零误报/高召回契约扫描。"""
    phrog_tsv = REPO_ROOT / "database" / "pharokka_db" / "phrog_annot_v4.tsv"
    phold_tsv = REPO_ROOT / "database" / "phold_db" / "phold_annots.tsv"
    if not phrog_tsv.is_file() and not phold_tsv.is_file():
        pytest.skip("本地未安装 PHROG/Phold 词表文件")

    checked = 0
    for tsv_path, col_cat, col_prod in [
        (phrog_tsv, "category", "annot"),
        (phold_tsv, "function", "product"),
    ]:
        if not tsv_path.is_file():
            continue
        seen: set[tuple[str, str]] = set()
        with tsv_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                cat = (row.get(col_cat) or "").strip()
                prod = (row.get(col_prod) or "").strip()
                if not prod or prod == "NA" or (cat, prod) in seen:
                    continue
                seen.add((cat, prod))
                checked += 1
                res = _classify_single_feature(
                    {"locus_tag": "V", "feature_type": "CDS", "product": prod, "length_aa": 250}
                )
                pl = prod.lower()
                # 超感染排除、DNA 翻转酶、转录抗终止外的一般词条绝不能误中核心溶原或触发 Uncertain
                if "superinfection exclusion" in pl or "dna invertase" in pl:
                    assert res is None, f"{prod} 不应误报为溶原信号"
                if cat.lower() == "integration and excision":
                    assert res is not None, f"PHROG integration and excision 词条 {prod!r} 漏检"
    assert checked >= 500


def test_local_real_annotated_genomes_benchmark() -> None:
    """使用本机真实已注释噬菌体基因组 (.gbk) 执行 34 株基准分类对照测试。"""
    ann_root = REPO_ROOT / "results" / "annotations"
    if not ann_root.is_dir():
        pytest.skip("本地无 results/annotations 样本目录")

    expected_lytic = [
        "ANNO_NC_005859",
        "ANNO_A500480C",
        "ANNO_AF90115A",
        "ANNO_CE2E6ADB",
        "ANNO_79195ABF",
        "ANNO_EB29FF50",
        "ANNO_87D8C2AA",
        "ANNO_8D527C72",
        "ANNO_DA5788FB",
        "ANNO_16B309D7",
        "ANNO_032E5299",
        "ANNO_1AB32EDB",
        "ANNO_BF614232",
        "ANNO_DBC07C2D",
        "ANNO_03290961",
        "ANNO_0E951BA0",
        "ANNO_4C84D6BB",
        "ANNO_57D3AB9F",
        "ANNO_EB328140",
    ]
    expected_uncertain = [
        "ANNO_0A32CEF3",
        "ANNO_1418C944",
    ]
    expected_temperate = [
        "ANNO_635F8093",
        "ANNO_027F9F9F",
        "ANNO_12-A_asm_ngcs_scaffold_1_20261111_200847",
        "ANNO_23255325",
        "ANNO_5A035BB8",
        "ANNO_614DB2B9",
        "ANNO_654779FE",
        "ANNO_6988662B",
        "ANNO_6B59F53F",
        "ANNO_8CFE4CC4",
        "ANNO_ADACD1F3",
        "ANNO_C5852091",
        "ANNO_DDDFFA44",
    ]

    eng = PanGenomicsEngine(REPO_ROOT)
    verified = 0
    for expected_code, group in [
        ("Lytic", expected_lytic),
        ("Uncertain", expected_uncertain),
        ("Temperate", expected_temperate),
    ]:
        for tid in group:
            gbk = ann_root / tid / "ANNO.gbk"
            if not gbk.is_file():
                continue
            feats, dna = eng._parse_gbk_file(gbk)
            res = classify_phage_lifestyle(feats, dna_length_bp=len(dna))
            assert res.lifestyle == expected_code, (
                f"{tid} 预期 {expected_code}, 实际 {res.lifestyle}: {res.explanation}"
            )
            if expected_code in ("Uncertain", "Temperate"):
                assert res.is_safe_for_therapy is False
            verified += 1
    if verified < 10:
        pytest.skip(f"当前环境仅存在 {verified} 株本地真实 .gbk 注释样本（基准要求 >=10 株），跳过基准回归")
