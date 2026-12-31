# -*- coding: utf-8 -*-
"""
基因组共线性分析引擎离线单元测试（先写测试后实现）。
覆盖：
1. 合成拼接多 Contig 基因组（含正向共线性、反向倒位、跨位置易位、未定位质粒 Contig、特异插入岛）
2. 多 Contig 参考引导重排与定向（含重排 FASTA 还原与区间 DNA 切片）
3. 单条环状噬菌体基因组跨末端回绕自动旋转对齐
4. 离线 Minimizer 降级比对与本地 BLAST+（可用时）比对双路径一致性
5. 蛋白/混合模式（含注释 GBK 解析与可选原位 ORF 预测兼容）
6. SyntenyDB(BaseTaskDB) 持久化与重启自愈、SyntenyQueue 取消/挂起/恢复与 Manager 磁盘回读
"""
from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import List

import pytest

pytestmark = pytest.mark.offline


def _revcomp(seq: str) -> str:
    return seq.translate(str.maketrans("ACGTNacgtn", "TGCANtgcan"))[::-1]


def _mutate(seq: str, rate: float, seed: int) -> str:
    rng = random.Random(seed)
    alts = {"A": "CGT", "C": "AGT", "G": "ACT", "T": "ACG"}
    chars = list(seq)
    for idx, ch in enumerate(chars):
        if ch in alts and rng.random() < rate:
            chars[idx] = rng.choice(alts[ch])
    return "".join(chars)


def _random_dna(length: int, seed: int) -> str:
    rng = random.Random(seed)
    return "".join(rng.choice("ACGT") for _ in range(length))


def _write_fasta(path: Path, records: List[tuple[str, str]]) -> Path:
    lines: List[str] = []
    for header, seq in records:
        lines.append(f">{header}")
        for i in range(0, len(seq), 80):
            lines.append(seq[i : i + 80])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _build_synthetic_genomes(tmp_path: Path) -> dict[str, Path]:
    """
    构造受控的真实感拼接基因组夹具：
    - ref.fasta: 24,000 bp 单条参考基因组，划分为 4 个 6,000 bp 区间 (S1, S2, S3, S4)
    - draft_rearranged.fasta: 拼接草图（故意打乱 Contig 顺序并翻转方向）：
        - contig_unplaced: 2,200 bp 完全无关质粒序列（应标为 unplaced=True）
        - contig_tail: S4 正链 + 1,800 bp 独有插入岛（应检出特异插入岛）
        - contig_mid_inv: S2 的反向互补（被自动翻转后与 ref 共线；或在单 contig 内做局部倒位）
        - contig_head: S1 正链
      同时构造单条完整染色体 genome_sv.fasta：S1(+) + revcomp(S2) [真实倒位] + S3(+) + 2,000 bp 插入岛 + S4(+)
    - circular_shifted.fasta: ref 环形旋转 7,500 bp 后的噬菌体拼接序列（含 circular=true）
    """
    s1 = _random_dna(6000, seed=101)
    s2 = _random_dna(6000, seed=202)
    s3 = _random_dna(6000, seed=303)
    s4 = _random_dna(6000, seed=404)
    ref_seq = s1 + s2 + s3 + s4

    island_seq = _random_dna(2200, seed=505)
    unplaced_seq = _random_dna(2400, seed=606)

    ref_fa = _write_fasta(tmp_path / "ref.fasta", [("ref_chr1 length=24000 circular=true", ref_seq)])

    # 多 Contig 乱序 + 反链草图
    draft_fa = _write_fasta(
        tmp_path / "draft_rearranged.fasta",
        [
            ("contig_plasmid length=2400 depth=18.5", unplaced_seq),
            ("contig_c3 length=8200 depth=42.0", _mutate(s4, 0.02, 11) + island_seq),
            ("contig_c2_rev length=12000 depth=45.0", _revcomp(_mutate(s2 + s3, 0.02, 12))),
            ("contig_c1 length=6000 depth=44.0", _mutate(s1, 0.02, 13)),
        ],
    )

    # 单条序列内部真实倒位 + 插入岛
    sv_seq = (
        _mutate(s1, 0.015, 21)
        + _revcomp(_mutate(s2, 0.015, 22))
        + _mutate(s3, 0.015, 23)
        + island_seq
        + _mutate(s4, 0.015, 24)
    )
    sv_fa = _write_fasta(tmp_path / "genome_sv.fasta", [("sv_chr1 length=26200", sv_seq)])

    # 环状旋转 7,500 bp 的噬菌体组装序列
    shifted_seq = _mutate(ref_seq[7500:] + ref_seq[:7500], 0.01, 31)
    circ_fa = _write_fasta(
        tmp_path / "circular_shifted.fasta",
        [("phage_c1 length=24000 circular=true", shifted_seq)],
    )

    return {
        "ref": ref_fa,
        "draft": draft_fa,
        "sv": sv_fa,
        "circular": circ_fa,
    }


