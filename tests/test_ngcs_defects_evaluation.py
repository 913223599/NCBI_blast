# -*- coding: utf-8 -*-
"""
NGCS 组装引擎长读长缺陷基准评估测试套件 (Defects Baseline Evaluation Suite)

本测试套件严格重现与量化 NGCS 组装引擎当前生产代码中的三大核心缺陷：
1. 幽灵片段过滤缺陷：当前后处理缺乏读长覆盖度接口，无法根据真实测序深度过滤 1x~3x 假装配片段；
2. 三代长读长 Dovetail 零容错缺陷：当前无法在 2%~4% 测序噪声下完成重叠片段融合；
3. 环化闭合缺陷：当前在轻微测序噪声下无法识别首尾重叠（DTR），导致 is_circular 丢失。
"""

import unittest
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.assembly.ngcs.consensus.post_processor import AssemblyPostProcessor
import pytest

pytestmark = pytest.mark.offline


def generate_pseudo_random_dna(length: int, seed: int = 42) -> str:
    """生成具有高复杂度、信息熵接近 2.0 的伪随机真实 DNA 序列"""
    bases = ['A', 'C', 'G', 'T']
    res = []
    state = seed
    for _ in range(length):
        state = (state * 1103515245 + 12345) & 0x7fffffff
        res.append(bases[(state >> 16) % 4])
    return "".join(res)


class TestNGCSCurrentDefectsEvaluation(unittest.TestCase):
    """当前 NGCS 引擎缺陷基线评估测试"""

    def setUp(self):
        self.processor = AssemblyPostProcessor(verbose=False)

    def test_defect_1_spurious_low_coverage_ghost_contigs(self):
        """
        [缺陷评估 1] 幽灵片段未能过滤基线测试
        构造 1 条真实高深度染色体 (600x) 与 2 条只有 1x~2x 深度的假装配幽灵片段（真实高复杂度序列）。
        当前 AssemblyPostProcessor 的 stitch_chromosomes 根本不支持接收覆盖度字典，
        无法根据真实测序深度剔除假片段。
        """
        true_chromosome = generate_pseudo_random_dna(5000, seed=101)
        ghost_contig_1 = generate_pseudo_random_dna(2000, seed=202) # 假片段 1 (深度 1.0x)
        ghost_contig_2 = generate_pseudo_random_dna(2000, seed=303) # 假片段 2 (深度 1.5x)

        raw_contigs = [
            ("contig_real", true_chromosome, False),
            ("contig_ghost_1", ghost_contig_1, False),
            ("contig_ghost_2", ghost_contig_2, False),
        ]

        coverage_map = {
            "contig_real": 600.0,
            "contig_ghost_1": 1.0,
            "contig_ghost_2": 1.5,
        }
        curated = self.processor.stitch_chromosomes(
            raw_contigs,
            coverage_map=coverage_map,
            global_depth=600.0,
        )

        # 回归断言：内置优化版后处理已支持覆盖度感知过滤，精准剔除低深度幽灵片段
        self.assertEqual([c[0] for c in curated], ["contig_real"])

    def test_defect_2_dovetail_zero_tolerance_failure(self):
        """
        [缺陷评估 2] 三代长读长 Dovetail 零容错断裂基线测试
        构造两条两端存在 480 bp 重叠的片段，重叠区引入 3% 单分子测序残余噪声。
        """
        prefix = generate_pseudo_random_dna(800, seed=401)
        overlap_true = generate_pseudo_random_dna(480, seed=402)
        suffix = generate_pseudo_random_dna(800, seed=403)

        seqA = prefix + overlap_true
        
        # 在 seqB 的重叠区人为引入 3% 变异（模拟单分子测序噪声）
        overlap_noisy_list = list(overlap_true)
        for i in range(10, len(overlap_noisy_list), 33):
            overlap_noisy_list[i] = 'A' if overlap_noisy_list[i] != 'A' else 'T'
        overlap_noisy = "".join(overlap_noisy_list)

        seqB = overlap_noisy + suffix

        ovlp_len, fused = self.processor.find_dovetail_overlap(
            seqA, seqB, min_ovlp=50, max_error_rate=0.05
        )

        # 回归断言：内置优化版支持容错 Dovetail 融合
        self.assertGreaterEqual(ovlp_len, 450)
        self.assertEqual(len(fused), 2080)

    def test_defect_3_circular_closure_missing_on_noisy_overlap(self):
        """
        [缺陷评估 3] 首尾重叠但带有残余测序噪声时，环化判定丢失基线测试
        构造一条自然环状噬菌体基因组，首尾端到端重叠 600 bp（含 2.5% 残余测序噪声）。
        """
        core = generate_pseudo_random_dna(1500, seed=501)
        dtr_true = generate_pseudo_random_dna(600, seed=502)

        # 首尾带有 DTR 重叠，且末端含有 2.5% 残余噪声
        dtr_noisy = list(dtr_true)
        for i in range(15, len(dtr_noisy), 40):
            dtr_noisy[i] = 'G' if dtr_noisy[i] != 'G' else 'C'
        dtr_noisy_str = "".join(dtr_noisy)

        # 模拟组装出的线性重叠片段: DTR + Core + DTR(轻微噪声)
        concatenated_seq = dtr_true + core + dtr_noisy_str

        trimmed_seq, is_circ, ovlp = self.processor.trim_circular_dtr_adaptive(
            concatenated_seq, min_ovlp=150, max_error_rate=0.05
        )

        # 回归断言：内置优化版在 2.5% 残余噪声下仍可精准闭环并修剪冗余 DTR
        self.assertTrue(is_circ)
        self.assertEqual(len(trimmed_seq), 2100)
        self.assertEqual(ovlp, 600)


if __name__ == "__main__":
    unittest.main()
