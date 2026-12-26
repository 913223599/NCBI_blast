# -*- coding: utf-8 -*-
"""
单元测试：NGCS 二代+三代混合拼接调度与命令行构建验证
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# 注入项目路径
repo_root = Path(__file__).resolve().parent.parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from src.assembly.steps.assembler import AssemblerStep
from src.assembly.core.base import PipelineContext
import pytest

pytestmark = pytest.mark.offline


class TestHybridAssemblyOrchestration(unittest.IsolatedAsyncioTestCase):
    """测试混合拼接的上下文准备与 CLI 命令构造"""

    async def test_hybrid_command_construction(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_p = Path(tmp_dir)
            task_id = "test_hybrid_task_001"
            task_dir = tmp_p / "tasks" / task_id
            task_dir.mkdir(parents=True, exist_ok=True)

            r1_file = tmp_p / "short_1.fastq.gz"
            r2_file = tmp_p / "short_2.fastq.gz"
            lr_file = tmp_p / "ont_long.fastq.gz"
            r1_file.write_text("@r1\nACGT\n+\nIIII\n", encoding="utf-8")
            r2_file.write_text("@r2\nACGT\n+\nIIII\n", encoding="utf-8")
            lr_file.write_text("@lr\nACGT\n+\nIIII\n", encoding="utf-8")

            config = {
                "name": "HybridSample",
                "tech": "HYBRID",
                "sample_type": "BACTERIA",
                "r1": str(r1_file),
                "r2": str(r2_file),
                "long_reads": str(lr_file),
                "params": {
                    "threads": 16,
                    "mode": "isolate",
                    "min_read_length": 1200,
                    "min_contig_length": 600,
                    "enable_qc": True,
                    "enable_error_correction": True
                }
            }

            ctx = PipelineContext(task_id, task_dir, config)
            ctx.update("r1", r1_file)
            ctx.update("r2", r2_file)
            ctx.update("long_reads", lr_file)

            step = AssemblerStep(ctx)

            async def fake_run_command(cmd, cwd=None, env=None, on_output=None, is_shell=False):
                # 模拟引擎在 cwd 生成了 assembly.fasta
                if cwd:
                    fa = Path(cwd) / "assembly.fasta"
                    fa.parent.mkdir(parents=True, exist_ok=True)
                    fa.write_text(">contig_1 length=5000\nACGT\n", encoding="utf-8")
                return 0

            fake_cli = tmp_p / "ngcs_cli.py"
            fake_cli.write_text("# mock ngcs cli\n", encoding="utf-8")

            with patch.object(step, "is_completed", return_value=False), \
                 patch.object(step, "_resolve_ngcs_cli", return_value=fake_cli), \
                 patch.object(step, "_parse_assembly_stats", return_value={"total_length": 5000, "contigs": 1}), \
                 patch.object(step.runner, "run_command", side_effect=fake_run_command) as mock_run:

                success = await step.execute()

                self.assertTrue(success)
                self.assertTrue(mock_run.called)

                called_cmd = mock_run.call_args[0][0]
                cmd_str = " ".join(called_cmd)

                # 验证 Hybrid 模式参数（按实际安全 CPU 预算校验 -t，兼容低核 CI runner）
                from src.core.resource_guard import get_safe_cpu_budget

                expected_threads = get_safe_cpu_budget(requested=16, reserve_cores=2)
                self.assertIn("--mode hybrid", cmd_str)
                self.assertIn("-1", called_cmd)
                self.assertIn("-2", called_cmd)
                self.assertIn("-i", called_cmd)
                self.assertIn(f"-t {expected_threads}", cmd_str)
                self.assertIn("--min-len 1200", cmd_str)
                self.assertIn("--min-contig-len 600", cmd_str)


class TestHybridGfaAndPolypolish(unittest.TestCase):
    """Wave 5D：验证 GFA v1 真图加载、分量深度独立估算与短读抛光离线降级。"""

    def test_load_hybrid_gfa_bidirectional_links(self):
        from src.assembly.ngcs.pipeline_hybrid import _load_hybrid_gfa

        with tempfile.TemporaryDirectory() as tmp_dir:
            gfa = Path(tmp_dir) / "assembly.gfa"
            s1 = "ACGT" * 50
            s2 = s1[-31:] + "TGCA" * 40
            gfa.write_text(
                f"H\tVN:Z:1.0\n"
                f"S\tu1\t{s1}\tDP:f:50.5\tCL:i:0\n"
                f"S\tu2\t{s2}\tDP:f:48.0\tCL:i:0\n"
                f"L\tu1\t+\tu2\t+\t31M\n",
                encoding="utf-8",
            )
            records, out_edges, in_edges, dom_k = _load_hybrid_gfa(str(gfa))
            self.assertEqual(len(records), 2)
            self.assertEqual(dom_k, 31)
            self.assertEqual(out_edges[("u1", "+")][("u2", "+")], 31)
            self.assertEqual(out_edges[("u2", "-")][("u1", "-")], 31)
            self.assertEqual(in_edges[("u2", "+")][("u1", "+")], 31)

    def test_component_median_depth_protects_high_copy_phage(self):
        from src.assembly.ngcs.pipeline_hybrid import _build_repeat_and_unique_sets

        records = [
            {"name": "chr1", "sequence": "A" * 10000, "length": 10000, "sr_circular": False, "sr_depth": 40.0},
            {"name": "phage1", "sequence": "C" * 8000, "length": 8000, "sr_circular": False, "sr_depth": 400.0},
        ]
        uniq, rep, _circ, _med = _build_repeat_and_unique_sets(
            records=records, out_edges={}, in_edges={},
            ont_depth={"chr1": 40.0, "phage1": 400.0},
            circular_spanning={}, read_pair_adj={}, read_in_adj={},
        )
        self.assertIn("chr1", uniq)
        self.assertIn("phage1", uniq)
        self.assertNotIn("phage1", rep)

    def test_classify_scaffolds_preserves_companion_phage_and_minor_strain(self):
        from src.assembly.ngcs.pipeline_hybrid import classify_scaffolds_by_coverage

        scaffolds = [
            {"name": "s_chr", "length": 1500000, "circular": True, "mean_depth": 50.0},
            {"name": "s_phage", "length": 40000, "circular": True, "mean_depth": 500.0},
            {"name": "s_minor", "length": 25000, "circular": False, "mean_depth": 12.0},
        ]
        out = classify_scaffolds_by_coverage(scaffolds)
        by_name = {s["name"]: s for s in out}
        self.assertTrue(by_name["s_chr"]["is_primary"])
        self.assertTrue(by_name["s_phage"]["is_primary"])
        self.assertTrue(by_name["s_minor"]["is_primary"])

    def test_polypolish_lite_offline_fallback_and_fr_filter(self):
        from src.assembly.ngcs.shortread.polypolish_lite import (
            _SamHit,
            _filter_pair_alignments_fr,
            polish_scaffolds_polypolish,
        )

        # FR 过滤：保留同 contig、FR 内向 <=1500 bp 配对，剔除超距/错误方向
        r1_hits = [
            _SamHit(rname="c1", pos=100, ref_end=250, is_rev=False, is_read1=True, cigar="150=", seq="A" * 150, qual="I" * 150),
            _SamHit(rname="c1", pos=5000, ref_end=5150, is_rev=False, is_read1=True, cigar="150=", seq="A" * 150, qual="I" * 150),
        ]
        r2_hits = [
            _SamHit(rname="c1", pos=300, ref_end=450, is_rev=True, is_read1=False, cigar="150=", seq="A" * 150, qual="I" * 150),
            _SamHit(rname="c2", pos=100, ref_end=250, is_rev=False, is_read1=False, cigar="150=", seq="A" * 150, qual="I" * 150),
        ]
        f1, f2 = _filter_pair_alignments_fr(r1_hits, r2_hits)
        self.assertEqual(len(f1), 1)
        self.assertEqual(f1[0].pos, 100)
        self.assertEqual(len(f2), 1)
        self.assertEqual(f2[0].pos, 300)

        # 缺失 minimap2 时静默降级至贝叶斯抛光
        with tempfile.TemporaryDirectory() as tmp_dir:
            sr1 = Path(tmp_dir) / "r1.fq"
            sr1.write_text("@r1\n" + "ACGT" * 20 + "\n+\n" + "I" * 80 + "\n", encoding="utf-8")
            scafs = [{"name": "c1", "sequence": "ACGT" * 20, "length": 80}]
            with patch(
                "src.assembly.ngcs.shortread.polypolish_lite.resolve_tool_runner",
                return_value=(None, False),
            ):
                pol, stats = polish_scaffolds_polypolish(scafs, str(sr1))
            self.assertTrue(stats["fallback_used"])
            self.assertEqual(stats["engine"], "bayesian_fallback")
            self.assertEqual(len(pol), 1)

    def test_polypolish_equal_weight_no_snp_starvation(self):
        """Wave 9: 重复区纯 SNP 即使含错拷贝 NM=1 也须按 1/n 等权分摊不被饿死。"""
        from src.assembly.ngcs.shortread.polypolish_lite import _SamHit, _compute_hit_weights

        hits = [
            _SamHit(rname="c1", pos=100, ref_end=250, is_rev=False, is_read1=True, cigar="150=", seq="A" * 150, qual="I" * 150, nm=0),
            _SamHit(rname="c1", pos=1100, ref_end=1250, is_rev=False, is_read1=True, cigar="50=1X99=", seq="A" * 150, qual="I" * 150, nm=1),
        ]
        ws = _compute_hit_weights(hits, use_nm_weighting=True)
        self.assertAlmostEqual(ws[0], 0.5, places=6)
        self.assertAlmostEqual(ws[1], 0.5, places=6)

    def test_polypolish_strict_fr_no_unpaired_leak(self):
        """Wave 9: 双端无合法 FR 配对时不得原样放行异常多映射。"""
        from src.assembly.ngcs.shortread.polypolish_lite import _SamHit, _filter_pair_alignments_fr

        r1_hits = [
            _SamHit(rname="c1", pos=100, ref_end=250, is_rev=False, is_read1=True, cigar="150=", seq="A" * 150, qual="I" * 150),
        ]
        r2_hits = [
            _SamHit(rname="c2", pos=9000, ref_end=9150, is_rev=False, is_read1=False, cigar="150=", seq="A" * 150, qual="I" * 150),
        ]
        f1, f2 = _filter_pair_alignments_fr(r1_hits, r2_hits)
        self.assertEqual(f1, [])
        self.assertEqual(f2, [])

    def test_hybrid_strategy_routing_auto(self):
        """Wave 9: 高深度长读 isolate 路由 ont_first，低深度或 metagenome 路由 sr_first。"""
        from src.assembly.ngcs.pipeline_hybrid import select_hybrid_strategy

        self.assertEqual(
            select_hybrid_strategy(ont_n50=12000, ont_est_cov=35.0, sr_mode="isolate", strategy="auto"),
            "ont_first",
        )
        self.assertEqual(
            select_hybrid_strategy(ont_n50=12000, ont_est_cov=10.0, sr_mode="isolate", strategy="auto"),
            "sr_first",
        )
        self.assertEqual(
            select_hybrid_strategy(ont_n50=12000, ont_est_cov=40.0, sr_mode="metagenome", strategy="auto"),
            "sr_first",
        )
        self.assertEqual(
            select_hybrid_strategy(ont_n50=2000, ont_est_cov=50.0, sr_mode="isolate", strategy="auto"),
            "sr_first",
        )

    def test_stitch_cons_into_pair_preserves_exact_right_unitig(self):
        """Wave 10: 右锚点缝合必须裁剪 ONT 共识右侧翼并 100% 保留 0-Indel 右侧短读 unitig 头部。"""
        import random
        from src.assembly.ngcs.pipeline_hybrid import _stitch_cons_into_pair

        rng = random.Random(202610)
        left_unitig = "".join(rng.choices("ACGT", k=600))
        true_gap = "".join(rng.choices("ACGT", k=120))
        right_unitig = "".join(rng.choices("ACGT", k=600))

        # 构造带左右 280 bp 侧翼的 ONT 共识，并在右侧翼注入多处 ONT SNP 与 1-bp Indel 误差
        noisy_right_flank = list(right_unitig[:280])
        for pos in (15, 45, 90, 140, 195, 240):
            noisy_right_flank[pos] = "T" if noisy_right_flank[pos] != "T" else "G"
        del noisy_right_flank[110]
        cons = left_unitig[-280:] + true_gap + "".join(noisy_right_flank)

        # 线性非末跳模式
        joined_lin, trim_lin = _stitch_cons_into_pair(
            left_unitig, cons, right_unitig, is_last=False, skip_last_anchor=False
        )
        self.assertEqual(trim_lin, 0)
        self.assertTrue(joined_lin.startswith(left_unitig))
        self.assertTrue(joined_lin.endswith(right_unitig))
        self.assertEqual(joined_lin, left_unitig + true_gap + right_unitig)

        # skip_last_anchor=True 模式（外层拼接 cur_seq + mid_seq + right_unitig[dst_trim:]）
        joined_last, dst_trim = _stitch_cons_into_pair(
            left_unitig, cons, right_unitig, is_last=True, skip_last_anchor=True
        )
        reconstructed = joined_last + right_unitig[dst_trim:]
        self.assertEqual(dst_trim, 0)
        self.assertEqual(reconstructed, left_unitig + true_gap + right_unitig)

    def test_racon_consensus_gap_never_leaks_raw_ont_template(self):
        """Wave 10: Racon 失败或裁边越界时严禁将未打磨的单条裸 ONT template 泄漏为共识序列。"""
        import subprocess
        from src.assembly.ngcs.pipeline_hybrid import _racon_consensus_gap

        raw_reads = ["ACGT" * 60 + "A" * 10, "ACGT" * 60 + "C" * 10, "ACGT" * 60 + "G" * 10]
        # 模拟 Racon 产出了严重过短的碎片 (< lo)，旧代码会在 else: break 后泄漏未打磨的裸 template (raw_reads[0])
        fake_short = subprocess.CompletedProcess(args=["racon"], returncode=0, stdout=">gap\n" + ("ACGT" * 8) + "\n", stderr="")
        with patch(
            "src.assembly.ngcs.pipeline_hybrid.resolve_tool_runner",
            side_effect=[(["minimap2"], False), (["racon"], False)],
        ), patch("src.assembly.ngcs.pipeline_hybrid._safe_run", return_value=fake_short):
            res = _racon_consensus_gap(raw_reads, threads=2)
        self.assertIsNone(res)

    def test_hybrid_strategy_routes_multi_abundance_replicons_to_sr_first(self):
        """Wave 10: 多丰度大型复制子共组装（如宿主+噬菌体+低丰度前噬菌体）路由 sr_first；均质主干+小质粒保持 ont_first。"""
        from src.assembly.ngcs.pipeline_hybrid import select_hybrid_strategy

        with tempfile.TemporaryDirectory() as tmp_dir:
            s3_like_fa = Path(tmp_dir) / "s3_unitigs.fasta"
            s3_like_fa.write_text(
                f">u_host length=400000 depth=40.0 circular=false\n{'A' * 100}\n"
                f">u_phage_a length=45000 depth=300.0 circular=true\n{'C' * 100}\n"
                f">u_prophage length=35000 depth=22.0 circular=false\n{'G' * 100}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                select_hybrid_strategy(
                    ont_n50=9500,
                    ont_est_cov=49.0,
                    sr_mode="isolate",
                    strategy="auto",
                    unitigs_fa=str(s3_like_fa),
                ),
                "sr_first",
            )

            plasmid_iso_fa = Path(tmp_dir) / "iso_plasmid_unitigs.fasta"
            plasmid_iso_fa.write_text(
                f">u_chr1 length=800000 depth=48.0 circular=false\n{'A' * 100}\n"
                f">u_chr2 length=600000 depth=51.0 circular=false\n{'T' * 100}\n"
                f">u_small_plasmid length=4200 depth=260.0 circular=true\n{'G' * 100}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                select_hybrid_strategy(
                    ont_n50=9500,
                    ont_est_cov=38.0,
                    sr_mode="isolate",
                    strategy="auto",
                    unitigs_fa=str(plasmid_iso_fa),
                ),
                "ont_first",
            )

    def test_offline_plasmid_rescue_kmer_no_parity_blindspot(self):
        """Wave 10: >500 kb 主干离线 k-mer 覆盖检测不得因奇偶步长相位差把已覆盖序列误判为 0% 覆盖。"""
        import random
        from src.assembly.ngcs.pipeline_hybrid import _rescue_unmapped_sr_plasmids

        rng = random.Random(202611)
        backbone_seq = "".join(rng.choices("ACGT", k=500200))
        # 从奇数下标 1001 截取 1500 bp 子串：旧代码 ref step=2 (全偶数) + query step=2 (从 0 偶数即原奇数) 会 0% 命中
        sub_odd = backbone_seq[1001:2501]
        true_plasmid = "".join(rng.choices("ACGT", k=1600))

        with tempfile.TemporaryDirectory() as tmp_dir:
            u_fa = Path(tmp_dir) / "unitigs.fa"
            b_fa = Path(tmp_dir) / "ont.fa"
            u_fa.write_text(
                f">sub_odd length={len(sub_odd)} depth=45.0 circular=false\n{sub_odd}\n"
                f">plasmid1 length={len(true_plasmid)} depth=120.0 circular=true\n{true_plasmid}\n",
                encoding="utf-8",
            )
            b_fa.write_text(f">ont_chr\n{backbone_seq}\n", encoding="utf-8")
            ont_scafs = [{"name": "ont_chr", "sequence": backbone_seq, "length": len(backbone_seq), "circular": True}]
            with patch("src.assembly.ngcs.pipeline_hybrid.resolve_tool_runner", return_value=(None, False)):
                rescued = _rescue_unmapped_sr_plasmids(str(u_fa), str(b_fa), ont_scafs, threads=2)
        rescued_names = [r["name"] for r in rescued]
        self.assertIn("rescued_sr_plasmid1", rescued_names)
        self.assertNotIn("rescued_sr_sub_odd", rescued_names)

    def test_polypolish_py_haplotype_guard_preserves_minor_strain_and_fixes_true_error(self):
        """Wave 11: Python 回退路径须启用 delta==0 双链单倍型保护，不洗白 A2 但正常修复真错误。"""
        import random
        from src.assembly.ngcs.shortread.polypolish_lite import (
            _ScaffoldPileup,
            _ingest_sam_stream,
            _select_and_apply_edits,
        )

        rng = random.Random(2026111)
        seq_a1 = "".join(rng.choices("ACGT", k=1200))
        snp_pos = 500
        err_pos = 800
        alt_snp = "G" if seq_a1[snp_pos] != "G" else "T"
        true_err_base = "C" if seq_a1[err_pos] != "C" else "A"

        a2_list = list(seq_a1)
        a2_list[snp_pos] = alt_snp
        # 在 A2 上额外注入一个所有真实 A2 读段均不支持的草图错误
        a2_truth = "".join(a2_list)
        a2_list[err_pos] = true_err_base
        seq_a2 = "".join(a2_list)

        sam_lines = []
        rlen = 150
        qual = "I" * rlen
        # 40 对完全匹配 A1 的读段（覆盖 snp_pos 与 err_pos），对 A2 为 NM=1/2（delta>=1）
        for i in range(40):
            s1 = 380 + (i % 10) * 5
            s2 = 760 + (i % 10) * 5
            read1 = seq_a1[s1 : s1 + rlen]
            read2 = seq_a1[s2 : s2 + rlen]
            qname = f"a1p_{i}"
            # 对 A1: NM=0
            sam_lines.append(f"{qname}\t99\tA1\t{s1 + 1}\t0\t{rlen}M\t=\t{s2 + 1}\t530\t{read1}\t{qual}\tNM:i:0")
            sam_lines.append(f"{qname}\t147\tA1\t{s2 + 1}\t0\t{rlen}M\t=\t{s1 + 1}\t-530\t{read2}\t{qual}\tNM:i:0")
            # 对 A2: s1 覆盖 snp_pos (NM=1), s2 覆盖 err_pos (NM=1)
            sam_lines.append(f"{qname}\t99\tA2\t{s1 + 1}\t0\t{rlen}M\t=\t{s2 + 1}\t530\t{read1}\t{qual}\tNM:i:1")
            sam_lines.append(f"{qname}\t147\tA2\t{s2 + 1}\t0\t{rlen}M\t=\t{s1 + 1}\t-530\t{read2}\t{qual}\tNM:i:1")

        # 15 对完全匹配 A2 真序列的读段：
        # 其中 8 对前向覆盖 snp_pos (NM=0 on A2, NM=1 on A1) 且反向覆盖 err_pos (NM=1 on A2, NM=0 on A1)
        # 7 对反向覆盖 snp_pos (NM=0 on A2, NM=1 on A1)，保证 snp_pos 处总 A2 深度 = 15 (fwd=8, rev=7)
        # A1 在 snp_pos 处总深度 = 40，因此 A1 碱基占比 40/(40+15) = 72.7% >= 65%！
        # 旧代码无单倍型保护时会把 A2[snp_pos] 洗白成 A1[snp_pos]；启用 delta==0 原生保护后必须拒绝洗白！
        for i in range(8):
            s1 = 390 + (i % 6) * 6
            s2 = 755 + (i % 6) * 6
            read1 = a2_truth[s1 : s1 + rlen]
            read2 = a2_truth[s2 : s2 + rlen]
            qname = f"a2p_{i}"
            sam_lines.append(f"{qname}\t99\tA1\t{s1 + 1}\t0\t{rlen}M\t=\t{s2 + 1}\t515\t{read1}\t{qual}\tNM:i:1")
            sam_lines.append(f"{qname}\t147\tA1\t{s2 + 1}\t0\t{rlen}M\t=\t{s1 + 1}\t-515\t{read2}\t{qual}\tNM:i:0")
            sam_lines.append(f"{qname}\t99\tA2\t{s1 + 1}\t0\t{rlen}M\t=\t{s2 + 1}\t515\t{read1}\t{qual}\tNM:i:0")
            sam_lines.append(f"{qname}\t147\tA2\t{s2 + 1}\t0\t{rlen}M\t=\t{s1 + 1}\t-515\t{read2}\t{qual}\tNM:i:1")
        for i in range(7):
            qname_r = f"a2r_{i}"
            s_l = 220 + (i % 5) * 5
            s_r = 400 + (i % 5) * 5
            rl = a2_truth[s_l : s_l + rlen]
            rr = a2_truth[s_r : s_r + rlen]
            sam_lines.append(f"{qname_r}\t99\tA2\t{s_l + 1}\t0\t{rlen}M\t=\t{s_r + 1}\t330\t{rl}\t{qual}\tNM:i:0")
            sam_lines.append(f"{qname_r}\t147\tA2\t{s_r + 1}\t0\t{rlen}M\t=\t{s_l + 1}\t-330\t{rr}\t{qual}\tNM:i:0")
            sam_lines.append(f"{qname_r}\t99\tA1\t{s_l + 1}\t0\t{rlen}M\t=\t{s_r + 1}\t330\t{rl}\t{qual}\tNM:i:0")
            sam_lines.append(f"{qname_r}\t147\tA1\t{s_r + 1}\t0\t{rlen}M\t=\t{s_l + 1}\t-330\t{rr}\t{qual}\tNM:i:1")

        # 注意：A2 自身在 snp_pos 处有双链 delta==0 原生支撑（fwd 来自 a2p_i, rev 来自 a2r_i），
        # 而所有投 seq_a1[snp_pos] 的读段都来自 a1p_i（对 A2 delta==2），因此 snp_pos 必须受保护不被洗白！
        # 同时在 err_pos 处，所有读段都投 a2_truth[err_pos]，没有任何读段支持 seq_a2[err_pos]，因此必须被修复！
        pileups = {"A1": _ScaffoldPileup(seq_a1), "A2": _ScaffoldPileup(seq_a2)}
        _ingest_sam_stream(sam_lines, pileups, is_paired=True, max_insert_size=1500, use_nm_weighting=True)
        pol_a2, n_snp, n_indel = _select_and_apply_edits(pileups["A2"], min_depth=5, min_alt_frac=0.65)
        self.assertEqual(n_indel, 0)
        self.assertEqual(n_snp, 1)
        self.assertEqual(pol_a2[snp_pos], a2_truth[snp_pos], "A2 真实 SNP 不得被高丰度 A1 洗白")
        self.assertEqual(pol_a2[err_pos], a2_truth[err_pos], "A2 真正草图错误必须被修复")

    def test_polypolish_py_isolated_n_and_long_gap_guard(self):
        """Wave 11: 孤立 <=2 bp 的 N 在双链高置信支持下可修复；>=10 bp 科学缺口严禁篡改。"""
        from src.assembly.ngcs.shortread.polypolish_lite import (
            _ScaffoldPileup,
            _ingest_sam_stream,
            _select_and_apply_edits,
        )

        ref = ("ACGT" * 50) + "N" + ("TGCA" * 50) + ("N" * 10) + ("GCTA" * 50)
        n1_pos = 200
        gap_pos = 201 + 200
        truth = ("ACGT" * 50) + "C" + ("TGCA" * 50) + ("A" * 10) + ("GCTA" * 50)
        rlen = 150
        qual = "I" * rlen
        sam_lines = []
        for i in range(12):
            # 覆盖孤立 N (fwd + rev)
            st1 = 120 + (i % 4) * 5
            st2 = gap_pos - 70 + (i % 4) * 4
            s1 = truth[st1 : st1 + rlen]
            s2 = truth[st2 : st2 + rlen]
            qn = f"np_{i}"
            sam_lines.append(f"{qn}\t99\tc1\t{st1 + 1}\t0\t{rlen}M\t=\t{st2 + 1}\t450\t{s1}\t{qual}\tNM:i:1")
            sam_lines.append(f"{qn}\t147\tc1\t{st2 + 1}\t0\t{rlen}M\t=\t{st1 + 1}\t-450\t{s2}\t{qual}\tNM:i:10")
            # 补 rev 覆盖孤立 N
            st_l = 30 + (i % 4) * 5
            st_r = 140 + (i % 4) * 5
            qn2 = f"np2_{i}"
            sam_lines.append(f"{qn2}\t99\tc1\t{st_l + 1}\t0\t{rlen}M\t=\t{st_r + 1}\t260\t{truth[st_l : st_l + rlen]}\t{qual}\tNM:i:0")
            sam_lines.append(f"{qn2}\t147\tc1\t{st_r + 1}\t0\t{rlen}M\t=\t{st_l + 1}\t-260\t{truth[st_r : st_r + rlen]}\t{qual}\tNM:i:1")

        pileups = {"c1": _ScaffoldPileup(ref)}
        _ingest_sam_stream(sam_lines, pileups, is_paired=True, max_insert_size=1500, use_nm_weighting=True)
        pol, n_snp, _ = _select_and_apply_edits(pileups["c1"], min_depth=5, min_alt_frac=0.65)
        self.assertEqual(n_snp, 1)
        self.assertEqual(pol[n1_pos], "C")
        self.assertEqual(pol[gap_pos : gap_pos + 10], "N" * 10)

    def test_resolve_gap_with_dbg_deducts_endpoint_overlaps(self):
        """Wave 11: _resolve_gap_with_dbg 构造候选序列须精确扣除两端 dBG overlap，消除假串联重复。"""
        import random
        from src.assembly.ngcs.pipeline_hybrid import _resolve_gap_with_dbg

        rng = random.Random(2026113)
        ov = 55
        src_body = "".join(rng.choices("ACGT", k=300))
        mid_core_1 = "".join(rng.choices("ACGT", k=120))
        mid_core_2 = list(mid_core_1)
        mid_core_2[60] = "A" if mid_core_2[60] != "A" else "G"
        mid_core_2_s = "".join(mid_core_2)
        dst_body = "".join(rng.choices("ACGT", k=300))

        # 精确 55 bp dBG overlap 衔接: src->mid1/mid2->dst
        ov_l = src_body[-ov:]
        ov_r = dst_body[:ov]
        mid1 = ov_l + mid_core_1 + ov_r
        mid2 = ov_l + mid_core_2_s + ov_r

        unitig_dict = {"src": src_body, "mid1": mid1, "mid2": mid2, "dst": dst_body}
        out_edges = {
            ("src", "+"): {("mid1", "+"): ov, ("mid2", "+"): ov},
            ("mid1", "+"): {("dst", "+"): ov},
            ("mid2", "+"): {("dst", "+"): ov},
        }
        # 跨越读段严格对应无假串联重复的真序列（扣除两端 55 bp overlap）
        true_seq = src_body + mid_core_1 + dst_body
        gap_reads = [true_seq[180:520], true_seq[190:530], true_seq[200:540]]
        chosen, kind = _resolve_gap_with_dbg(
            ("src", "+"), ("dst", "+"), unitig_dict, out_edges,
            expected_gap_bp=len(mid_core_1) + ov, read_gap_seqs=gap_reads,
        )
        self.assertEqual(chosen, (("mid1", "+"),))
        self.assertIn("dbg", kind)
        # 确保若构造不含假重复时，read 中跨接 src[-30:]+mid_core_1[:30] 精确匹配
        self.assertTrue((src_body[-150:] + mid_core_1 + dst_body[:150]) in true_seq)

    def test_paf_primary_as_dedup_priority(self):
        """Wave 11: _dedup_contained_hits 优先保留 tp:A:P 与高 AS 比对而非盲选最长 aln_len。"""
        from src.assembly.ngcs.pipeline_hybrid import _dedup_contained_hits

        hits = [
            {
                "q_st": 0, "q_en": 1010, "q_len": 2000, "target": "u_alt", "strand": "+",
                "t_len": 3000, "t_st": 0, "t_en": 1010, "nmatch": 909, "aln_len": 1010,
                "mapq": 5, "is_primary": False, "as_score": 1100,
            },
            {
                "q_st": 0, "q_en": 1000, "q_len": 2000, "target": "u_pri", "strand": "+",
                "t_len": 3000, "t_st": 0, "t_en": 1000, "nmatch": 980, "aln_len": 1000,
                "mapq": 60, "is_primary": True, "as_score": 1800,
            },
        ]
        deduped = _dedup_contained_hits(hits)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["target"], "u_pri")

    def test_kirchhoff_shared_repeat_unlocks_prophage_and_host(self):
        """Wave 11: host 40x + phage_c 25x = 65x (25 kb 共享前噬菌体节点) 须由 Kirchhoff 流守恒识别为 repeat。"""
        from src.assembly.ngcs.pipeline_hybrid import _build_repeat_and_unique_sets

        records = [
            {"name": "host_L", "sequence": "A" * 20000, "length": 20000, "sr_circular": False, "sr_depth": 40.0},
            {"name": "host_R", "sequence": "C" * 20000, "length": 20000, "sr_circular": False, "sr_depth": 40.0},
            {"name": "phage_L", "sequence": "G" * 10000, "length": 10000, "sr_circular": False, "sr_depth": 25.0},
            {"name": "phage_R", "sequence": "T" * 10000, "length": 10000, "sr_circular": False, "sr_depth": 25.0},
            {"name": "shared_P", "sequence": "AC" * 12500, "length": 25000, "sr_circular": False, "sr_depth": 65.0},
        ]
        out_edges = {
            ("host_L", "+"): {("shared_P", "+"): 55},
            ("phage_L", "+"): {("shared_P", "+"): 55},
            ("shared_P", "+"): {("host_R", "+"): 55, ("phage_R", "+"): 55},
        }
        in_edges = {
            ("shared_P", "+"): {("host_L", "+"): 55, ("phage_L", "+"): 55},
            ("host_R", "+"): {("shared_P", "+"): 55},
            ("phage_R", "+"): {("shared_P", "+"): 55},
        }
        uniq, rep, _circ, _med = _build_repeat_and_unique_sets(
            records=records, out_edges=out_edges, in_edges=in_edges,
            ont_depth={r["name"]: r["sr_depth"] for r in records},
            circular_spanning={}, read_pair_adj={}, read_in_adj={},
        )
        self.assertIn("shared_P", rep)
        self.assertNotIn("shared_P", uniq)

    def test_stitch_cons_rejects_unanchored_and_short_gap_no_raw_read(self):
        """Wave 11: 锚点失配时严禁静默返回未裁侧翼造成巨型插入；<60 bp 间隙严禁泄漏单条裸 ONT 读段。"""
        import random
        from src.assembly.ngcs.pipeline_hybrid import _racon_consensus_gap, _try_stitch_cons_into_pair

        rng = random.Random(2026114)
        left_buf = "".join(rng.choices("ACGT", k=500))
        right_seq = "".join(rng.choices("ACGT", k=500))
        unrelated_cons = "".join(rng.choices("ACGT", k=900))
        res = _try_stitch_cons_into_pair(left_buf, unrelated_cons, right_seq, is_last=False, skip_last_anchor=False)
        self.assertIsNone(res)

        # <60 bp 间隙若 3 条读段长度与内容完全不一致（无法形成多数共识），严禁返回裸 template
        short_reads = ["A" * 40, "C" * 42, "G" * 44]
        self.assertIsNone(_racon_consensus_gap(short_reads, threads=2))

    def test_gfa_fusion_rescues_low_k_contigs_and_select_strategy_cov_tag(self):
        """Wave 11: GFA 加载须合并 assembly.fasta 中独有的低-k 补救 contig；select_hybrid_strategy 支持 cov= 与 >=5kb 回退。"""
        import random
        from src.assembly.ngcs.pipeline_hybrid import _try_load_gfa_graph, select_hybrid_strategy

        rng = random.Random(2026115)
        u1 = "".join(rng.choices("ACGT", k=2000))
        u2 = u1[-55:] + "".join(rng.choices("ACGT", k=2000))
        b_rescue = "".join(rng.choices("ACGT", k=1500))

        with tempfile.TemporaryDirectory() as tmp_dir:
            gfa = Path(tmp_dir) / "assembly.gfa"
            fa = Path(tmp_dir) / "assembly.fasta"
            gfa.write_text(
                f"H\tVN:Z:1.0\nS\tu1\t{u1}\tDP:f:40.0\nS\tu2\t{u2}\tDP:f:40.0\nL\tu1\t+\tu2\t+\t55M\n",
                encoding="utf-8",
            )
            fa.write_text(
                f">c1 length=2000 depth=40.0\n{u1}\n>b_6x length=1500 depth=6.0\n{b_rescue}\n",
                encoding="utf-8",
            )
            loaded = _try_load_gfa_graph(str(fa), prefer_full_unitigs=True)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            gfa_records, _out_e, _in_e, _k, orig_names, gfa_tmp_dir, _active_fa = loaded
            import shutil
            shutil.rmtree(gfa_tmp_dir, ignore_errors=True)
            seqs_loaded = {r["sequence"] for r in gfa_records}
            self.assertIn(b_rescue, seqs_loaded)
            self.assertTrue(any("b_6x" in nm for nm in orig_names))

            frag_fa = Path(tmp_dir) / "frag_cov.fasta"
            frag_fa.write_text(
                f">c1 length=12000 cov=45.0\n{'A' * 100}\n"
                f">c2 length=9000 cov=12.0\n{'C' * 100}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                select_hybrid_strategy(
                    ont_n50=12000, ont_est_cov=35.0, sr_mode="isolate", strategy="auto", unitigs_fa=str(frag_fa),
                ),
                "sr_first",
            )


if __name__ == "__main__":
    unittest.main()