def test_synteny_contig_reordering_orientation_and_unplaced_detection(tmp_path: Path):
    """验证多 Contig 拼接草图的参考引导自动排序、反向翻转、未定位 Contig 识别及重排 FASTA 还原。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.loader import extract_region_fasta, reconstruct_reordered_fasta
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        task_name="draft_reorder_test",
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="RefGenome", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="draft", label="DraftAsm", file_path=str(paths["draft"])),
        ],
        align_mode="blastn",
        comparison_scope="reference",
        auto_orient_and_order=True,
        auto_circular_shift=False,
        include_ani_matrix=True,
        min_identity=70.0,
        min_alignment_length=300,
        min_block_length=500,
        min_island_length=1000,
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    result = engine.run_analysis(req, task_id="syn_test_reorder")

    assert len(result.genomes) == 2
    draft_track = result.genomes[1]
    ordered_ids = [c.contig_id for c in draft_track.contigs]

    # 排序后应为 contig_c1 -> contig_c2_rev -> contig_c3 -> contig_plasmid(unplaced)
    assert ordered_ids[:3] == ["contig_c1", "contig_c2_rev", "contig_c3"]
    assert ordered_ids[-1] == "contig_plasmid"

    contig_map = {c.contig_id: c for c in draft_track.contigs}
    assert contig_map["contig_c2_rev"].flipped is True
    assert contig_map["contig_c2_rev"].orientation == "-"
    assert contig_map["contig_c1"].flipped is False
    assert contig_map["contig_plasmid"].unplaced is True

    # 经过自动翻转后，主区块应为正向共线性，且覆盖度高
    assert len(result.blocks) >= 3
    assert any(b.event_type == "collinear" for b in result.blocks)
    assert len(result.pair_metrics) == 1
    assert result.pair_metrics[0].coverage_a_pct >= 80.0
    assert result.pair_metrics[0].ani is not None and result.pair_metrics[0].ani >= 90.0

    # 特异插入岛与未定位质粒应被识别
    assert len(result.islands) >= 1
    assert any(isl.genome_id == draft_track.genome_id and isl.length_bp >= 1500 for isl in result.islands)

    # 重排定向 FASTA 导出顺序与方向正确，且可按全局坐标切片提取 DNA
    reordered_fasta = reconstruct_reordered_fasta(draft_track)
    headers = [ln for ln in reordered_fasta.splitlines() if ln.startswith(">")]
    assert headers[0].startswith(">contig_c1")
    assert "orientation=-" in headers[1] and "flipped=true" in headers[1]
    assert "unplaced=true" in headers[-1]

    slice_fasta = extract_region_fasta(draft_track, start=1, end=500, use_reordered=True)
    seq_lines = "".join(ln.strip() for ln in slice_fasta.splitlines() if not ln.startswith(">"))
    assert len(seq_lines) == 500


def test_synteny_inversion_and_island_detection_on_single_contig(tmp_path: Path):
    """验证单条序列内的真实倒位（Inversion）与特异插入岛检测。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="sv", label="SV_Strain", file_path=str(paths["sv"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        auto_orient_and_order=True,
        auto_circular_shift=False,
        include_ani_matrix=False,
        min_identity=70.0,
        min_alignment_length=300,
        min_block_length=500,
        min_island_length=1200,
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    result = engine.run_analysis(req, task_id="syn_test_sv")

    inv_blocks = [b for b in result.blocks if b.event_type == "inversion"]
    col_blocks = [b for b in result.blocks if b.event_type == "collinear"]
    assert len(inv_blocks) >= 1, f"未检出预期的 6kb 倒位区块: {result.blocks}"
    assert max(b.length_bp for b in inv_blocks) >= 4500
    assert len(col_blocks) >= 2
    assert result.summary.inversion_blocks >= 1

    # 2,200 bp 插入岛位于 sv_chr1 的 18,000..20,200 附近
    sv_islands = [isl for isl in result.islands if isl.genome_id == result.genomes[1].genome_id]
    assert any(isl.length_bp >= 1500 for isl in sv_islands)


def test_synteny_circular_phage_auto_shift(tmp_path: Path):
    """验证环状噬菌体拼接序列跨末端断裂时可自动旋转起点与参考共线对齐。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Phage_Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="circ", label="Phage_Shifted", file_path=str(paths["circular"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        auto_orient_and_order=True,
        auto_circular_shift=True,
        include_ani_matrix=False,
        min_identity=70.0,
        min_alignment_length=300,
        min_block_length=500,
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    result = engine.run_analysis(req, task_id="syn_test_circ")

    circ_contig = result.genomes[1].contigs[0]
    assert circ_contig.is_circular is True
    assert circ_contig.circular_shift_bp > 0
    # 旋转后应合并出覆盖全长的主共线性块
    longest_col = max((b.length_bp for b in result.blocks if b.event_type == "collinear"), default=0)
    assert longest_col >= 20000


def test_synteny_blastn_native_when_available(tmp_path: Path):
    """若本机存在 BLAST+ blastn，验证真实 BLAST+ 子进程路径与块链化产出一致。"""
    from src.analysis.synteny.aligner import SyntenyAligner
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    caps = SyntenyAligner.probe_capabilities()
    if not caps["blastn"]:
        pytest.skip("当前环境无本地 blastn 可执行文件")

    paths = _build_synthetic_genomes(tmp_path)
    req = SyntenyRunRequest(
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="sv", label="SV", file_path=str(paths["sv"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        include_ani_matrix=False,
    )
    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=False)
    result = engine.run_analysis(req, task_id="syn_test_blastn")
    assert "blastn" in result.summary.engine_used.lower()
    assert any(b.event_type == "inversion" for b in result.blocks)
    assert any(b.event_type == "collinear" for b in result.blocks)


def test_synteny_db_queue_manager_lifecycle_and_exports(tmp_path: Path):
    """验证 SyntenyDB(BaseTaskDB) 持久化与自愈、SyntenyQueue 挂起/取消、Manager 异步执行及 TSV/PAF 导出。"""
    from src.analysis.synteny.db import SyntenyDB
    from src.analysis.synteny.manager import SyntenyManager
    from src.analysis.synteny.queue import SyntenyQueue
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest
    from src.core.task_db import BaseTaskDB

    paths = _build_synthetic_genomes(tmp_path)
    db = SyntenyDB(tmp_path / "synteny.db")
    assert isinstance(db, BaseTaskDB)

    # 1. 重启自愈：running/queued 遗留任务重置为 cancelled
    db.create_task("syn_stale_1", "Stale Task", 2, {"align_mode": "blastn"}, status="running")
    db.create_task("syn_stale_2", "Stale Queued", 3, {"align_mode": "blastn"}, status="queued")
    assert db.reset_interrupted_tasks() == 2
    assert db.get_task("syn_stale_1")["status"] == "cancelled"
    assert db.get_task("syn_stale_2")["status"] == "cancelled"

    # 2. Manager + Queue 完整运行与回读
    queue = SyntenyQueue(max_workers=1, db=db)
    mgr = SyntenyManager(root_dir=tmp_path, db=db, queue=queue, force_fallback_aligner=True)

    req = SyntenyRunRequest(
        task_name="E2E_Synteny_Test",
        genomes=[
            SyntenyGenomeSource(source_kind="file", source_id="ref", label="Ref", file_path=str(paths["ref"])),
            SyntenyGenomeSource(source_kind="file", source_id="sv", label="SV", file_path=str(paths["sv"])),
        ],
        align_mode="blastn",
        comparison_scope="adjacent",
        include_ani_matrix=False,
    )

    async def _run_async():
        await mgr.initialize_queue_worker()
        # 测试暂停与恢复门控
        queue.pause()
        assert queue.is_paused is True
        sub = await mgr.submit_task(req)
        tid = sub["task_id"]
        assert sub["is_paused"] is True
        # 取消排队任务
        cancel_res = await mgr.cancel_task(tid)
        assert cancel_res["status"] == "cancelled"
        assert db.get_task(tid)["status"] == "cancelled"

        queue.resume()
        assert queue.is_paused is False
        res = await mgr.run_and_wait(req)
        await queue.stop_workers()
        return res

    result = asyncio.run(_run_async())
    assert result.task_id
    assert len(result.blocks) >= 2

    # 清除内存缓存后应能从磁盘 result.json 无损回读
    mgr._cache_remove(result.task_id)
    reloaded = mgr.get_result(result.task_id)
    assert reloaded is not None
    assert reloaded.task_id == result.task_id
    assert len(reloaded.blocks) == len(result.blocks)

    # 重命名与导出 TSV / PAF
    renamed = mgr.rename_task(result.task_id, "Renamed_Synteny_Run")
    assert renamed is not None and renamed["task_name"] == "Renamed_Synteny_Run"

    tsv_text = mgr.export_blocks_tsv(result.task_id)
    assert tsv_text is not None
    assert "block_id\tquery_genome" in tsv_text.splitlines()[0]
    assert len(tsv_text.splitlines()) >= 3

    paf_text = mgr.export_paf(result.task_id)
    assert paf_text is not None
    paf_cols = paf_text.splitlines()[0].split("\t")
    assert len(paf_cols) >= 12

    # 删除清理
    assert mgr.delete_task(result.task_id) is True
    assert mgr.get_result(result.task_id) is None


def test_synteny_primary_only_eliminates_repeat_false_positives_and_preserves_sv(tmp_path: Path):
    """验证默认 1-对-1 主匹配过滤可消除多拷贝重复产生的假倒位/假易位，保留真实结构变异，并支持开关查看全部重复。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    # 构造含 3 个多拷贝 1,600 bp 重复元件（2 正向 + 1 反向）的细菌模拟染色体
    rep = _random_dna(1600, seed=901)
    rep_copy2 = _mutate(rep, 0.03, seed=902)
    rep_copy3_inv = _revcomp(_mutate(rep, 0.04, seed=903))

    u1 = _random_dna(4000, seed=911)
    u2 = _random_dna(4500, seed=912)
    u3 = _random_dna(4500, seed=913)
    u4 = _random_dna(4000, seed=914)

    ref_seq = u1 + rep + u2 + rep_copy2 + u3 + rep_copy3_inv + u4
    # 查询株含相同的 3 拷贝重复，但将 u2 真实倒位（4.5 kb）
    sv_seq = u1 + rep + _revcomp(u2) + rep_copy2 + u3 + rep_copy3_inv + u4

    ref_fa = _write_fasta(tmp_path / "repeat_ref.fasta", [("chr1", ref_seq)])
    sv_fa = _write_fasta(tmp_path / "repeat_sv.fasta", [("chr1_sv", sv_seq)])

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)

    # 1. Ref vs Ref 自比（默认 primary_only=True）：须为 0 倒位、0 易位、100% 一致度，且记录已过滤重复区块数
    res_self_primary = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="r1", label="Ref1", file_path=str(ref_fa)),
                SyntenyGenomeSource(source_kind="file", source_id="r2", label="Ref2", file_path=str(ref_fa)),
            ],
            align_mode="blastn",
            primary_only=True,
            include_ani_matrix=False,
            min_identity=70.0,
            min_alignment_length=300,
            min_block_length=500,
        ),
        task_id="syn_self_primary",
    )
    assert res_self_primary.summary.primary_only is True
    assert res_self_primary.summary.inversion_blocks == 0
    assert res_self_primary.summary.translocation_blocks == 0
    assert res_self_primary.summary.collinear_blocks == 1
    assert res_self_primary.summary.mean_identity == 100.0
    assert res_self_primary.summary.filtered_repeat_blocks_count >= 2

    # 2. Ref vs Ref 切换 primary_only=False：应保留全部多拷贝重复交叉匹配（含反向拷贝倒位/易位）
    res_self_all = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="r1", label="Ref1", file_path=str(ref_fa)),
                SyntenyGenomeSource(source_kind="file", source_id="r2", label="Ref2", file_path=str(ref_fa)),
            ],
            align_mode="blastn",
            primary_only=False,
            include_ani_matrix=False,
            min_identity=70.0,
            min_alignment_length=300,
            min_block_length=500,
        ),
        task_id="syn_self_all",
    )
    assert res_self_all.summary.primary_only is False
    assert res_self_all.summary.filtered_repeat_blocks_count == 0
    assert (res_self_all.summary.inversion_blocks + res_self_all.summary.translocation_blocks) >= 2

    # 3. 含真实 4.5 kb 倒位且携带多拷贝重复：primary_only=True 滤除重复假倒位，但完整保留 4.5 kb 真实倒位
    res_sv = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="r1", label="Ref", file_path=str(ref_fa)),
                SyntenyGenomeSource(source_kind="file", source_id="q1", label="SV", file_path=str(sv_fa)),
            ],
            align_mode="blastn",
            primary_only=True,
            include_ani_matrix=False,
            min_identity=70.0,
            min_alignment_length=300,
            min_block_length=500,
        ),
        task_id="syn_repeat_sv",
    )
    inv_blocks = [b for b in res_sv.blocks if b.event_type == "inversion"]
    assert len(inv_blocks) == 1
    assert inv_blocks[0].length_bp >= 4000
    assert res_sv.summary.translocation_blocks == 0


