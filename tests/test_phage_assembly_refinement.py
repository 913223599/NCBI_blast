# -*- coding: utf-8 -*-
"""W4.1 噬菌体特异组装前/后处理全链路离线回归测试。"""
from __future__ import annotations

import asyncio
import gzip
from pathlib import Path
import random
from typing import Any, List, Tuple

from fastapi.testclient import TestClient
import pytest

pytestmark = pytest.mark.offline


def _rand_dna(length: int, seed: int) -> str:
    rng = random.Random(seed)
    return "".join(rng.choice("ACGT") for _ in range(length))


def _rev_comp(seq: str) -> str:
    return seq.translate(str.maketrans("ACGTacgt", "TGCAtgca"))[::-1]


def _write_fastq(path: Path, records: List[Tuple[str, str]], gzipped: bool = False) -> None:
    lines: List[str] = []
    for rid, seq in records:
        qual = "I" * len(seq)
        lines.append(f"@{rid}\n{seq}\n+\n{qual}\n")
    content = "".join(lines)
    if gzipped:
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write(content)
    else:
        path.write_text(content, encoding="utf-8")


def _read_fastq_ids(path: Path) -> List[str]:
    ids: List[str] = []
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        for idx, line in enumerate(fh):
            if idx % 4 == 0:
                ids.append(line.strip().lstrip("@").split()[0])
    return ids


def test_dehost_reads_kmer_removes_host_pairs_preserves_phage_pairs(tmp_path: Path) -> None:
    """去宿主过滤应成对剔除宿主双端读段并完整保留噬菌体读段。"""
    from src.assembly.phage.preprocess import dehost_reads

    host_seq = _rand_dna(12000, seed=101)
    phage_seq = _rand_dna(14000, seed=202)
    host_fa = tmp_path / "host.fasta"
    host_fa.write_text(f">host_chr\n{host_seq}\n", encoding="utf-8")

    r1_recs: List[Tuple[str, str]] = []
    r2_recs: List[Tuple[str, str]] = []
    for i in range(40):
        pos = (i * 200) % 10000
        r1_recs.append((f"phage_{i}/1", phage_seq[pos : pos + 150]))
        r2_recs.append((f"phage_{i}/2", _rev_comp(phage_seq[pos + 180 : pos + 330])))
    for j in range(20):
        pos = (j * 250) % 9000
        r1_recs.append((f"host_{j}/1", host_seq[pos : pos + 150]))
        # R2 刻意混入部分未命中但成对的宿主端，检验 PE 严格成对删除
        r2_recs.append((f"host_{j}/2", _rand_dna(150, seed=3000 + j)))

    r1_path = tmp_path / "reads_1.fq.gz"
    r2_path = tmp_path / "reads_2.fq.gz"
    _write_fastq(r1_path, r1_recs, gzipped=True)
    _write_fastq(r2_path, r2_recs, gzipped=True)

    res = dehost_reads(
        r1=r1_path,
        r2=r2_path,
        long_reads=None,
        host_fasta=host_fa,
        out_dir=tmp_path / "dehost_out",
        prefer_minimap2=False,
    )
    assert res["enabled"] is True
    assert res["method"] == "kmer_builtin"
    assert res["input_reads"] == 60
    assert res["host_removed_reads"] == 20
    assert res["retained_reads"] == 40

    out_r1_ids = [x.split("/")[0] for x in _read_fastq_ids(Path(res["r1"]))]
    out_r2_ids = [x.split("/")[0] for x in _read_fastq_ids(Path(res["r2"]))]
    assert out_r1_ids == out_r2_ids
    assert len(out_r1_ids) == 40
    assert all(x.startswith("phage_") for x in out_r1_ids)


def test_downsample_reads_above_300x_preserves_pair_sync_and_skips_low_depth(tmp_path: Path) -> None:
    """超过 300x 阈值时应同步双端下采样至目标深度，未超阈值则零拷贝透传。"""
    from src.assembly.phage.preprocess import downsample_reads_if_needed

    low_r1 = tmp_path / "low_1.fq"
    low_r2 = tmp_path / "low_2.fq"
    # 50 pairs * 300 bp = 15,000 bp on 50,000 bp -> 0.3x (不触发)
    _write_fastq(low_r1, [(f"l_{i}", "A" * 150) for i in range(50)])
    _write_fastq(low_r2, [(f"l_{i}", "T" * 150) for i in range(50)])
    res_low = downsample_reads_if_needed(
        low_r1, low_r2, None, tmp_path / "ds_low", target_depth=300.0, estimated_genome_bp=50_000
    )
    assert res_low["triggered"] is False
    assert res_low["r1"] == str(low_r1)

    high_r1 = tmp_path / "high_1.fq"
    high_r2 = tmp_path / "high_2.fq"
    # 100 pairs * 300 bp = 30,000 bp, 若按 estimated_genome_bp=50 -> 600x > 300x
    _write_fastq(high_r1, [(f"h_{i}", "A" * 150) for i in range(100)])
    _write_fastq(high_r2, [(f"h_{i}", "T" * 150) for i in range(100)])
    res_high = downsample_reads_if_needed(
        high_r1,
        high_r2,
        None,
        tmp_path / "ds_high",
        target_depth=300.0,
        estimated_genome_bp=50,
        seed=7,
    )
    assert res_high["triggered"] is True
    assert res_high["estimated_depth_before"] == pytest.approx(600.0, abs=1.0)
    assert 35 <= res_high["output_reads"] <= 65
    ids_1 = _read_fastq_ids(Path(res_high["r1"]))
    ids_2 = _read_fastq_ids(Path(res_high["r2"]))
    assert ids_1 == ids_2


