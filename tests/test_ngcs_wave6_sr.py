# -*- coding: utf-8 -*-
"""Wave 6C 短读长 PolypolishLite 自适应插入上限、错配似然加权与全链路参数透传单测。"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import List
from unittest.mock import patch

from src.assembly.core.base import PipelineContext
from src.assembly.ngcs.pipeline_sr import DEFAULT_K_TIERS, NGCSSrAssembler
from src.assembly.ngcs.shortread.polypolish_lite import (
    _ScaffoldPileup,
    _apply_pileup_edits,
    _ingest_sam_stream,
)
from src.assembly.steps.assembler import AssemblerStep, _match_ngcs_progress


def _make_dna(length: int, seed: int = 42) -> str:
    rng = random.Random(seed)
    return "".join(rng.choice("ACGT") for _ in range(length))


def _mut(ch: str) -> str:
    return {"A": "C", "C": "G", "G": "T", "T": "A"}.get(ch, "A")


def _sam_line(
    qname: str,
    flag: int,
    rname: str,
    pos1: int,
    cigar: str,
    seq: str,
    qual: str = "",
    extra_tags: str = "",
) -> str:
    q = qual if qual else ("I" * len(seq))
    tail = f"\t{extra_tags}" if extra_tags else ""
    return f"{qname}\t{flag}\t{rname}\t{pos1}\t60\t{cigar}\t*\t0\t0\t{seq}\t{q}{tail}\n"


def test_polypolish_auto_insert_accepts_5kb_and_rejects_18kb_chimera() -> None:
    ref = _make_dna(25000, seed=601)
    pileups = {"c1": _ScaffoldPileup(ref)}
    rng = random.Random(602)
    sam_lines: List[str] = []

    # 60 对合法 5,000 bp Mate-Pair 配对
    for i in range(60):
        st = 1000 + i * 100
        frag_len = 5000 + rng.randint(-120, 120)
        r1_seq = ref[st : st + 150]
        r2_pos0 = st + frag_len - 150
        r2_seq = ref[r2_pos0 : r2_pos0 + 150]
        sam_lines.append(_sam_line(f"mp{i}/1", 65, "c1", st + 1, "150=", r1_seq))
        sam_lines.append(_sam_line(f"mp{i}/2", 145, "c1", r2_pos0 + 1, "150=", r2_seq))

    # 1 组含 18 kb 嵌合配对的读段对，应在自适应上限 (~5800) 下被剔除
    # R1 同时命中合法位点 2000 (100%匹配) 与远处嵌合位点 20000 (带假 SNP)
    r1_chim = list(ref[20000:20150])
    r1_chim[75] = _mut(r1_chim[75])
    r1_chim_s = "".join(r1_chim)
    sam_lines.append(_sam_line("ch0/1", 65, "c1", 2001, "150=", ref[2000:2150]))
    sam_lines.append(_sam_line("ch0/1", 321, "c1", 20001, "150=", r1_chim_s))
    sam_lines.append(_sam_line("ch0/2", 145, "c1", 6851, "150=", ref[6850:7000]))

    res_meta: dict[str, int] = {}
    _ingest_sam_stream(
        sam_lines,
        pileups,
        is_paired=True,
        max_insert_size=None,
        use_nm_weighting=True,
        resolved_out=res_meta,
    )
    resolved = res_meta["max_insert_size"]
    assert 5000 < resolved < 8000
    # 嵌合远处位点 20075 不应收到假 SNP 投票
    assert 20075 not in pileups["c1"].snp_votes
    # 合法 5 kb 配对两端应正常累积深度
    assert pileups["c1"].eff_depth[1050] >= 1.0
    assert pileups["c1"].eff_depth[6890] >= 1.0


def test_polypolish_nm_likelihood_weighting_and_tie_fallback() -> None:
    copy_true = _make_dna(600, seed=611)
    copy_dirty = list(copy_true)
    copy_dirty[300] = _mut(copy_dirty[300])
    copy_dirty_s = "".join(copy_dirty)

    # 1) 拷贝间完全一致 -> 严格 50/50 均分
    p_tie = {"a": _ScaffoldPileup(copy_true), "b": _ScaffoldPileup(copy_true)}
    read_tie = list(copy_true[230:380])
    read_tie[70] = _mut(read_tie[70])
    read_tie_s = "".join(read_tie)
    _ingest_sam_stream(
        [
            _sam_line("t1", 0, "a", 231, "150M", read_tie_s),
            _sam_line("t1", 256, "b", 231, "150M", read_tie_s),
        ],
        p_tie,
        is_paired=False,
        use_nm_weighting=True,
    )
    assert abs(p_tie["a"].eff_depth[300] - 0.5) < 1e-5
    assert abs(p_tie["b"].eff_depth[300] - 0.5) < 1e-5

    # 2) 对齐 Polypolish 无偏 1/n 等权分摊 + delta==0 最佳命中标记契约：
    #    拷贝 A (NM:i:0) vs 拷贝 B (NM:i:1): 8 条双映射读段均摊深度各 4.0（不饿死含错拷贝），
    #    同时 best_ref_fwd 精确聚焦至无错拷贝 A (8 vs 0)。
    p_diff = {"a": _ScaffoldPileup(copy_true), "b": _ScaffoldPileup(copy_dirty_s)}
    lines: List[str] = []
    for i in range(8):
        rseq = copy_true[230:380]
        lines.append(_sam_line(f"r{i}", 0, "a", 231, "150M", rseq, extra_tags="NM:i:0"))
        lines.append(_sam_line(f"r{i}", 256, "b", 231, "150M", rseq, extra_tags="NM:i:1"))
    _ingest_sam_stream(lines, p_diff, is_paired=False, use_nm_weighting=True)
    assert abs(p_diff["a"].eff_depth[300] - 4.0) < 1e-5
    assert abs(p_diff["b"].eff_depth[300] - 4.0) < 1e-5
    assert p_diff["a"].best_ref_fwd[300] == 8
    assert p_diff["b"].best_ref_fwd[300] == 0

    # 确认唯一锚定到 b 的真实多读段可修复拷贝 B 的单点错
    p_fix = {"b": _ScaffoldPileup(copy_dirty_s)}
    _ingest_sam_stream(
        [_sam_line(f"f{i}", 0, "b", 231, "150M", copy_true[230:380]) for i in range(6)],
        p_fix,
        is_paired=False,
        use_nm_weighting=True,
    )
    new_seq, n_snp, n_indel = _apply_pileup_edits(p_fix["b"], min_depth=5, min_alt_frac=0.65)
    assert n_snp == 1 and n_indel == 0
    assert new_seq == copy_true


def test_default_k_tiers_and_native_cli_flags_and_skip_polypolish(tmp_path: Path) -> None:
    assert DEFAULT_K_TIERS == "21,31,55,77,99,119"

    fq1 = tmp_path / "r1.fq"
    fq2 = tmp_path / "r2.fq"
    seq = _make_dna(150, seed=620)
    fq1.write_text(f"@r1/1\n{seq}\n+\n{'I' * 150}\n", encoding="utf-8")
    fq2.write_text(f"@r1/2\n{seq}\n+\n{'I' * 150}\n", encoding="utf-8")

    outdir = tmp_path / "out"
    outdir.mkdir()
    unitigs_fa = outdir / "assembly.unitigs.fasta"
    scaf_fa = outdir / "assembly.scaffolds.fasta"
    manifest_json = outdir / "cxx_engine_manifest.json"
    captured_cmd: List[str] = []

    def fake_popen(cmd, **_kwargs):
        captured_cmd.extend(cmd)
        unitigs_fa.write_text(f">ngcs_u1 length=600 cov=20.00 circular=false\n{_make_dna(600, 1)}\n", encoding="utf-8")
        scaf_fa.write_text(
            f">ngcs_s1 length=700 cov=20.00 circular=false\n{_make_dna(300, 2)}{'N' * 100}{_make_dna(300, 3)}\n",
            encoding="utf-8",
        )
        manifest_json.write_text(
            json.dumps(
                {
                    "read_len_mean": 150.0,
                    "tiers": [{"k": 127}],
                    "gap_scaffolds_joined": 1,
                    "total_n_bases": 100,
                    "repeat_status": "IDENTIFIABILITY_LIMIT",
                }
            ),
            encoding="utf-8",
        )

        class _DummyProc:
            stdout = iter([])
            stderr = iter([])

            @staticmethod
            def wait() -> int:
                return 0

        return _DummyProc()

    asm = NGCSSrAssembler(
        threads=4,
        enable_qc=False,
        allow_gap_n=True,
        enable_polypolish=True,
        verbose=False,
    )
    with (
        patch("src.assembly.ngcs.pipeline_sr.build_native_engine_cmd", return_value=(["fake_bin"], Path("fake_bin"), False)),
        patch("src.assembly.ngcs.pipeline_sr.popen_process", side_effect=fake_popen),
        patch("src.assembly.ngcs.runtime.resolve_tool_runner", return_value=(None, False)),
    ):
        res = asm.assemble(str(fq1), str(fq2), str(outdir))

    assert "--scaffold-gaps" in captured_cmd
    assert "--out-scaffolds" in captured_cmd
    assert res["scaffold_gaps_enabled"] is True
    assert res["gap_scaffolds_joined"] == 1
    assert res["total_n_bases"] == 100
    assert res["scaffolds_fasta"] == str(scaf_fa)
    assert res["contigs_fasta"] == str(unitigs_fa)
    assert res["polypolish_stats"] == {"status": "SKIPPED_NO_MINIMAP2"}
    out_lines = (outdir / "assembly.fasta").read_text(encoding="utf-8").splitlines()
    out_seq = "".join(ln.strip() for ln in out_lines if not ln.startswith(">"))
    assert "N" * 100 in out_seq


def test_assembler_step_passes_wave6_flags_and_progress_rules() -> None:
    cmd_sr: List[str] = ["python", "cli.py", "assemble"]
    AssemblerStep._append_optional_flags(
        cmd_sr,
        {"scaffold_gaps": True, "enable_polypolish": True, "meta_consensus": True},
        is_long_read=False,
        is_hybrid=False,
    )
    assert "--scaffold-gaps" in cmd_sr
    assert "--polypolish" in cmd_sr
    assert "--meta-consensus" in cmd_sr

    cmd_lr: List[str] = ["python", "cli.py", "assemble"]
    AssemblerStep._append_optional_flags(
        cmd_lr,
        {"scaffold_gaps": True, "enable_polypolish": True, "meta_consensus": True},
        is_long_read=True,
        is_hybrid=False,
    )
    assert "--scaffold-gaps" not in cmd_lr
    assert "--polypolish" not in cmd_lr
    assert "--meta-consensus" not in cmd_lr

    cmd_hyb: List[str] = ["python", "cli.py", "assemble"]
    AssemblerStep._append_optional_flags(
        cmd_hyb,
        {"scaffold_gaps": True, "enable_polypolish": True, "meta_consensus": True},
        is_long_read=False,
        is_hybrid=True,
    )
    assert "--meta-consensus" not in cmd_hyb

    # 确认新增阶段遥测规则单调覆盖
    p_ec = _match_ngcs_progress("[Stage] Quality-aware read error correction...", is_hybrid=False, is_long_read=False)
    p_mg = _match_ngcs_progress("[Stage] PE overlap read merging...", is_hybrid=False, is_long_read=False)
    p_ph = _match_ngcs_progress("[Stage] Multi-bubble haplotype phasing...", is_hybrid=False, is_long_read=False)
    p_mc = _match_ngcs_progress("[Stage] Meta consensus backbone: collapsed_bubbles=12", is_hybrid=False, is_long_read=False)
    p_ex = _match_ngcs_progress("[Stage] Repeat resolution (ExSpander)...", is_hybrid=False, is_long_read=False)
    p_pl = _match_ngcs_progress("[Stage] Final contig pileup polishing...", is_hybrid=False, is_long_read=False)
    p_sc = _match_ngcs_progress("[Stage] PE gap scaffolding...", is_hybrid=False, is_long_read=False)
    p_pp = _match_ngcs_progress("[PolypolishLite] 第 1/2 轮: SNP=0, Indel=1, 合计=1", is_hybrid=False, is_long_read=False)
    assert p_ec and p_mg and p_ph and p_mc and p_ex and p_pl and p_sc and p_pp
    assert p_ec[0] < p_mg[0] < p_ph[0] < p_mc[0] < p_ex[0] < p_pl[0] < p_sc[0] < p_pp[0]
    _ = PipelineContext("T_W6", Path("."), {})


def test_ngcs_cli_accepts_meta_consensus_flag(tmp_path: Path) -> None:
    from src.assembly.ngcs import cli as ngcs_cli

    fq1 = tmp_path / "c1.fq"
    fq2 = tmp_path / "c2.fq"
    out_dir = tmp_path / "cli_out"
    seq = _make_dna(150, seed=660)
    fq1.write_text(f"@c1/1\n{seq}\n+\n{'I' * 150}\n", encoding="utf-8")
    fq2.write_text(f"@c1/2\n{seq}\n+\n{'I' * 150}\n", encoding="utf-8")
    captured_kwargs: dict = {}

    def fake_sr(*_args, **kwargs):
        captured_kwargs.update(kwargs)
        return {"output_fasta": str(out_dir / "assembly.fasta"), "total_length_bp": 0, "total_contigs": 0}

    with (
        patch("sys.argv", ["ngcs", "assemble", "-1", str(fq1), "-2", str(fq2), "-o", str(out_dir), "--mode", "metagenome", "--meta-consensus", "--quiet"]),
        patch("src.assembly.ngcs.pipeline_sr.assemble_short_reads", side_effect=fake_sr),
    ):
        ngcs_cli.main()
    assert captured_kwargs.get("meta_consensus") is True


def test_assembler_step_syncs_strain_variants_gfa(tmp_path: Path) -> None:
    safe_dir = tmp_path / "safe"
    out_dir = tmp_path / "out"
    safe_dir.mkdir()
    (safe_dir / "assembly.fasta").write_text(">c1\nACGT\n", encoding="utf-8")
    (safe_dir / "strain_variants.gfa").write_text("H\tVN:Z:1.0\n", encoding="utf-8")
    AssemblerStep._sync_assembly_outputs(safe_dir, out_dir, out_dir / "assembly.fasta")
    assert (out_dir / "strain_variants.gfa").exists()
    assert (out_dir / "strain_variants.gfa").read_text(encoding="utf-8") == "H\tVN:Z:1.0\n"


def test_meta_consensus_cli_passthrough_and_default_off(tmp_path: Path) -> None:
    fq1 = tmp_path / "m1.fq"
    fq2 = tmp_path / "m2.fq"
    seq = _make_dna(150, seed=650)
    fq1.write_text(f"@m1/1\n{seq}\n+\n{'I' * 150}\n", encoding="utf-8")
    fq2.write_text(f"@m1/2\n{seq}\n+\n{'I' * 150}\n", encoding="utf-8")

    def _run_case(outdir: Path, meta_consensus: bool) -> tuple[List[str], dict]:
        outdir.mkdir()
        unitigs_fa = outdir / "assembly.unitigs.fasta"
        manifest_json = outdir / "cxx_engine_manifest.json"
        captured: List[str] = []

        def fake_popen(cmd, **_kwargs):
            captured.extend(cmd)
            unitigs_fa.write_text(f">ngcs_u1 length=600 cov=20.00 circular=false\n{_make_dna(600, 9)}\n", encoding="utf-8")
            manifest_json.write_text(
                json.dumps(
                    {
                        "read_len_mean": 150.0,
                        "tiers": [{"k": 119}],
                        "meta_consensus": meta_consensus,
                        "meta_bubbles_collapsed": 2 if meta_consensus else 0,
                        "repeat_status": "FULLY_RESOLVABLE",
                    }
                ),
                encoding="utf-8",
            )

            class _DummyProc:
                stdout = iter([])
                stderr = iter([])

                @staticmethod
                def wait() -> int:
                    return 0

            return _DummyProc()

        asm = NGCSSrAssembler(
            threads=4,
            mode="metagenome",
            enable_qc=False,
            meta_consensus=meta_consensus,
            verbose=False,
        )
        with (
            patch("src.assembly.ngcs.pipeline_sr.build_native_engine_cmd", return_value=(["fake_bin"], Path("fake_bin"), False)),
            patch("src.assembly.ngcs.pipeline_sr.popen_process", side_effect=fake_popen),
        ):
            res = asm.assemble(str(fq1), str(fq2), str(outdir))
        return captured, res

    cmd_off, res_off = _run_case(tmp_path / "out_off", False)
    assert "--meta-consensus" not in cmd_off
    assert "--strain-variants-gfa" not in cmd_off
    assert res_off["meta_consensus_enabled"] is False
    assert res_off["strain_variants_gfa"] == ""

    out_on = tmp_path / "out_on"
    cmd_on, res_on = _run_case(out_on, True)
    assert "--meta-consensus" in cmd_on
    assert "--strain-variants-gfa" in cmd_on
    assert str(out_on / "strain_variants.gfa") in cmd_on
    assert res_on["meta_consensus_enabled"] is True
    assert res_on["strain_variants_gfa"] == str(out_on / "strain_variants.gfa")