def test_synteny_primary_only_does_not_report_collapsed_repeats_as_islands(tmp_path: Path):
    """验证 A 含 2 拷贝相同重复而 B 塌缩为 1 拷贝时，1-to-1 过滤重复连线的同时不把第 2 份拷贝误报为特异插入岛。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    rep = _random_dna(2200, seed=940)
    seg_a = _random_dna(5000, seed=941)
    seg_b = _random_dna(5000, seed=942)
    seg_c = _random_dna(5000, seed=943)

    # Ref 含 2 份相同 2.2 kb 重复拷贝；Draft 将其塌缩为 1 条独立重复 Contig
    ref_seq = seg_a + rep + seg_b + rep + seg_c
    ref_fa = _write_fasta(tmp_path / "collapsed_ref.fasta", [("chr_ref", ref_seq)])
    draft_fa = _write_fasta(
        tmp_path / "collapsed_draft.fasta",
        [
            ("ctg_1", seg_a),
            ("ctg_2", seg_b),
            ("ctg_3", seg_c),
            ("ctg_rep", rep),
        ],
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    res = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="ref", label="Ref", file_path=str(ref_fa)),
                SyntenyGenomeSource(source_kind="file", source_id="draft", label="Draft", file_path=str(draft_fa)),
            ],
            align_mode="blastn",
            primary_only=True,
            include_ani_matrix=False,
            min_identity=70.0,
            min_alignment_length=300,
            min_block_length=500,
            min_island_length=1200,
        ),
        task_id="syn_collapsed_repeat",
    )

    # 1-to-1 模式下 ctg_rep 仅连到主拷贝位置，不产生假易位
    assert res.summary.translocation_blocks == 0
    assert res.summary.inversion_blocks == 0
    # 第 2 份重复拷贝在 Draft 中存在 100% 同源序列，不应被误判为缺失岛
    assert len(res.islands) == 0


def test_synteny_multicontig_circular_plasmid_auto_shift(tmp_path: Path):
    """验证多 Contig 细菌基因组中，环状质粒即使查询端未标注 circular=true 也能按局部坐标自动旋转对齐且不误旋染色体。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    chr_prefix = _random_dna(1500, seed=960)
    chr_p1 = _random_dna(9000, seed=961)
    chr_p2 = _random_dna(9000, seed=962)
    # 另一条长度比 0.92 (>=0.85) 但仅为线性前缀缩短的染色体，绝不可被误判为环状旋转
    chr_lin_body = _random_dna(16500, seed=969)
    plasmid = _random_dna(10000, seed=963)
    # 查询质粒线性化起点旋转 3,400 bp，且 header 不带 circular=true（模拟 SPAdes 输出对比 NGCS 参考）
    plasmid_shifted = _mutate(plasmid[3400:] + plasmid[:3400], 0.005, seed=964)
    # 同时再测一条双方均未标注 circular=true 的第 2 条环状质粒（纯靠双向环绕拓扑自动识别）
    plasmid2 = _random_dna(8000, seed=965)
    plasmid2_shifted = _mutate(plasmid2[2500:] + plasmid2[:2500], 0.005, seed=966)

    ref_fa = _write_fasta(
        tmp_path / "mc_ref.fasta",
        [
            ("ngcs_chr length=18000 circular=false", chr_p1 + chr_p2),
            ("ngcs_chr_lin length=18000 circular=false", chr_prefix + chr_lin_body),
            ("ngcs_plasmid1 length=10000 circular=true", plasmid),
            ("ngcs_plasmid2 length=8000", plasmid2),
        ],
    )
    qry_fa = _write_fasta(
        tmp_path / "mc_qry.fasta",
        [
            ("NODE_3_plasmid2", plasmid2_shifted),
            ("NODE_2_plasmid1", plasmid_shifted),
            ("NODE_4_linear_prefix_short", _mutate(chr_lin_body, 0.005, seed=970)),
            ("NODE_1b_chr_part2", _revcomp(_mutate(chr_p2, 0.005, seed=967))),
            ("NODE_1a_chr_part1", _mutate(chr_p1, 0.005, seed=968)),
        ],
    )

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    res = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="ref", label="NGCS_Ref", file_path=str(ref_fa)),
                SyntenyGenomeSource(source_kind="file", source_id="qry", label="SPAdes_Qry", file_path=str(qry_fa)),
            ],
            align_mode="blastn",
            auto_orient_and_order=True,
            auto_circular_shift=True,
            primary_only=True,
            include_ani_matrix=False,
            min_identity=70.0,
            min_alignment_length=300,
            min_block_length=500,
        ),
        task_id="syn_mc_circ",
    )

    qry_ctgs = {c.contig_id: c for c in res.genomes[1].contigs}
    # 两条环状质粒均应被旋转对齐，且旋转偏移量接近预期
    assert qry_ctgs["NODE_2_plasmid1"].circular_shift_bp > 0
    assert abs(qry_ctgs["NODE_2_plasmid1"].circular_shift_bp - (10000 - 3400)) <= 200
    assert qry_ctgs["NODE_3_plasmid2"].circular_shift_bp > 0
    assert abs(qry_ctgs["NODE_3_plasmid2"].circular_shift_bp - (8000 - 2500)) <= 200
    # 主染色体线性碎片及仅前缀缩短的线性 Contig 均不应被误旋
    assert qry_ctgs["NODE_1a_chr_part1"].circular_shift_bp == 0
    assert qry_ctgs["NODE_1b_chr_part2"].circular_shift_bp == 0
    assert qry_ctgs["NODE_4_linear_prefix_short"].circular_shift_bp == 0
    assert res.summary.circular_shifted_contigs_count == 2
    # 对齐后两条质粒应各自合并为单条全长正向共线性区块，无假易位/假倒位
    assert res.summary.inversion_blocks == 0
    assert res.summary.translocation_blocks == 0
    p1_blocks = [b for b in res.blocks if b.query_contig == "NODE_2_plasmid1"]
    assert len(p1_blocks) == 1 and p1_blocks[0].length_bp >= 9500