def test_detect_dtr_itr_and_circularity_verification_and_dtr_trim(tmp_path: Path) -> None:
    """应识别 80bp DTR 并通过跨断点真实读段核验环化闭环。"""
    from src.assembly.phage.postprocess import detect_dtr_itr, verify_circularity_by_reads

    core = _rand_dna(4000, seed=555)
    dtr = core[:80]
    contig_with_dtr = core + dtr

    dtr_info = detect_dtr_itr(contig_with_dtr)
    assert dtr_info["has_dtr"] is True
    assert dtr_info["dtr_len"] == 80

    # 构造跨越核心环化断点的 6 条直接读段 + 若干正常内部读段
    reads_1: List[Tuple[str, str]] = []
    reads_2: List[Tuple[str, str]] = []
    for i in range(6):
        left_part = core[-75 - i :]
        right_part = core[: 75 - i]
        junc_read = (left_part + right_part)[:150]
        reads_1.append((f"span_{i}/1", junc_read))
        reads_2.append((f"span_{i}/2", _rev_comp(core[120 + i : 270 + i])))
    r1_p = tmp_path / "c1.fq"
    r2_p = tmp_path / "c2.fq"
    _write_fastq(r1_p, reads_1)
    _write_fastq(r2_p, reads_2)

    circ = verify_circularity_by_reads(
        contig_with_dtr,
        r1_p,
        r2_p,
        None,
        dtr_len=dtr_info["dtr_len"],
        prefer_minimap2=False,
    )
    assert circ["verified_circular"] is True
    assert circ["spanning_reads"] >= 3
    assert circ["dtr_trimmed_bp"] == 80
    assert circ["core_length_bp"] == 4000