def test_synteny_blastn_primary_only_self_check_when_available(tmp_path: Path):
    """若本机存在 BLAST+ blastn，验证含多拷贝正向/反向重复基因组自比在 primary_only=True 下零假倒位/零假易位。"""
    from src.analysis.synteny.aligner import SyntenyAligner
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    if not SyntenyAligner.probe_capabilities()["blastn"]:
        pytest.skip("当前环境无本地 blastn 可执行文件")

    rep = _random_dna(1800, seed=981)
    seq = (
        _random_dna(5000, seed=982)
        + rep
        + _random_dna(5000, seed=983)
        + _revcomp(_mutate(rep, 0.02, seed=984))
        + _random_dna(5000, seed=985)
        + _mutate(rep, 0.03, seed=986)
        + _random_dna(5000, seed=987)
    )
    fa = _write_fasta(tmp_path / "blast_rep_self.fasta", [("chr_self", seq)])

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=False)
    res = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="a", label="SelfA", file_path=str(fa)),
                SyntenyGenomeSource(source_kind="file", source_id="b", label="SelfB", file_path=str(fa)),
            ],
            align_mode="blastn",
            primary_only=True,
            include_ani_matrix=False,
        ),
        task_id="syn_blast_self_primary",
    )
    assert res.summary.inversion_blocks == 0
    assert res.summary.translocation_blocks == 0
    assert res.summary.collinear_blocks == 1
    assert res.summary.mean_identity == 100.0
    assert res.summary.filtered_repeat_blocks_count >= 2


def test_synteny_hybrid_supplements_protein_and_scopes_and_tblastx_warning(tmp_path: Path):
    """验证 hybrid 在核酸无命中时自动补充蛋白同源比对、tblastx 缺失显式告警、三种比对范围对数准确。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest

    # 1. 构造两条核酸高度不同（几乎无 15-mer 命中）但蛋白序列完全同源的 GBK 文件
    from Bio.Seq import Seq
    from Bio.SeqFeature import FeatureLocation, SeqFeature
    from Bio.SeqRecord import SeqRecord
    from Bio import SeqIO

    aa_blocks = [
        "MKTLLVFGDDRAVLQQLAEHYGKPVDLTRDFWQAEKTLMRSVNPGLVIKYEDQHR",
        "MAVRLKPQQWTGDAILLSRNFEKQVAGLPAETWQRLMYDKNPGSVFRHLQETKAV",
        "MSKVGTLAAIVNQPLDERFYKATGQIVSMLKQRHLPEDATWFNYVSRGKMEPLTA",
        "MPRTSLQGDLVFAINQKSVATRLGDWVEYQKMLSPNTERGFVHAIDRQKLTYEWP",
        "MGFDVIKLASGQPLYTTRELAQKVTGVSLDNFKRMQEAVHPTWGRLDKSFYQENV",
        "MATSGDFNKLPTVYQWRGHLSADTVGKLVPQEMRNFSLKDHTYVAGPLRCQWNEK",
    ]
    g_paths: dict[str, Path] = {}
    for idx, name in enumerate(("prot_A", "prot_B", "prot_C")):
        dna = _random_dna(12000, seed=5100 + idx * 17)
        rec = SeqRecord(Seq(dna), id=name, name=name, annotations={"molecule_type": "DNA"})
        cursor = 200
        for f_idx, aa in enumerate(aa_blocks):
            st = cursor
            en = st + len(aa) * 3
            cursor = en + 600
            rec.features.append(
                SeqFeature(
                    FeatureLocation(st, en, strand=1),
                    type="CDS",
                    qualifiers={
                        "locus_tag": f"{name}_CDS_{f_idx + 1:02d}",
                        "product": f"conserved protein {f_idx + 1}",
                        "translation": aa,
                    },
                )
            )
        out_gbk = tmp_path / f"{name}.gbk"
        SeqIO.write(rec, str(out_gbk), "genbank")
        g_paths[name] = out_gbk

    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)

    # 纯 blastn：核酸随机不相似 -> 0 区块
    res_blastn = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="gA", label="ProtA", file_path=str(g_paths["prot_A"])),
                SyntenyGenomeSource(source_kind="file", source_id="gB", label="ProtB", file_path=str(g_paths["prot_B"])),
            ],
            align_mode="blastn",
            comparison_scope="adjacent",
            auto_orient_and_order=False,
            auto_circular_shift=False,
            include_ani_matrix=False,
            min_identity=70.0,
            min_alignment_length=150,
            min_block_length=150,
        ),
        task_id="syn_pure_blastn",
    )
    assert res_blastn.summary.total_blocks == 0

    # hybrid：在核酸无命中时应自动补充蛋白同源比对，检出真实共线性区块且引擎标注蛋白补充
    res_hybrid = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="gA", label="ProtA", file_path=str(g_paths["prot_A"])),
                SyntenyGenomeSource(source_kind="file", source_id="gB", label="ProtB", file_path=str(g_paths["prot_B"])),
            ],
            align_mode="hybrid",
            comparison_scope="adjacent",
            auto_orient_and_order=False,
            auto_circular_shift=False,
            include_ani_matrix=False,
            min_identity=70.0,
            min_alignment_length=150,
            min_block_length=150,
        ),
        task_id="syn_hybrid_prot",
    )
    assert res_hybrid.summary.total_blocks >= 1
    assert any(h.align_type == "protein" for h in res_hybrid.hits)
    assert "protein" in res_hybrid.summary.engine_used or "blastp" in res_hybrid.summary.engine_used
    assert any("蛋白同源" in w for w in res_hybrid.warnings)

    # tblastx 离线/缺失时必须显式告警，禁止静默回退
    res_tblastx = engine.run_analysis(
        SyntenyRunRequest(
            genomes=[
                SyntenyGenomeSource(source_kind="file", source_id="gA", label="ProtA", file_path=str(g_paths["prot_A"])),
                SyntenyGenomeSource(source_kind="file", source_id="gB", label="ProtB", file_path=str(g_paths["prot_B"])),
            ],
            align_mode="tblastx",
            comparison_scope="adjacent",
            auto_orient_and_order=False,
            auto_circular_shift=False,
            include_ani_matrix=False,
        ),
        task_id="syn_tblastx_warn",
    )
    assert any("tblastx" in w.lower() for w in res_tblastx.warnings)

    # 三种比对范围的 pair_count 严格准确
    three_sources = [
        SyntenyGenomeSource(source_kind="file", source_id="gA", label="ProtA", file_path=str(g_paths["prot_A"])),
        SyntenyGenomeSource(source_kind="file", source_id="gB", label="ProtB", file_path=str(g_paths["prot_B"])),
        SyntenyGenomeSource(source_kind="file", source_id="gC", label="ProtC", file_path=str(g_paths["prot_C"])),
    ]
    for scope, expected_pairs in (("adjacent", 2), ("reference", 2), ("all_vs_all", 3)):
        r = engine.run_analysis(
            SyntenyRunRequest(
                genomes=three_sources,
                reference_index=1,
                align_mode="blastn",
                comparison_scope=scope,  # type: ignore[arg-type]
                auto_orient_and_order=False,
                auto_circular_shift=False,
                include_ani_matrix=False,
            ),
            task_id=f"syn_scope_{scope}",
        )
        assert r.summary.pair_count == expected_pairs
        assert r.comparison_scope == scope
        if scope == "reference":
            assert all(pm.genome_a == "gB" or pm.genome_b == "gB" for pm in r.pair_metrics)