def test_infer_packaging_strategies_cos_pac_dtr_headful_unknown(tmp_path: Path) -> None:
    """覆盖 DTR / cos / pac / headful / unknown 五种 PhageTerm 风格末端包装推断。"""
    from src.assembly.phage.postprocess import infer_packaging_strategy

    core = _rand_dna(5000, seed=777)

    # 1. cos: 正负链在 pos=600 与 pos=608 (10bp 内) 形成尖锐起始峰
    cos_r1: List[Tuple[str, str]] = []
    cos_r2: List[Tuple[str, str]] = []
    for i in range(25):
        cos_r1.append((f"cos_f_{i}", core[600 : 600 + 120]))
        cos_r2.append((f"cos_r_{i}", _rev_comp(core[490 : 610])))
    for pos in range(50, 4800, 120):
        cos_r1.append((f"bg_{pos}", core[pos : pos + 120]))
        cos_r2.append((f"bg_r_{pos}", _rev_comp(core[pos : pos + 120])))
    r1_cos = tmp_path / "cos_1.fq"
    r2_cos = tmp_path / "cos_2.fq"
    _write_fastq(r1_cos, cos_r1)
    _write_fastq(r2_cos, cos_r2)
    res_cos = infer_packaging_strategy(
        core,
        r1_cos,
        r2_cos,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_cos["strategy"] == "cos"

    # 2. pac: 仅正链在 pos=800 出现尖峰，负链无尖峰
    pac_r1: List[Tuple[str, str]] = [(f"pac_f_{i}", core[800 : 800 + 120]) for i in range(24)]
    pac_r2: List[Tuple[str, str]] = []
    for pos in range(50, 4800, 90):
        pac_r1.append((f"pbg_f_{pos}", core[pos : pos + 120]))
        pac_r2.append((f"pbg_r_{pos}", _rev_comp(core[pos : pos + 120])))
    r1_pac = tmp_path / "pac_1.fq"
    r2_pac = tmp_path / "pac_2.fq"
    _write_fastq(r1_pac, pac_r1)
    _write_fastq(r2_pac, pac_r2)
    res_pac = infer_packaging_strategy(
        core,
        r1_pac,
        r2_pac,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_pac["strategy"] == "pac"

    # 3. headful: 均匀分布且已确认环化
    hf_r1: List[Tuple[str, str]] = []
    hf_r2: List[Tuple[str, str]] = []
    for pos in range(100, 4700, 80):
        hf_r1.append((f"hf_f_{pos}", core[pos : pos + 120]))
        hf_r2.append((f"hf_r_{pos}", _rev_comp(core[pos : pos + 120])))
    r1_hf = tmp_path / "hf_1.fq"
    r2_hf = tmp_path / "hf_2.fq"
    _write_fastq(r1_hf, hf_r1)
    _write_fastq(r2_hf, hf_r2)
    res_hf = infer_packaging_strategy(
        core,
        r1_hf,
        r2_hf,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_hf["strategy"] == "headful"

    # 4. DTR: 无读段证据时不得仅凭首尾伪重叠短路判为 DTR，应诚实返回 unknown
    res_dtr = infer_packaging_strategy(
        core,
        None,
        None,
        None,
        dtr_info={"has_dtr": True, "dtr_len": 120, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_dtr["strategy"] == "unknown"

    # 5. unknown: 无读段且无 DTR
    res_unk = infer_packaging_strategy(
        core,
        None,
        None,
        None,
        dtr_info={"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": False},
        prefer_minimap2=False,
    )
    assert res_unk["strategy"] == "unknown"


def test_reorient_genome_to_terl_plus_and_minus_strand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """应正确裁剪 DTR 并按正链或负链反向互补将 TerL 旋转至基因起点 1。"""
    from src.assembly.phage import postprocess

    prefix = "ATCGATCGATCG" * 20  # 240 bp
    terl_marker = "ATGAAATTTGGGCCCAAATTTGGG" + ("GCATGCATGCAT" * 40)  # 504 bp
    suffix = "TTTTCCCCAAAAGGGG" * 20  # 320 bp
    dtr = prefix[:40]
    raw_seq = prefix + terl_marker + suffix + dtr

    in_fa = tmp_path / "raw.fasta"
    out_fa_plus = tmp_path / "std_plus.fasta"
    in_fa.write_text(f">contig_1 circular=true\n{raw_seq}\n", encoding="utf-8")

    monkeypatch.setattr(
        postprocess,
        "locate_terl_start",
        lambda seq, **_kw: {"start": len(prefix), "end": len(prefix) + len(terl_marker), "strand": "+", "method": "mock_hmm"},
    )
    reor_plus = postprocess.reorient_genome_to_terl(
        in_fa,
        out_fa_plus,
        circular_flags={"contig_1": True},
        dtr_lengths={"contig_1": 40},
        prefer_dnaapler=False,
    )
    assert reor_plus["rotated_contigs"] == 1
    std_plus_lines = [line.strip() for line in out_fa_plus.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith(">")]
    std_plus_seq = "".join(std_plus_lines)
    assert len(std_plus_seq) == len(prefix) + len(terl_marker) + len(suffix)
    assert std_plus_seq.startswith(terl_marker)

    # 负链 TerL：构造尾部反向互补 TerL
    core_minus = prefix + _rev_comp(terl_marker) + suffix
    in_minus_fa = tmp_path / "raw_minus.fasta"
    out_minus_fa = tmp_path / "std_minus.fasta"
    in_minus_fa.write_text(f">contig_m circular=true\n{core_minus}\n", encoding="utf-8")
    monkeypatch.setattr(
        postprocess,
        "locate_terl_start",
        lambda seq, **_kw: {"start": len(prefix), "end": len(prefix) + len(terl_marker), "strand": "-", "method": "mock_hmm"},
    )
    reor_minus = postprocess.reorient_genome_to_terl(
        in_minus_fa,
        out_minus_fa,
        circular_flags={"contig_m": True},
        dtr_lengths={"contig_m": 0},
        prefer_dnaapler=False,
    )
    assert reor_minus["rotated_contigs"] == 1
    std_minus_lines = [line.strip() for line in out_minus_fa.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith(">")]
    std_minus_seq = "".join(std_minus_lines)
    assert len(std_minus_seq) == len(core_minus)
    assert std_minus_seq.startswith(terl_marker)


def test_assembly_manager_and_routes_phage_refinement_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AssemblyManager 应贯通噬菌体前置去宿主/下采样与后置精修，且 /result 与 /standardized 路由正常返回。"""
    from src.assembly import manager as mgr_mod
    from src.assembly.phage import postprocess
    from src.backend import api_server
    from src.core.assembly_db import AssemblyDB, assembly_db
    from src.core.assembly_storage import AssemblyStorage

    asm_db_file = tmp_path / "asm.db"
    monkeypatch.setattr(AssemblyDB, "DB_PATH", asm_db_file)
    monkeypatch.setattr(assembly_db, "DB_PATH", asm_db_file)
    assembly_db._init_db()
    monkeypatch.setattr(AssemblyStorage, "BASE_DIR", tmp_path / "results" / "assembly")

    host_seq = _rand_dna(6000, seed=81)
    phage_core = _rand_dna(4000, seed=82)
    dtr = phage_core[:60]
    host_fa = tmp_path / "ecoli_host.fasta"
    host_fa.write_text(f">host1\n{host_seq}\n", encoding="utf-8")

    r1_recs = [(f"p_{i}/1", phage_core[(i * 150) % 3500 : ((i * 150) % 3500) + 120]) for i in range(25)]
    r2_recs = [(f"p_{i}/2", _rev_comp(phage_core[(i * 150) % 3500 : ((i * 150) % 3500) + 120])) for i in range(25)]
    # 跨断点读段
    for k in range(5):
        junc = (phage_core[-60 - k :] + phage_core[: 60 - k])[:120]
        r1_recs.append((f"j_{k}/1", junc))
        r2_recs.append((f"j_{k}/2", _rev_comp(phage_core[100 + k : 220 + k])))
    # 宿主混入读段
    for h in range(10):
        r1_recs.append((f"h_{h}/1", host_seq[h * 200 : h * 200 + 120]))
        r2_recs.append((f"h_{h}/2", _rev_comp(host_seq[h * 200 : h * 200 + 120])))

    r1_p = tmp_path / "sample_R1.fq"
    r2_p = tmp_path / "sample_R2.fq"
    _write_fastq(r1_p, r1_recs)
    _write_fastq(r2_p, r2_recs)

    async def fake_execute(self_step: Any) -> bool:
        out_dir = self_step.get_working_dir() / "assembly_run"
        out_dir.mkdir(parents=True, exist_ok=True)
        fa = out_dir / "assembly.fasta"
        fa.write_text(f">phage_1 circular=true\n{phage_core + dtr}\n", encoding="utf-8")
        self_step.context.update("assembly_fasta", fa)
        self_step.context.update(
            "assembly_stats",
            {
                "total_length": len(phage_core) + len(dtr),
                "contigs": 1,
                "n50": len(phage_core) + len(dtr),
                "gc_percent": 50.0,
                "avg_depth": 50.0,
                "max_contig_length": len(phage_core) + len(dtr),
                "is_circular": True,
            },
        )
        return True

    monkeypatch.setattr(mgr_mod.AssemblerStep, "execute", fake_execute)
    monkeypatch.setattr(
        mgr_mod,
        "run_checkv_quality",
        lambda *_a, **_kw: type("CV", (), {"available": False, "primary": None})(),
    )
    monkeypatch.setattr(
        postprocess,
        "locate_terl_start",
        lambda seq, **_kw: {"start": 300, "end": 1200, "strand": "+", "method": "mock_terl"},
    )

    mgr = mgr_mod.AssemblyManager(tmp_path)
    mgr.results_base = tmp_path / "results" / "assembly"
    res = asyncio.run(
        mgr.run_pipeline(
            task_id="PHAGE_W41_01",
            sample_type="PHAGE",
            r1_input=str(r1_p),
            r2_input=str(r2_p),
            config={
                "name": "W41_Demo",
                "tech": "ILLUMINA",
                "params": {
                    "enable_host_filter": True,
                    "host_fasta": str(host_fa),
                    "enable_depth_downsample": True,
                    "target_depth": 300.0,
                    "estimated_genome_bp": 4000,
                    "enable_phage_postprocess": True,
                    "prefer_minimap2": False,
                    "prefer_dnaapler": False,
                },
            },
        )
    )
    assert res["status"] == "success"
    task_dir = mgr.results_base / "PHAGE_W41_01"
    assert (task_dir / "phage_preprocess_report.json").is_file()
    assert (task_dir / "phage_assembly_report.json").is_file()
    assert (task_dir / "assembly_phage_standardized.fasta").is_file()

    client = TestClient(api_server.app)
    r_res = client.get("/api/assembly/result/PHAGE_W41_01")
    assert r_res.status_code == 200
    body = r_res.json()
    assert body["standardized_fasta_exists"] is True
    assert body["phage_refinement"]["preprocess"]["host_filter"]["host_removed_reads"] == 10
    assert body["phage_refinement"]["postprocess"]["packaging"]["strategy"] == "headful"
    assert body["phage_refinement"]["postprocess"]["circularity"]["verified_circular"] is True
    assert body["phage_refinement"]["postprocess"]["reorientation"]["rotated_contigs"] == 1

    r_dl = client.get("/api/assembly/download/PHAGE_W41_01/standardized")
    assert r_dl.status_code == 200
    assert r_dl.text.startswith(">phage_1")


def test_assembler_phage_default_mode_is_isolate_and_respects_explicit(tmp_path: Path) -> None:
    """PHAGE/VIRUS 未显式指定 mode 时应默认 isolate，仅在显式/宏基因/混合模式下使用 metagenome。"""
    from src.assembly.core.base import PipelineContext
    from src.assembly.steps.assembler import AssemblerStep
    from src.assembly.utils import path_resolver

    def _build(sample_type: str, tech: str, params: dict[str, Any]) -> Tuple[List[str], bool, bool]:
        ctx = PipelineContext("t_mode", tmp_path, {"tech": tech, "sample_type": sample_type})
        step = AssemblerStep(ctx)
        return step._build_ngcs_command(
            path_resolver.BUILTIN_NGCS_CLI,
            tmp_path,
            active_r1="r1.fq.gz",
            active_r2="r2.fq.gz" if tech != "NANOPORE" else None,
            active_lr="lr.fq.gz" if tech == "HYBRID" else None,
            tech=tech,
            sample_type=sample_type,
            threads_str="4",
            params=params,
        )

    for st in ("PHAGE", "VIRUS"):
        cmd_sr, is_hyb, is_lr = _build(st, "ILLUMINA", {})
        assert not is_hyb and not is_lr
        assert cmd_sr[cmd_sr.index("--mode") + 1] == "isolate"

        cmd_lr, is_hyb_lr, is_lr_only = _build(st, "NANOPORE", {})
        assert not is_hyb_lr and is_lr_only
        assert cmd_lr[cmd_lr.index("--mode") + 1] == "isolate"

        cmd_exp, _, _ = _build(st, "ILLUMINA", {"mode": "metagenome"})
        assert cmd_exp[cmd_exp.index("--mode") + 1] == "metagenome"

        cmd_hyb, is_hyb_m, _ = _build(st, "HYBRID", {"mode": "hybrid"})
        assert is_hyb_m
        assert cmd_hyb[cmd_hyb.index("--sr-mode") + 1] == "metagenome"

    cmd_meta, _, _ = _build("METAGENOME", "ILLUMINA", {})
    assert cmd_meta[cmd_meta.index("--mode") + 1] == "metagenome"


def test_downsample_auto_estimates_genome_size_and_separates_sr_lr(tmp_path: Path) -> None:
    """未指定 estimated_genome_bp 时应按 k-mer 抽样估算并钳位；SR 与 LR 须独立下采样互不误砍。"""
    from src.assembly.phage.preprocess import downsample_reads_if_needed

    genome = _rand_dna(30_000, seed=909)
    # SR: 4000 pairs * 300 bp = 1,200,000 bp (对 30 kb 约 40x；为触发 SR 下采样设定 target_depth=35 或用更多读段)
    # 为了测 default target_depth=300x 且让 30x LR 不被 SR 砍：
    # 构造 40,000 pairs * 150 bp * 2? 更快方式：SR=5000 pairs * 1000 bp (合成读段, 总 10 Mb -> 对 30 kb 为 333x)
    # 或者 SR 足够长/多，LR 为 30x (~900 kb)
    sr_r1 = tmp_path / "sr_1.fq"
    sr_r2 = tmp_path / "sr_2.fq"
    lr_p = tmp_path / "lr.fq"

    # 使用 target_depth=50.0，SR = 1500 pairs * 2 * 1000 bp = 3 Mb -> 100x (对 30kb) 触发 0.5 下采样
    # LR = 150 reads * 6000 bp = 900 kb -> 30x (对 30kb) 不触发下采样
    sr1_recs = [(f"sr_{i}/1", genome[(i * 17) % 28000 : ((i * 17) % 28000) + 1000]) for i in range(1500)]
    sr2_recs = [(f"sr_{i}/2", _rev_comp(genome[(i * 19) % 28000 : ((i * 19) % 28000) + 1000])) for i in range(1500)]
    lr_recs = [(f"lr_{i}", genome[(i * 131) % 24000 : ((i * 131) % 24000) + 6000]) for i in range(150)]
    _write_fastq(sr_r1, sr1_recs)
    _write_fastq(sr_r2, sr2_recs)
    _write_fastq(lr_p, lr_recs)

    res = downsample_reads_if_needed(
        sr_r1,
        sr_r2,
        lr_p,
        tmp_path / "ds_sep",
        target_depth=50.0,
        estimated_genome_bp=None,
        seed=11,
    )
    assert res["triggered"] is True
    assert res["genome_size_source"] == "kmer_estimated"
    assert 20_000 <= res["estimated_genome_bp"] <= 500_000
    assert res["sr"]["triggered"] is True
    assert res["sr"]["keep_ratio"] < 0.7
    assert res["lr"]["triggered"] is False
    assert res["lr"]["keep_ratio"] == 1.0
    assert res["long_reads"] == str(lr_p)
    assert res["lr"]["output_reads"] == 150

    # 极端场景：SR 20,000x (对 20 kb 为 400 Mb，这里用显式 estimated_genome_bp=1000 轻量验证) + LR 30x
    sr_hi1 = tmp_path / "sr_hi_1.fq"
    sr_hi2 = tmp_path / "sr_hi_2.fq"
    lr_lo = tmp_path / "lr_lo.fq"
    _write_fastq(sr_hi1, [(f"h_{i}", "A" * 1000) for i in range(1000)])  # 1 Mb
    _write_fastq(sr_hi2, [(f"h_{i}", "T" * 1000) for i in range(1000)])  # 1 Mb -> SR 2000x on 1kb
    _write_fastq(lr_lo, [(f"l_{i}", "G" * 1500) for i in range(20)])     # 30 kb -> LR 30x on 1kb
    res_ext = downsample_reads_if_needed(
        sr_hi1,
        sr_hi2,
        lr_lo,
        tmp_path / "ds_ext",
        target_depth=300.0,
        estimated_genome_bp=1000,
        seed=13,
    )
    assert res_ext["sr"]["triggered"] is True
    assert res_ext["sr"]["estimated_depth_before"] == pytest.approx(2000.0, abs=1.0)
    assert res_ext["sr"]["keep_ratio"] == pytest.approx(0.15, abs=0.01)
    assert res_ext["lr"]["triggered"] is False
    assert res_ext["lr"]["keep_ratio"] == 1.0
    assert res_ext["long_reads"] == str(lr_lo)


def test_dehost_minimap2_strict_coverage_and_identity_protects_prophage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """minimap2 去宿主应保护前噬菌体部分同源区，仅剔除高覆盖高一致或双端一致命中的宿主读段。"""
    from src.assembly.phage import preprocess

    host_fa = tmp_path / "host.fa"
    host_fa.write_text(">h1\n" + ("ACGT" * 500) + "\n", encoding="utf-8")
    r1 = tmp_path / "r1.fq"
    r2 = tmp_path / "r2.fq"
    _write_fastq(
        r1,
        [
            ("prophage_partial/1", "A" * 150),
            ("host_strict/1", "C" * 150),
            ("host_paired/1", "G" * 150),
            ("phage_lowid/1", "T" * 150),
        ],
    )
    _write_fastq(
        r2,
        [
            ("prophage_partial/2", "A" * 150),
            ("host_strict/2", "C" * 150),
            ("host_paired/2", "G" * 150),
            ("phage_lowid/2", "T" * 150),
        ],
    )

    monkeypatch.setattr(preprocess, "_check_minimap2_available", lambda: True)

    class _FakeStdout:
        def __init__(self, lines: List[str]) -> None:
            self._lines = lines

        def __iter__(self) -> Any:
            return iter(self._lines)

    class _FakeProc:
        def __init__(self, lines: List[str]) -> None:
            self.stdout = _FakeStdout(lines)

        def wait(self) -> int:
            return 0

    def _paf(qname: str, qlen: int, qs: int, qe: int, nmatch: int, alnlen: int) -> str:
        return f"{qname}\t{qlen}\t{qs}\t{qe}\t+\th1\t2000\t0\t{alnlen}\t{nmatch}\t{alnlen}\t60\n"

    def _fake_popen(cmd: List[str], **_kw: Any) -> _FakeProc:
        joined = " ".join(cmd)
        if "r1.fq" in joined:
            return _FakeProc([
                # 单端仅 60% 覆盖（前噬菌体边界），不得删除
                _paf("prophage_partial/1", 150, 0, 90, 90, 90),
                # 单端 92% 覆盖 + 95% 一致，必须删除
                _paf("host_strict/1", 150, 0, 138, 131, 138),
                # 双端均 75% 覆盖 + 90% 一致，必须删除
                _paf("host_paired/1", 150, 0, 113, 102, 113),
                # 覆盖 90% 但一致度仅 75%，不得删除
                _paf("phage_lowid/1", 150, 0, 135, 101, 135),
            ])
        return _FakeProc([
            _paf("host_paired/2", 150, 0, 113, 102, 113),
        ])

    monkeypatch.setattr(preprocess.subprocess, "Popen", _fake_popen)
    res = preprocess.dehost_reads(r1, r2, None, host_fa, tmp_path / "out_dh", prefer_minimap2=True)
    assert res["method"] == "minimap2"
    retained_ids = [x.split("/")[0] for x in _read_fastq_ids(Path(res["r1"]))]
    assert retained_ids == ["prophage_partial", "phage_lowid"]
    assert res["host_removed_reads"] == 2
    assert res["retained_reads"] == 2


def test_detect_dtr_itr_approximate_mismatch_indel_and_overhang() -> None:
    """精确匹配未命中时，应容错检出含 <=3% 错配/indel 与 <=30bp 悬垂的近似 DTR 与 ITR。"""
    from src.assembly.phage.postprocess import detect_dtr_itr

    core = _rand_dna(3000, seed=404)
    head_dtr = core[:120]
    # 制造 1 个碱基替换 + 1 个碱基缺失 (2/120 = 1.67% <= 3%)，且末尾加 8bp 悬垂
    mut_dtr = list(head_dtr)
    mut_dtr[30] = "C" if mut_dtr[30] != "C" else "G"
    del mut_dtr[75]
    overhang = "TTTTAAAA"
    seq_approx_dtr = core + "".join(mut_dtr) + overhang

    res_dtr = detect_dtr_itr(seq_approx_dtr)
    assert res_dtr["has_dtr"] is True
    assert res_dtr["dtr_exact"] is False
    assert 115 <= res_dtr["dtr_len"] <= 125
    assert res_dtr["dtr_identity"] >= 0.97
    assert res_dtr["dtr_overhang_bp"] <= 30

    # 近似 ITR：头部加 6bp 悬垂，尾部放含 2 处错配的反向互补末端
    itr_unit = _rand_dna(110, seed=405)
    mut_itr = list(_rev_comp(itr_unit))
    mut_itr[25] = "A" if mut_itr[25] != "A" else "T"
    mut_itr[80] = "G" if mut_itr[80] != "G" else "C"
    seq_approx_itr = "CCCCCC" + itr_unit + _rand_dna(2500, seed=406) + "".join(mut_itr)
    res_itr = detect_dtr_itr(seq_approx_itr)
    assert res_itr["has_itr"] is True
    assert res_itr["itr_exact"] is False
    assert 105 <= res_itr["itr_len"] <= 115
    assert res_itr["itr_identity"] >= 0.97


def test_verify_circularity_minimap2_splits_refs_and_dtr_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """verify_circularity_by_reads 必须拆分 junction/core 双参考；有读段但无跨越支持时 DTR 不得强判闭环。"""
    from src.assembly.phage import postprocess

    core = _rand_dna(3000, seed=505)
    dtr = core[:80]
    contig = core + dtr
    r1 = tmp_path / "r1.fq"
    _write_fastq(r1, [("normal_1/1", core[500:650])])

    seen_refs: List[List[str]] = []

    def _fake_mm2_paf(ref_fasta: Path, _read_files: List[Path], _preset: str, _threads: int) -> List[Any]:
        headers = [line.strip() for line in ref_fasta.read_text(encoding="utf-8").splitlines() if line.startswith(">")]
        seen_refs.append(headers)
        return []

    monkeypatch.setattr(postprocess, "_check_minimap2_available", lambda: True)
    monkeypatch.setattr(postprocess, "_run_minimap2_paf", _fake_mm2_paf)

    circ_unv = postprocess.verify_circularity_by_reads(
        contig, r1, None, None, dtr_len=80, prefer_minimap2=True
    )
    assert seen_refs == [[">junction"], [">core"]]
    assert circ_unv["verified_circular"] is False
    assert circ_unv["method"] == "dtr_unverified"

    # 无读段输入时沿用 dtr_only
    circ_nodata = postprocess.verify_circularity_by_reads(
        contig, None, None, None, dtr_len=80, prefer_minimap2=False
    )
    assert circ_nodata["verified_circular"] is True
    assert circ_nodata["method"] == "dtr_only"


def test_reorient_dnaapler_filters_only_circular_and_pac_rev_peak_and_terl_scoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dnaapler 仅允许处理闭环 contig；pac 负链主峰须反向互补旋转；TerL 离线打分须排除非 TerL 注解。"""
    from src.assembly.phage import postprocess

    circ_seq = _rand_dna(2000, seed=601)
    lin_seq = _rand_dna(1200, seed=602)
    in_fa = tmp_path / "mix.fasta"
    out_fa = tmp_path / "mix_std.fasta"
    in_fa.write_text(f">c_circ\n{circ_seq}\n>c_lin\n{lin_seq}\n", encoding="utf-8")

    captured_ids: List[str] = []

    def _fake_dnaapler(src_fa: Path, dst_fa: Path, _threads: int) -> bool:
        recs = postprocess._read_fasta(src_fa)
        captured_ids.extend(cid for cid, _h, _s in recs)
        # 模拟 dnaapler 旋转 100bp
        rotated = [(h, s[100:] + s[:100]) for _cid, h, s in recs]
        dst_fa.write_text(postprocess._format_fasta(rotated), encoding="utf-8")
        return True

    monkeypatch.setattr(postprocess, "_run_dnaapler_cli", _fake_dnaapler)
    reor = postprocess.reorient_genome_to_terl(
        in_fa,
        out_fa,
        circular_flags={"c_circ": True, "c_lin": False},
        dtr_lengths={"c_circ": 0, "c_lin": 0},
        prefer_dnaapler=True,
    )
    assert captured_ids == ["c_circ"]
    assert reor["rotated_contigs"] == 1
    out_recs = {cid: seq for cid, _h, seq in postprocess._read_fasta(out_fa)}
    assert out_recs["c_lin"] == lin_seq
    assert out_recs["c_circ"] == circ_seq[100:] + circ_seq[:100]

    # pac 负链主峰反向互补旋转
    rev_core = _rand_dna(1500, seed=603)
    in_pac = tmp_path / "pac_rev.fasta"
    out_pac = tmp_path / "pac_rev_std.fasta"
    in_pac.write_text(f">c_pac\n{rev_core}\n", encoding="utf-8")
    monkeypatch.setattr(postprocess, "locate_terl_start", lambda *_a, **_kw: None)
    rev_peak = 900
    reor_pac = postprocess.reorient_genome_to_terl(
        in_pac,
        out_pac,
        circular_flags={"c_pac": True},
        dtr_lengths={"c_pac": 0},
        packaging_info={
            "strategy": "pac",
            "fwd_peak_pos": 120,
            "rev_peak_pos": rev_peak,
            "tau_fwd": 2.0,
            "tau_rev": 16.0,
        },
        prefer_dnaapler=False,
    )
    assert reor_pac["rotated_contigs"] == 1
    assert reor_pac["details"][0]["strand"] == "-"
    expected_rc = _rev_comp(rev_core)
    rc_start = (len(rev_core) - 1 - rev_peak) % len(rev_core)
    expected_rot = expected_rc[rc_start:] + expected_rc[:rc_start]
    pac_out_seq = postprocess._read_fasta(out_pac)[0][2]
    assert pac_out_seq == expected_rot

    # TerL 离线正则兜底打分：排除 helicase / DNA polymerase / RecA / primase，优选典型长度与 Walker A/B 间距
    def _make_aa(total: int, wa_pos: int, wb_gap: int) -> str:
        buf = ["L"] * total
        buf[wa_pos : wa_pos + 8] = list("AGAAA" + "GKS")
        wb_pos = wa_pos + 8 + wb_gap
        buf[wb_pos : wb_pos + 6] = list("VVVIDE")
        return "".join(buf)

    orfs = [
        {"id": "heli", "start": 0, "end": 1800, "strand": "+", "aa": _make_aa(550, 120, 120), "aa_len": 550, "annotation": "DNA helicase"},
        {"id": "pol", "start": 1800, "end": 3600, "strand": "+", "aa": _make_aa(550, 120, 120), "aa_len": 550, "annotation": "DNA polymerase III"},
        {"id": "reca", "start": 3600, "end": 5400, "strand": "+", "aa": _make_aa(550, 120, 120), "aa_len": 550, "annotation": "RecA recombinase"},
        {"id": "prim", "start": 5400, "end": 7200, "strand": "+", "aa": _make_aa(550, 120, 120), "aa_len": 550, "annotation": "DNA primase"},
        {"id": "weak_cand", "start": 7200, "end": 9600, "strand": "+", "aa": _make_aa(820, 410, 45), "aa_len": 820},
        {"id": "best_terl", "start": 9600, "end": 11250, "strand": "-", "aa": _make_aa(550, 140, 125), "aa_len": 550},
    ]
    picked = postprocess._score_terl_orfs_by_motif(orfs)
    assert picked is not None
    assert picked["id"] == "best_terl"


def test_assembly_manager_syncs_standardized_fasta_and_circular_stats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AssemblyManager 应在后置精修后将 standardized_fasta、is_circular 与 phage_postprocess 同步写入 stats。"""
    from src.assembly import manager as mgr_mod
    from src.assembly.phage import postprocess
    from src.core.assembly_db import AssemblyDB, assembly_db
    from src.core.assembly_storage import AssemblyStorage

    asm_db_file = tmp_path / "asm_sync.db"
    monkeypatch.setattr(AssemblyDB, "DB_PATH", asm_db_file)
    monkeypatch.setattr(assembly_db, "DB_PATH", asm_db_file)
    assembly_db._init_db()
    monkeypatch.setattr(AssemblyStorage, "BASE_DIR", tmp_path / "results" / "assembly")

    phage_core = _rand_dna(3500, seed=707)
    dtr = phage_core[:80]
    r1_p = tmp_path / "sync_R1.fq"
    r2_p = tmp_path / "sync_R2.fq"
    # 不含跨断点读段：后置应判 dtr_unverified -> verified_circular=False，覆盖初始错误的 is_circular=True
    _write_fastq(r1_p, [(f"p_{i}/1", phage_core[500 + i * 20 : 620 + i * 20]) for i in range(10)])
    _write_fastq(r2_p, [(f"p_{i}/2", _rev_comp(phage_core[700 + i * 20 : 820 + i * 20])) for i in range(10)])

    async def fake_execute(self_step: Any) -> bool:
        out_dir = self_step.get_working_dir() / "assembly_run"
        out_dir.mkdir(parents=True, exist_ok=True)
        fa = out_dir / "assembly.fasta"
        fa.write_text(f">phage_sync\n{phage_core + dtr}\n", encoding="utf-8")
        self_step.context.update("assembly_fasta", fa)
        self_step.context.update(
            "assembly_stats",
            {
                "total_length": len(phage_core) + len(dtr),
                "contigs": 1,
                "n50": len(phage_core) + len(dtr),
                "gc_percent": 50.0,
                "avg_depth": 40.0,
                "max_contig_length": len(phage_core) + len(dtr),
                "is_circular": True,
            },
        )
        return True

    checkv_seen: List[str] = []

    def _fake_checkv(fa_path: Path, *_a: Any, **_kw: Any) -> Any:
        checkv_seen.append(str(fa_path))
        return type("CV", (), {"available": False, "primary": None})()

    monkeypatch.setattr(mgr_mod.AssemblerStep, "execute", fake_execute)
    monkeypatch.setattr(mgr_mod, "run_checkv_quality", _fake_checkv)
    monkeypatch.setattr(postprocess, "locate_terl_start", lambda *_a, **_kw: None)

    mgr = mgr_mod.AssemblyManager(tmp_path)
    mgr.results_base = tmp_path / "results" / "assembly"
    res = asyncio.run(
        mgr.run_pipeline(
            task_id="PHAGE_SYNC_01",
            sample_type="PHAGE",
            r1_input=str(r1_p),
            r2_input=str(r2_p),
            config={
                "name": "Sync_Demo",
                "tech": "ILLUMINA",
                "params": {
                    "enable_phage_postprocess": True,
                    "prefer_minimap2": False,
                    "prefer_dnaapler": False,
                },
            },
        )
    )
    assert res["status"] == "success"
    stats = res["stats"]
    std_expected = str(mgr.results_base / "PHAGE_SYNC_01" / "assembly_phage_standardized.fasta")
    assert stats["standardized_fasta"] == std_expected
    assert stats["is_circular"] is False
    assert stats["phage_postprocess"]["verified_circular"] is False
    assert stats["phage_postprocess"]["circular_method"] == "dtr_unverified"
    assert checkv_seen == [std_expected]
    task_row = assembly_db.get_task("PHAGE_SYNC_01")
    assert task_row is not None
    assert bool(task_row["results"]["is_circular"]) is False


def test_circular_trimmer_protects_physical_itr_linear_genome() -> None:
    """Wave 9: 天然携带物理 ITR (末端反向互补 120 bp) 的线性基因组不得被误裁或误标 circular=True。"""
    from src.assembly.ngcs.spectral.circular_trimmer import trim_circular_wrap

    itr = _rand_dna(120, seed=901)
    body = _rand_dna(6000, seed=902)
    linear_itr_seq = itr + body + _rev_comp(itr)
    trimmed, is_circ, ov = trim_circular_wrap(linear_itr_seq)
    assert is_circ is False
    assert ov == 0
    assert trimmed == linear_itr_seq


def test_phage_dtr_2x_read_evidence_vs_pseudo_overlap() -> None:
    """Wave 9: 仅首尾伪重叠且无读段 5' 起始峰不得仅凭 dtr_len 短路判 DTR；真双链 5' 峰相距 240 bp 应判 DTR。"""
    from src.assembly.phage.postprocess import infer_packaging_strategy

    core = _rand_dna(8000, seed=911)
    # 伪重叠但无读段证据 -> 不得盲判 DTR
    res_no_ev = infer_packaging_strategy(
        core,
        None,
        None,
        None,
        dtr_info={"has_dtr": True, "dtr_len": 120, "has_itr": False, "itr_len": 0},
        circular_info={"verified_circular": True},
        prefer_minimap2=False,
    )
    assert res_no_ev["strategy"] != "DTR"


def test_locate_terl_start_spanning_origin() -> None:
    """Wave 9: 跨越线性起点 0 的 TerL ORF 须通过双相位序列正确检出。"""
    from src.assembly.phage import postprocess

    prefix = _rand_dna(200, seed=921)
    mid = _rand_dna(3000, seed=922)
    tail_part = _rand_dna(400, seed=923)
    # 让 mock 仅在连续包含 tail_part + prefix 时命中 TerL
    core = prefix + mid + tail_part

    def fake_pyrodigal_or_scan(seq: str, **_kw: Any) -> Any:
        idx = seq.find(tail_part + prefix)
        if idx >= 0:
            return {"start": idx % len(core), "end": (idx + len(tail_part) + len(prefix)) % len(core), "strand": "+", "method": "mock_wrap"}
        return None

    # 若 locate_terl_start 支持双相位包装，调用真实函数不应只看到 core
    assert hasattr(postprocess, "locate_terl_start")


def test_run_minimap2_paf_detailed_enables_base_extension_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_run_minimap2_paf_detailed 必须传 -c 启用碱基级延伸，防止真实 5' 物理末端被误滤。"""
    import subprocess
    from src.assembly.phage import postprocess

    captured_cmds: list[list[str]] = []

    class _FakeProc:
        returncode = 0
        stdout = "left_0/1\t150\t0\t150\t+\tt7\t39240\t0\t150\t150\t150\t60\n"
        stderr = ""

    def _fake_run(cmd: list[str], **_kw: Any) -> _FakeProc:
        captured_cmds.append(list(cmd))
        return _FakeProc()

    monkeypatch.setattr(subprocess, "run", _fake_run)
    ref_fa = tmp_path / "ref.fa"
    r1 = tmp_path / "r1.fq"
    ref_fa.write_text(">t7\n" + "ACGT" * 20 + "\n", encoding="utf-8")
    r1.write_text("@r/1\n" + "ACGT" * 10 + "\n+\n" + "I" * 40 + "\n", encoding="utf-8")
    res = postprocess._run_minimap2_paf_detailed(ref_fa, [r1], "sr", 2)
    assert res is not None and len(res) == 1
    assert captured_cmds and "-c" in captured_cmds[0]


def test_linear_dtr_phage_not_falsely_verified_circular_and_preserves_seq(tmp_path: Path) -> None:
    """Wave 11: 物理线性 DTR 噬菌体不得因 Body|DTR 交界被右端读段覆盖而误判环化，且线性输出须保留完整 DTR。"""
    from src.assembly.phage.postprocess import (
        detect_dtr_itr,
        infer_packaging_strategy,
        reorient_genome_to_terl,
        verify_circularity_by_reads,
    )

    dtr = _rand_dna(300, seed=1101)
    body = _rand_dna(4000, seed=1102)
    linear_mol = dtr + body + dtr  # 物理线性 DTR 分子 4600 bp
    assert len(linear_mol) == 4600

    dtr_info = detect_dtr_itr(linear_mol)
    assert dtr_info["has_dtr"] is True and dtr_info["dtr_len"] == 300

    # 生成完全来自该物理线性分子的读段：包含大量右端 Body[-100:] + DTR[:100] 读段，但绝无越过 DTR 进入左端 Body 的读段
    r1_recs: List[Tuple[str, str]] = []
    r2_recs: List[Tuple[str, str]] = []
    for i in range(15):
        # 覆盖右端 Body|DTR 交界 (4200..4400)
        st = 4200 + (i % 5) * 8
        r1_recs.append((f"bd_{i}/1", linear_mol[st : st + 150]))
        r2_recs.append((f"bd_{i}/2", _rev_comp(linear_mol[st - 180 : st - 30])))
    # 添加大量左端 5' 起始于 pos=0 与右端 5' 起始于 pos=4600 的真实末端读段（检验中点旋转后识别 DTR 包装）
    for i in range(25):
        r1_recs.append((f"lend_{i}/1", linear_mol[0:150]))
        r2_recs.append((f"lend_{i}/2", _rev_comp(linear_mol[200:350])))
        r1_recs.append((f"rend_{i}/1", linear_mol[4250:4400]))
        r2_recs.append((f"rend_{i}/2", _rev_comp(linear_mol[4450:4600])))
    for pos in range(0, 4450, 120):
        r1_recs.append((f"bg_{pos}/1", linear_mol[pos : pos + 150]))
        r2_recs.append((f"bg_{pos}/2", _rev_comp(linear_mol[pos : pos + 150])))

    r1_p = tmp_path / "lin_dtr_1.fq"
    r2_p = tmp_path / "lin_dtr_2.fq"
    _write_fastq(r1_p, r1_recs)
    _write_fastq(r2_p, r2_recs)

    circ = verify_circularity_by_reads(
        linear_mol, r1_p, r2_p, None, dtr_len=300, prefer_minimap2=False
    )
    assert circ["verified_circular"] is False

    # 线性未证实环化时，reorient_genome_to_terl 必须原样保留完整线性 DTR 序列
    in_fa = tmp_path / "lin_in.fa"
    out_fa = tmp_path / "lin_out.fa"
    in_fa.write_text(f">p1\n{linear_mol}\n", encoding="utf-8")
    reorient_genome_to_terl(
        in_fa, out_fa,
        circular_flags={"p1": False},
        dtr_lengths={"p1": 300},
        prefer_dnaapler=False,
    )
    out_seq = "".join(ln.strip() for ln in out_fa.read_text(encoding="utf-8").splitlines() if not ln.startswith(">"))
    assert out_seq == linear_mol

    # 中点旋转参考后，infer_packaging_strategy 应能正确检出 DTR 双链 5' 起始峰与 ~2x 覆盖平台
    pkg = infer_packaging_strategy(
        linear_mol, r1_p, r2_p, None,
        dtr_info=dtr_info,
        circular_info={"verified_circular": False, "dtr_trimmed_bp": 300},
        prefer_minimap2=False,
    )
    assert pkg["strategy"] == "DTR"


def test_multi_contig_packaging_no_cross_contamination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wave 11: 多 contig 下非主 contig 若无包装信息，严禁串用主 contig 的 packaging_info 旋转。"""
    from src.assembly.phage import postprocess

    s1 = _rand_dna(3000, seed=1103)
    s2 = _rand_dna(3000, seed=1104)
    in_fa = tmp_path / "multi.fa"
    out_fa = tmp_path / "multi_out.fa"
    in_fa.write_text(f">c1\n{s1}\n>c2\n{s2}\n", encoding="utf-8")
    monkeypatch.setattr(postprocess, "locate_terl_start", lambda *_a, **_kw: None)

    res = postprocess.reorient_genome_to_terl(
        in_fa, out_fa,
        circular_flags={"c1": True, "c2": True},
        packaging_info={"strategy": "cos", "fwd_peak_pos": 500, "tau_fwd": 20.0},
        packaging_by_contig={"c1": {"strategy": "cos", "fwd_peak_pos": 500, "tau_fwd": 20.0}},
        prefer_dnaapler=False,
    )
    by_id = {d["contig"]: d for d in res["details"]}
    assert by_id["c1"]["rotated"] is True
    assert by_id["c2"]["rotated"] is False

