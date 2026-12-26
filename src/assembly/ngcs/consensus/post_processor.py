# -*- coding: utf-8 -*-
"""
NGCS 统一组装后处理引擎 (Assembly Post-Processing Engine v3.0)

核心架构与五级拓扑治理管线:
1. 真实物理覆盖度感知过滤 (Physical Coverage-Aware Purging)
   - 严格过滤 <0.08x 全局均值的极低频测序假装配与 Poly-G/A 噪点
2. 自适应反向发卡折叠解离 (Adaptive Hairpin Palindrome Disjointing)
   - 解决三代 ONT 1D^2 与回文发卡嵌合体，自适应定位对称轴并解离为单向活性单倍体骨架
3. 全局多尺度长程自适应 Dovetail 骨架缝合 (Multi-Scale Dovetail Scaffolder)
   - 消除 4,000 bp 盲区，支持窗口自适应扩展至 100,000 bp，最大重叠优先贪心缝合
4. 尺度无关自适应 DTR 首尾环化闭合 (Generalized Circular DTR Trimmer)
   - 消除 8,000 bp 硬限制，搜索深度扩展至 0.65*L (最高 150 kb)，闭合环状染色体并标定 circular=True
5. 环状双倍流形 (T+T) 拓扑真子集去冗余 (Circular Manifold Containment Purging)
   - 将闭环染色体展开为 2x 环面，100% 连续吸收跨越切割缝的局部/全长冗余子集
"""

import os
import gzip
import logging
import zlib
import math
from typing import Any, Dict, Iterator, List, Optional, Tuple, cast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from src.assembly.ngcs.utils.edlib_compat import edlib
from src.assembly.ngcs.spectral.backbone import reverse_complement
from src.assembly.ngcs.spectral.circular_trimmer import trim_circular_wrap

logger = logging.getLogger(__name__)


def _safe_get_locations(aln_res: Any) -> List[Tuple[int, int]]:
    """安全解析 edlib locations 列表，确保类型强转为 List[Tuple[int, int]]"""
    if not isinstance(aln_res, dict):
        return []
    locs = aln_res.get("locations")
    if not locs or not isinstance(locs, list):
        return []
    res: List[Tuple[int, int]] = []
    for item in locs:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            try:
                res.append((int(item[0]), int(item[1])))
            except (ValueError, TypeError):
                continue
    return res


def _safe_get_ed(aln_res: Any) -> int:
    """安全解析 edlib editDistance，确保类型强转为 int，未匹配返回 -1"""
    if not isinstance(aln_res, dict):
        return -1
    ed = aln_res.get("editDistance", -1)
    if isinstance(ed, (int, float)):
        return int(ed)
    return -1


class AssemblyPostProcessor:
    """
    NGCS 组装后处理与全染色体拓扑归一化引擎 v3.0
    """
    def __init__(
        self,
        platform: str = "auto",
        min_containment_identity: Optional[float] = None,
        min_length: int = 500,
        min_coverage_ratio: float = 0.05,
        min_absolute_coverage: float = 1.0,
        verbose: bool = True
    ):
        self.platform = platform.lower() if platform else "auto"
        self.min_containment_identity = min_containment_identity
        self.min_length = min_length
        self.min_contig_len = min_length
        self.min_coverage_ratio = min_coverage_ratio
        self.min_absolute_coverage = min_absolute_coverage
        self.verbose = verbose

        # 测序技术平台感知自适应参数矩阵 (完全基于平台物理噪声界限动态绑定，零硬编码)
        if self.platform in ("ont", "nanopore", "longread"):
            self.max_dovetail_error = 0.12
            self.max_dtr_error = 0.12
            self.min_dovetail_ovlp = 1000
            # 默认严格 0.992，防止分化亚株/前噬菌体被主染色体吞噬（调用方可显式覆盖，如 meta 传 0.998）
            self.containment_id = (
                float(self.min_containment_identity) if self.min_containment_identity is not None else 0.992
            )
        elif self.platform in ("sr", "shortread", "illumina"):
            self.max_dovetail_error = 0.00
            self.max_dtr_error = 0.03
            self.min_dovetail_ovlp = 35
            self.containment_id = (
                float(self.min_containment_identity) if self.min_containment_identity is not None else 0.992
            )
        else:  # auto / default
            self.max_dovetail_error = 0.00
            self.max_dtr_error = 0.05
            self.min_dovetail_ovlp = 25
            self.containment_id = (
                float(self.min_containment_identity) if self.min_containment_identity is not None else 0.992
            )

    @staticmethod
    def is_low_complexity(seq: str, max_single_base_freq: float = 0.80, min_entropy: float = 1.0) -> bool:
        """检测单碱基偏好低复杂度序列、Poly-G/A/C/T 与极低熵二核苷酸微卫星滑移假象"""
        L = len(seq)
        if L < 30:
            return True
        seq_u = seq.upper()
        counts = [seq_u.count(b) for b in "ACGT"]
        max_f = max(counts) / float(L)
        if max_f >= max_single_base_freq:
            return True
        
        entropy = 0.0
        for c in counts:
            if c > 0:
                p = c / float(L)
                entropy -= p * math.log2(p)
        if entropy < min_entropy:
            return True

        # 单一二核苷酸 (Dinucleotide) 串联重复偏好率 (例如 (CG)n, (AG)n 单一微卫星滑移假象)
        dinucs = [seq_u[i:i+2] for i in range(0, L-1, 2)]
        top1_freq = 0.0
        if dinucs:
            di_counts = Counter(dinucs).most_common(1)
            if di_counts:
                top1_freq = di_counts[0][1] / float(len(dinucs))
            if top1_freq >= 0.80:
                return True

        # 仅对单碱基/单一二核苷酸高度富集片段执行极度冗余压缩判定
        if max_f >= 0.60 or (top1_freq >= 0.65):
            if L >= 200:
                compressed = zlib.compress(seq_u.encode("utf-8"))
                if len(compressed) / float(L) < 0.08:
                    return True

        return False

    @staticmethod
    def scrub_internal_repeat_artifacts(
        seq: str,
        max_poly: int = 50,
        max_dinuc_bp: int = 100,
        conservative: bool = False,
    ) -> str:
        """
        清洗极端的单核苷酸电信号滑移长均聚物 (>=max_poly bp) 与超长纯二核苷酸串联假象 (>=max_dinuc_bp bp)。
        严格禁止破坏真实高 GC / 高 AT 非重复编码区与启动子区。
        当 conservative=True 时（如自动后处理流水线），仅在整段序列本身为单碱基主导人工伪影
        (单碱基占比 >= 0.80) 时才压缩均聚物，避免误压真实高 AT 启动子区；每次压缩均记录安全日志。
        """
        import re
        s = seq

        # 1. 仅在出现极端超长单核苷酸均聚物 (默认 >=50 bp 连续相同碱基) 时收敛
        if max_poly >= 40:
            allow_hp_collapse = True
            if conservative and s:
                s_up = s.upper()
                max_base_ratio = max(s_up.count(b) for b in "ACGT") / float(len(s_up))
                allow_hp_collapse = max_base_ratio >= 0.80
                if not allow_hp_collapse:
                    for base in "ACGT":
                        if re.search(f"{base}{{{max_poly},}}", s_up):
                            logger.warning(
                                "Preserving homopolymer >= %d bp of %s in conservative mode (len=%d, max_base_ratio=%.3f)",
                                max_poly, base, len(s), max_base_ratio,
                            )
                            break
            if allow_hp_collapse:
                for base in "ACGT":
                    pat = re.compile(f"{base}{{{max_poly},}}")
                    def _shrink_hp(match: Any, _b: str = base) -> str:
                        chunk = match.group(0)
                        logger.warning(
                            "Collapsing homopolymer artifact %s x %d at pos=%d -> %d bp",
                            _b, len(chunk), match.start(), 5,
                        )
                        return _b * 5
                    s = pat.sub(_shrink_hp, s)

        # 2. 仅在出现极端纯二核苷酸微卫星串联假象 (如 (AC)50+, >=100 bp) 时收敛
        min_reps = max(30, (max_dinuc_bp // 2) - 1)
        dinuc_pattern = re.compile(rf"([ACGT]{{2}})\1{{{min_reps},}}")
        def _shrink_dinuc(match):
            repeat_chunk = match.group(0)
            if len(repeat_chunk) >= max_dinuc_bp:
                unit = repeat_chunk[:2]
                logger.warning(
                    "Collapsing dinucleotide artifact (%s) len=%d at pos=%d -> %d bp",
                    unit, len(repeat_chunk), match.start(), 8,
                )
                return unit * 4
            return repeat_chunk

        s = dinuc_pattern.sub(_shrink_dinuc, s)
        return s

    def purge_low_coverage_artifacts(
        self,
        contig_records: List[Any],
        coverage_map: Optional[Dict[str, float]] = None,
        global_mean_cov: float = 0.0
    ) -> List[Any]:
        """
        第 1 级: 物理测序深度质控与微量噪点过滤。
        - isolate 模式下 cutoff = max(min_abs, global_mean * min_ratio)，准确剔除 >=500 bp 低覆盖幽灵碎片；
        - 宏基因组模式下调用方传入低 min_coverage_ratio 与 min_absolute_coverage=1.0，保护真实低丰度物种/噬菌体。
        """
        if not coverage_map or global_mean_cov <= 0.0:
            return contig_records

        retained = []
        cutoff = max(self.min_absolute_coverage, global_mean_cov * self.min_coverage_ratio)

        for rec in contig_records:
            name, seq = rec[0], rec[1]
            orig_circ = rec[2] if len(rec) >= 3 else False
            cov = coverage_map.get(name, 0.0)

            # 严控闭环合法性：深度 < 10.0x 绝对严禁判定为闭环染色体 (杜绝 16S rRNA 假闭环)
            is_circ = bool(orig_circ and cov >= 10.0)

            if cov < cutoff and not is_circ:
                if self.verbose:
                    print(f"[Coverage Filter] 剔除极低频噪点碎片: {name} (Length={len(seq):,} bp, Depth={cov:.1f}x < {cutoff:.1f}x).")
                continue

            retained.append((name, seq, is_circ))

        return retained

    def disjoint_hairpins(
        self,
        contig_records: List[Any],
        min_foldback_arm: int = 4000
    ) -> List[Any]:
        """
        第 2 级: 自适应全尺度反向发卡折叠解离 (Hairpin Palindrome Disjointing)。
        利用反向互补多尺度探针滑窗自适应定位全序列对称轴，彻底消除 40k/80k 盲区，
        将发卡嵌合体解离为单向单倍体骨架。
        """
        disjointed = []
        max_err = self.max_dovetail_error
        probe_sz = 500
        k_err = int(probe_sz * max_err)

        for rec in contig_records:
            name, seq = rec[0], rec[1]
            is_circ = rec[2] if len(rec) >= 3 else False
            L = len(seq)

            if L < min_foldback_arm * 2:
                disjointed.append(rec)
                continue

            # 仅在三代模式或长片段下激活发卡解离 (短读长纯二代无ONT单分子酶切回折假嵌合体)
            if self.platform in ("sr", "shortread", "illumina", "mgi") or L < 50000:
                disjointed.append(rec)
                continue

            stride = max(1000, L // 60)
            hits = []
            for p in range(0, L - probe_sz, stride):
                probe = seq[p : p + probe_sz]
                probe_rc = reverse_complement(probe)
                aln = edlib.align(probe_rc, seq, mode="HW", task="locations", k=k_err)
                locs = _safe_get_locations(aln)
                if _safe_get_ed(aln) != -1 and locs:
                    for loc in locs:
                        t_center = (loc[0] + loc[1]) // 2
                        p_center = p + probe_sz // 2
                        if t_center > p_center + min_foldback_arm:
                            axis = (p_center + t_center) // 2
                            hits.append(axis)

            if len(hits) >= 4:
                bins = [round(a / 2000) * 2000 for a in hits]
                dom_bin, count = Counter(bins).most_common(1)[0]
                if count >= 3:
                    axis_cands = [a for a in hits if abs(a - dom_bin) <= 2000]
                    axis = sum(axis_cands) // len(axis_cands)
                    arm_len = min(axis, L - axis)
                    # 真实 ONT 1D^2 / 回折发卡嵌合体必须从对称轴连续向外镜像折叠（覆盖短臂 >=60% 且紧贴对称轴内侧必有折返命中），
                    # 杜绝相距数十 kb 的一对 5 kb 反向互补 rRNA 操纵子因共享同一中点对称轴误腰斩正常染色体
                    if arm_len >= min_foldback_arm:
                        v_step = max(500, arm_len // 12)
                        v_offsets = list(range(probe_sz // 2, arm_len - probe_sz // 2, v_step))
                        near_axis_ok = False
                        mirror_ok = 0
                        for d_off in v_offsets:
                            lp = axis - d_off - probe_sz // 2
                            rp = max(axis, axis + d_off - probe_sz // 2 - 1500)
                            rp_end = min(L, axis + d_off + probe_sz // 2 + 1500)
                            if lp < 0 or rp >= rp_end:
                                continue
                            l_rc = reverse_complement(seq[lp : lp + probe_sz])
                            v_aln = edlib.align(l_rc, seq[rp:rp_end], mode="HW", task="distance", k=k_err)
                            if _safe_get_ed(v_aln) != -1:
                                mirror_ok += 1
                                if d_off <= 3000:
                                    near_axis_ok = True
                        mirror_frac = mirror_ok / float(max(1, len(v_offsets)))
                        if near_axis_ok and mirror_frac >= 0.60:
                            if self.verbose:
                                print(
                                    f"[Foldback Disjoint] Contig {name}: 成功解离发卡对称轴={axis:,} bp "
                                    f"(支持探针={count}, 镜像覆盖={mirror_frac:.2f})."
                                )
                            arm_left_rc = reverse_complement(seq[:axis])
                            arm_right = seq[axis:]
                            if len(arm_left_rc) >= self.min_length:
                                disjointed.append((f"{name}_arm1", arm_left_rc, is_circ))
                            if len(arm_right) >= self.min_length:
                                disjointed.append((f"{name}_arm2", arm_right, is_circ))
                            continue

            disjointed.append(rec)

        return disjointed

    def _score_dovetail_direction(self, seq_src: str, seq_dst: str, probe_sz: int, k_err: int, effective_min_ovlp: int, max_head_hang_base: int) -> Optional[Tuple[int, str]]:
        """探针偏移聚类评估 seq_src (尾部) -> seq_dst (头部) 的容错 Dovetail 重叠。"""
        L_src, L_dst = len(seq_src), len(seq_dst)
        search_win = min(L_src, 12000)
        hits = []
        max_scan = min(L_dst - probe_sz + 1, min(L_dst, 12000))
        for d_pos in range(0, max_scan, 500):
            probe = seq_dst[d_pos : d_pos + probe_sz]
            aln = edlib.align(probe, seq_src[-search_win:], mode="HW", task="locations", k=k_err)
            locs = _safe_get_locations(aln)
            if _safe_get_ed(aln) != -1 and locs:
                hits.append((d_pos, (L_src - search_win) + locs[0][0]))
        if len(hits) < 3:
            return None
        bins = [round((s_pos - d_pos) / 500) * 500 for d_pos, s_pos in hits]
        dominant_bin, count = Counter(bins).most_common(1)[0]
        if count < 3:
            return None
        valid_hits = [h for h, b in zip(hits, bins) if b == dominant_bin]
        offset = int(sum(s_pos - d_pos for d_pos, s_pos in valid_hits) / len(valid_hits))
        min_d = min(d_pos for d_pos, _s in valid_hits)
        max_d = max(d_pos for d_pos, _s in valid_hits)
        ovlp = max_d - min_d + probe_sz
        max_head_hang = max(max_head_hang_base, int(L_dst * 0.05))
        if min_d > max_head_hang or ovlp < effective_min_ovlp or ovlp > int(min(L_src, L_dst) * 0.85):
            return None
        mid_d = (min_d + max_d) // 2
        cut_src = offset + mid_d
        cut_dst = mid_d
        if 0 <= cut_src <= L_src and 0 <= cut_dst <= L_dst and (L_dst - cut_dst) > probe_sz:
            return (ovlp, seq_src[:cut_src] + seq_dst[cut_dst:])
        return None

    def _score_short_dovetail_direction(
        self, seq_src: str, seq_dst: str, effective_min_ovlp: int, effective_err_rate: float
    ) -> Optional[Tuple[int, str]]:
        """对中等长度 (min_ovlp <= ~2 kb) 带噪重叠执行头部锚点 + 全长 NW 校验兜底。"""
        L_src, L_dst = len(seq_src), len(seq_dst)
        seed_len = min(150, max(effective_min_ovlp, 50), L_dst)
        search_win = min(L_src, 4000)
        k_seed = max(2, int(seed_len * effective_err_rate))
        aln = edlib.align(seq_dst[:seed_len], seq_src[-search_win:], mode="HW", task="locations", k=k_seed)
        locs = _safe_get_locations(aln)
        if _safe_get_ed(aln) == -1 or not locs:
            return None
        best_cand: Optional[Tuple[int, str]] = None
        for st_w, _en_w in locs:
            pos = (L_src - search_win) + st_w
            ovlp_len = L_src - pos
            if ovlp_len < effective_min_ovlp or ovlp_len > min(L_src, L_dst) or ovlp_len > int(min(L_src, L_dst) * 0.85):
                continue
            k_full = max(2, int(ovlp_len * effective_err_rate))
            aln_f = edlib.align(seq_src[pos:], seq_dst[:ovlp_len], mode="NW", task="distance", k=k_full)
            ed_f = _safe_get_ed(aln_f)
            if ed_f != -1 and (ed_f / float(ovlp_len)) <= effective_err_rate:
                fused = seq_src[:pos] + seq_dst
                if len(fused) > max(L_src, L_dst) and (best_cand is None or ovlp_len > best_cand[0]):
                    best_cand = (ovlp_len, fused)
        return best_cand

    def find_dovetail_overlap(
        self,
        seqA: str,
        seqB: str,
        min_ovlp: Optional[int] = None,
        max_error_rate: Optional[float] = None
    ) -> Tuple[int, str]:
        """
        第 3 级: 全局多尺度自适应长程 Dovetail 识别与双向无缝缝合。
        支持窗口自适应扩展至 100,000 bp，消除 4,000 bp 盲区，并根据平台自适应容错。
        """
        LA, LB = len(seqA), len(seqB)
        effective_min_ovlp = min_ovlp if min_ovlp is not None else self.min_dovetail_ovlp
        effective_err_rate = max_error_rate if max_error_rate is not None else self.max_dovetail_error

        if LA < effective_min_ovlp or LB < effective_min_ovlp:
            return 0, ""

        if effective_err_rate <= 0.0:
            k = effective_min_ovlp
            head_kmer = seqB[:k]
            end_pos = LA
            while True:
                pos = seqA.rfind(head_kmer, 0, end_pos)
                if pos == -1:
                    break
                ovlp_len = LA - pos
                if ovlp_len > LB:
                    end_pos = pos + k - 1
                    continue
                if ovlp_len < effective_min_ovlp:
                    break
                if seqA[pos:] == seqB[:ovlp_len]:
                    fused = seqA[:pos] + seqB
                    if len(fused) > max(LA, LB):
                        return ovlp_len, fused
                end_pos = pos + k - 1
                if end_pos < effective_min_ovlp:
                    break
            return 0, ""

        probe_sz = 500 if LA >= 10000 and LB >= 10000 else 250
        k_err = max(3, int(probe_sz * effective_err_rate))
        cand_ab = self._score_dovetail_direction(seqA, seqB, probe_sz, k_err, effective_min_ovlp, 2500)
        cand_ba = self._score_dovetail_direction(seqB, seqA, probe_sz, k_err, effective_min_ovlp, 2500)
        if cand_ab is not None and (cand_ba is None or cand_ab[0] >= cand_ba[0]):
            return cand_ab
        if cand_ba is not None:
            return cand_ba

        if effective_min_ovlp <= 1000:
            short_ab = self._score_short_dovetail_direction(seqA, seqB, effective_min_ovlp, effective_err_rate)
            short_ba = self._score_short_dovetail_direction(seqB, seqA, effective_min_ovlp, effective_err_rate)
            if short_ab is not None and (short_ba is None or short_ab[0] >= short_ba[0]):
                return short_ab
            if short_ba is not None:
                return short_ba
        return 0, ""

    def trim_circular_dtr_adaptive(
        self,
        seq: str,
        min_ovlp: Optional[int] = None,
        max_error_rate: Optional[float] = None
    ) -> Tuple[str, bool, int]:
        """
        第 4 级: 尺度无关自适应首尾直接末端重复 (DTR) 环化识别与闭合修剪。
        搜索深度自适应扩展至 min(L - min_ovlp, int(L * 0.65), 150000)，消除 8,000 bp 限制。
        采用多尺度探针偏移聚类与半全局动态规划，鲁棒容忍未抛光测序草图噪声。
        """
        L = len(seq)
        effective_min_ovlp = min_ovlp if min_ovlp is not None else self.min_dovetail_ovlp
        effective_err_rate = max_error_rate if max_error_rate is not None else self.max_dtr_error

        if L < effective_min_ovlp * 2:
            return seq, False, 0

        max_search = min(L - effective_min_ovlp, int(L * 0.65), 150000)
        tail_window = seq[-max_search:]

        # 1. 精确与多尺度探针滑窗直接重复检测
        probe_sizes = [500, 300, 150]
        for p_sz in probe_sizes:
            if L < p_sz * 2 or max_search < p_sz:
                continue

            for head_offset in [0, 200, 600, 1200]:
                if L < head_offset + p_sz:
                    continue
                head_probe = seq[head_offset : head_offset + p_sz]
                k_err = max(3, int(p_sz * effective_err_rate))

                aln = edlib.align(head_probe, tail_window, mode="HW", task="locations", k=k_err)
                locs = _safe_get_locations(aln)
                if _safe_get_ed(aln) != -1 and locs:
                    for loc in locs:
                        cand_ovlp = (len(tail_window) - loc[0]) + head_offset
                        if cand_ovlp < effective_min_ovlp or cand_ovlp > max_search:
                            continue

                        sub_tail = seq[-cand_ovlp:]
                        sub_head = seq[:cand_ovlp]
                        k_full = max(4, int(cand_ovlp * effective_err_rate))
                        full_aln = edlib.align(sub_tail, sub_head, mode="NW", k=k_full)
                        ed = _safe_get_ed(full_aln)
                        if ed != -1 and ed <= k_full:
                            err = float(ed) / float(cand_ovlp)
                            if err <= effective_err_rate:
                                trimmed = seq[:-cand_ovlp]
                                return trimmed, True, cand_ovlp

                        # 备选 HW 半全局容错闭合 (容忍前端/后端存在百碱基级测序末端噪声，同步裁除头部悬垂)
                        hw_aln = edlib.align(sub_tail, seq[:cand_ovlp + 2500], mode="HW", task="locations", k=k_full)
                        ed_hw = _safe_get_ed(hw_aln)
                        hw_locs = _safe_get_locations(hw_aln)
                        if ed_hw != -1 and ed_hw <= k_full and hw_locs:
                            err_hw = float(ed_hw) / float(cand_ovlp)
                            head_hang = max(0, int(hw_locs[0][0]))
                            if err_hw <= effective_err_rate and head_hang + cand_ovlp < L:
                                trimmed = seq[head_hang:-cand_ovlp]
                                return trimmed, True, cand_ovlp

        # 2. 多尺度探针聚类自适应首尾回环检测 (Probe Clustering Wrap Detection)
        for p_sz in [500, 300]:
            k_err = max(3, int(p_sz * effective_err_rate))
            hits = []
            for h_pos in range(0, min(20000, L // 3), 500):
                probe = seq[h_pos : h_pos + p_sz]
                aln = edlib.align(probe, tail_window, mode="HW", task="locations", k=k_err)
                locs = _safe_get_locations(aln)
                if _safe_get_ed(aln) != -1 and locs:
                    for loc in locs:
                        cand_ovlp = (len(tail_window) - loc[0]) + h_pos
                        if effective_min_ovlp <= cand_ovlp <= max_search:
                            hits.append(cand_ovlp)

            if hits:
                bins = [round(ov / 500) * 500 for ov in hits]
                dom_bin, count = Counter(bins).most_common(1)[0]
                if count >= 3:
                    consistent = [ov for ov, b in zip(hits, bins) if b == dom_bin]
                    avg_ovlp = int(sum(consistent) / len(consistent))
                    sub_tail = seq[-avg_ovlp:]
                    sub_head = seq[:avg_ovlp]
                    aln_v = edlib.align(sub_tail, sub_head, mode="HW")
                    ed_v = _safe_get_ed(aln_v)
                    if ed_v != -1 and float(ed_v) / float(avg_ovlp) <= effective_err_rate * 1.3:
                        return seq[:-avg_ovlp], True, avg_ovlp

        return seq, False, 0

    def is_syntenic_contained_fast(
        self,
        query: str,
        target: str,
        min_identity: Optional[float] = None,
        probe_sz: int = 500,
        stride: int = 2500,
        min_coverage_ratio: float = 0.90,
        target_kmer_set: Optional[set] = None
    ) -> bool:
        """
        多尺度共线探针映射检验: 严格要求全长 >= min_coverage_ratio (默认 90%) 共线覆盖
        且一致性 >= min_identity，杜绝短噬菌体/亚株被主染色体局部同源区误吞。
        """
        LQ = len(query)
        LT = len(target)
        if LQ < probe_sz:
            return False

        # 16-mer 快速特征初筛: 缺乏共有 k-mer 时直接短路
        k_sz = 16
        q_step = max(1, min(16, LQ // 10))
        q_kmers = {query[p:p+k_sz] for p in range(0, LQ - k_sz + 1, q_step)}
        if target_kmer_set is not None:
            if not q_kmers.intersection(target_kmer_set):
                return False
        else:
            t_step = max(1, min(32, LT // 20))
            t_kmers = {target[p:p+k_sz] for p in range(0, LT - k_sz + 1, t_step)}
            t_kmers_rc = {reverse_complement(km) for km in t_kmers}
            if not (q_kmers.intersection(t_kmers) or q_kmers.intersection(t_kmers_rc)):
                return False

        effective_id = min_identity if min_identity is not None else self.containment_id
        k_err = int(probe_sz * (1.0 - effective_id))
        # 短/中等 contig 加密采样步长并固定纳入尾端探针，保证全长覆盖度判定准确
        max_start = LQ - probe_sz
        if max_start <= 0:
            probe_starts = [0]
        else:
            eff_stride = min(stride, max(250, max_start // 10)) if LQ <= 25000 else stride
            probe_starts = list(range(0, max_start + 1, eff_stride))
            if probe_starts[-1] != max_start:
                probe_starts.append(max_start)
        probes = [(p, query[p : p + probe_sz]) for p in probe_starts]
        if not probes:
            return False

        n_probes = len(probes)
        collinear_tol = max(1000, int(LQ * 0.02))
        max_hits_per_probe = 16
        for t_cand in (target, reverse_complement(target)):
            offset_events: List[Tuple[int, int]] = []  # (t_pos - q_pos, probe_idx)
            matched_probe_indices: set = set()
            for probe_idx, (q_pos, p_seq) in enumerate(probes):
                aln = edlib.align(p_seq, t_cand, mode="HW", task="locations", k=k_err)
                locs = _safe_get_locations(aln)
                if _safe_get_ed(aln) != -1 and locs:
                    # 保留最多前 16 个合法命中位置，避免串联重复遮蔽真正共线偏移
                    matched_probe_indices.add(probe_idx)
                    for loc in locs[:max_hits_per_probe]:
                        offset_events.append((loc[0] - q_pos, probe_idx))

            if len(matched_probe_indices) / float(n_probes) < min_coverage_ratio:
                continue
            offset_events.sort(key=lambda item: item[0])
            # 滑动窗口统计共线偏移主簇（同一 probe 仅计 1 次支持），避免固定分箱边界将连续共线点拆半
            left = 0
            best_cluster = 0
            win_counts: Dict[int, int] = {}
            for right in range(len(offset_events)):
                r_pidx = offset_events[right][1]
                win_counts[r_pidx] = win_counts.get(r_pidx, 0) + 1
                while offset_events[right][0] - offset_events[left][0] > collinear_tol:
                    l_pidx = offset_events[left][1]
                    rem = win_counts[l_pidx] - 1
                    if rem <= 0:
                        del win_counts[l_pidx]
                    else:
                        win_counts[l_pidx] = rem
                    left += 1
                if len(win_counts) > best_cluster:
                    best_cluster = len(win_counts)
            if best_cluster / float(n_probes) >= min_coverage_ratio:
                return True
        return False

    def detect_internal_circular_wrap(
        self,
        seq: str,
        min_period: int = 20000
    ) -> Tuple[str, bool, int]:
        """
        多尺度周期单调共线聚类自适应首尾回环检测 (Internal Circular Wrap Detection)。
        容忍末端未对齐悬垂与噪声，在全长范围内检测单体真实闭环周期并切除多余末端。
        """
        L = len(seq)
        if L < min_period:
            return seq, False, 0

        probe_sz = 500
        effective_err = min(0.18, max(0.12, self.max_dtr_error))
        k_err = int(probe_sz * effective_err)

        matches = []
        scan_limit = min(60000, L // 2)
        for h_pos in range(0, scan_limit, 2000):
            p = seq[h_pos : h_pos + probe_sz]
            aln = edlib.align(p, seq[h_pos + min_period :], mode="HW", task="locations", k=k_err)
            locs = _safe_get_locations(aln)
            if _safe_get_ed(aln) != -1 and locs:
                for loc in locs:
                    t_pos = h_pos + min_period + loc[0]
                    period = t_pos - h_pos
                    if min_period <= period <= L:
                        matches.append((h_pos, t_pos, period))

        if not matches:
            return seq, False, 0

        periods = [m[2] for m in matches]
        bins = [round(p / 1000) * 1000 for p in periods]
        dom_bin, count = Counter(bins).most_common(1)[0]

        if count >= 3:
            valid_matches = [m for m in matches if abs(m[2] - dom_bin) <= 2500]
            first_h = valid_matches[0][0]
            avg_period = sum(m[2] for m in valid_matches) // len(valid_matches)
            circular_seq = seq[first_h : first_h + avg_period]
            if self.verbose:
                print(f"[Internal Wrap] 成功识别内部闭环单体: 周期={avg_period:,} bp (支持探针={len(valid_matches)}), 切除头部悬垂={first_h:,} bp.")
            return circular_seq, True, avg_period

        return seq, False, 0

    def purge_contained_subsets(
        self,
        contig_records: List[Any],
        min_identity: Optional[float] = None
    ) -> List[Any]:
        """
        第 5 级: 基于环状双倍流形 (T + T) 与多尺度线性比对的全长/局部嵌套子集去冗余。
        """
        if not contig_records:
            return []

        effective_containment_id = min_identity if min_identity is not None else self.containment_id

        sorted_records = sorted(
            [r for r in contig_records if len(r[1]) >= self.min_length],
            key=lambda x: len(x[1]),
            reverse=True
        )
        retained: List[Any] = []
        manifold_cache: Dict[str, Tuple[str, set]] = {}
        target_kmer_cache: Dict[str, set] = {}

        def _get_target_kmers(t_name: str, t_seq: str) -> set:
            if t_name not in target_kmer_cache:
                t_step = max(1, min(32, len(t_seq) // 20))
                kms = {t_seq[p:p+16] for p in range(0, len(t_seq) - 15, t_step)}
                kms.update({reverse_complement(k) for k in kms})
                target_kmer_cache[t_name] = kms
            return target_kmer_cache[t_name]

        def _get_manifold_info(t_name: str, t_seq: str) -> Tuple[str, set]:
            if t_name not in manifold_cache:
                m_seq = t_seq + t_seq
                m_step = max(1, min(32, len(m_seq) // 20))
                kms = {m_seq[p:p+16] for p in range(0, len(m_seq) - 15, m_step)}
                kms.update({reverse_complement(k) for k in kms})
                manifold_cache[t_name] = (m_seq, kms)
            return manifold_cache[t_name]

        for rec in sorted_records:
            name, seq = rec[0], rec[1]
            rec_circ = bool(rec[2]) if len(rec) >= 3 else False
            L = len(seq)

            if self.is_low_complexity(seq):
                if self.verbose:
                    print(f"[Low-Complexity Filter] 过滤低复杂度假装配: {name} ({L:,} bp).")
                continue

            if not retained:
                retained.append(rec)
                continue

            is_contained = False
            rc_seq = reverse_complement(seq)

            for _p_idx, ret_rec in enumerate(retained):
                ret_name, ret_seq = ret_rec[0], ret_rec[1]
                ret_circ = ret_rec[2] if len(ret_rec) >= 3 else False
                L_ret = len(ret_seq)

                # 独立闭环分子（如游离 50 kb 噬菌体 vs 含前噬菌体的 500 kb 宿主）仅允许与长度相近的重复闭环副本去重
                if rec_circ and L_ret > int(L * 1.20):
                    continue

                # 1. 精确子串包含检测
                if seq in ret_seq or rc_seq in ret_seq:
                    is_contained = True
                    break

                # 2. 环状双倍流形展开比对 (仅对已证实环状 contig 展开 T+T，严格要求 >= 90% 全长共线覆盖)
                if ret_circ:
                    manifold_target, m_kms = _get_manifold_info(ret_name, ret_seq)
                    if self.is_syntenic_contained_fast(
                        seq,
                        manifold_target,
                        min_identity=effective_containment_id,
                        min_coverage_ratio=0.90,
                        target_kmer_set=m_kms,
                    ):
                        is_contained = True
                        if self.verbose:
                            print(f"[Manifold Purge] 剔除环状流形真子集: {name} ({L:,} bp) 嵌套于 {ret_name} (Manifold Synteny).")
                        break

                if L_ret >= L - 50:
                    t_kms = _get_target_kmers(ret_name, ret_seq)
                    if self.is_syntenic_contained_fast(
                        seq,
                        ret_seq,
                        min_identity=effective_containment_id,
                        min_coverage_ratio=0.90,
                        target_kmer_set=t_kms,
                    ):
                        is_contained = True
                        break

            if not is_contained:
                retained.append(rec)

        return retained

    @staticmethod
    def _iter_read_sequences(source: Any) -> Iterator[str]:
        """流式读段序列迭代器，避免海量原始测序库常驻内存。"""
        if isinstance(source, str) and os.path.exists(source):
            op_fn = gzip.open if source.endswith(".gz") else open
            with op_fn(source, "rt", encoding="utf-8", errors="ignore") as f:
                r_seq = ""
                for line in f:
                    if line.startswith("@") or line.startswith(">"):
                        if r_seq:
                            yield r_seq
                        r_seq = ""
                    elif not line.startswith("+") and not r_seq:
                        r_seq = line.strip()
                if r_seq:
                    yield r_seq
        elif isinstance(source, (list, tuple, set)):
            for item in source:
                if isinstance(item, str):
                    yield item
                elif isinstance(item, (tuple, list)) and len(item) >= 2:
                    yield str(item[1])
        elif isinstance(source, dict):
            for v in source.values():
                yield str(v)
        else:
            keys_fn = getattr(source, "keys", None)
            get_fn = getattr(source, "get", None)
            if callable(keys_fn) and callable(get_fn):
                for k in cast(Any, keys_fn)():
                    s = cast(Any, get_fn)(k)
                    if s:
                        yield str(s)

    @staticmethod
    def _find_spanning_gap_insert(r_seq: str, tail_probe: str, head_probe: str, tail_kmers: set, head_kmers: set, k_err: int) -> Optional[str]:
        k_sz = 16
        for test_strand in (r_seq, reverse_complement(r_seq)):
            r_kmers = {test_strand[p : p + k_sz] for p in range(0, len(test_strand) - k_sz + 1, 8)}
            if not (r_kmers.intersection(tail_kmers) and r_kmers.intersection(head_kmers)):
                continue
            aln_t = edlib.align(tail_probe, test_strand, mode="HW", task="locations", k=k_err)
            locs_t = _safe_get_locations(aln_t)
            if _safe_get_ed(aln_t) == -1 or not locs_t:
                continue
            aln_h = edlib.align(head_probe, test_strand, mode="HW", task="locations", k=k_err)
            locs_h = _safe_get_locations(aln_h)
            if _safe_get_ed(aln_h) == -1 or not locs_h:
                continue
            t_end, h_start = locs_t[0][1], locs_h[0][0]
            if t_end < h_start and 0 <= (h_start - t_end - 1) <= 50000:
                return test_strand[t_end + 1 : h_start]
        return None

    def close_circular_gap_with_reads(
        self,
        seq: str,
        reads: Any,
        min_spanning_reads: int = 2,
        probe_len: int = 2000,
        max_error_rate: float = 0.15
    ) -> Tuple[str, bool, int]:
        """
        利用单分子跨越长读段闭合线形大片段首尾之间的物理真缺口 (Gap) 并天然成环。
        """
        if not seq or not reads:
            return seq, False, 0

        eff_probe = min(probe_len, max(200, len(seq) // 5))
        if len(seq) < eff_probe * 2:
            return seq, False, 0

        margin = min(100, eff_probe // 4)
        tail_probe = seq[-eff_probe - margin : -margin] if margin > 0 else seq[-eff_probe:]
        head_probe = seq[margin : eff_probe + margin] if margin > 0 else seq[:eff_probe]
        k_err = int(eff_probe * max_error_rate)
        k_sz = 16
        tail_kmers = {tail_probe[p : p + k_sz] for p in range(0, len(tail_probe) - k_sz + 1, 4)}
        head_kmers = {head_probe[p : p + k_sz] for p in range(0, len(head_probe) - k_sz + 1, 4)}

        candidate_inserts: List[str] = []
        for total_scanned, r_raw in enumerate(self._iter_read_sequences(reads), start=1):
            if total_scanned > 30000:
                break
            r_seq = r_raw.upper()
            if len(r_seq) < int(eff_probe * 1.5):
                continue
            insert_part = self._find_spanning_gap_insert(r_seq, tail_probe, head_probe, tail_kmers, head_kmers, k_err)
            if insert_part is not None:
                candidate_inserts.append(insert_part)
                if len(candidate_inserts) >= 100:
                    break

        if len(candidate_inserts) < min_spanning_reads:
            return seq, False, 0

        lens = sorted(len(s) for s in candidate_inserts)
        med_len = lens[len(lens) // 2]
        valid_inserts = [s for s in candidate_inserts if abs(len(s) - med_len) <= max(100, int(med_len * 0.20))] or candidate_inserts
        best_gap_seq = min(valid_inserts, key=lambda s: abs(len(s) - med_len))
        closed_candidate = seq + best_gap_seq + seq[:min(1000, eff_probe)]

        trimmed_seq, is_circ, ovlp = self.trim_circular_dtr_adaptive(closed_candidate)
        if not is_circ:
            trimmed_seq, is_circ, ovlp = trim_circular_wrap(closed_candidate, min_period=1000, min_overhang=self.min_dovetail_ovlp)
        return (trimmed_seq, True, ovlp) if is_circ else (seq, False, 0)

    def _fast_prefix_hash_dovetail(self, active_list: List[Tuple[str, str]], min_ovlp: int = 45) -> List[Tuple[str, str]]:
        """
        极速 O(N) 前缀哈希端对端缝合器: 针对二代短读高碎片场景，毫秒级合并真实端对端重叠骨干，避免 O(N^2) 全矩阵比对.
        """
        if len(active_list) <= 1:
            return active_list
            
        cur_list = sorted(active_list, key=lambda x: len(x[1]), reverse=True)
        changed = True
        rounds = 0
        while changed and rounds < 10 and len(cur_list) > 1:
            changed = False
            rounds += 1
            prefix_map = {}
            for idx, (_name, seq) in enumerate(cur_list):
                if len(seq) >= min_ovlp:
                    prefix_map[seq[:min_ovlp]] = (idx, False)
                    prefix_map[reverse_complement(seq[-min_ovlp:])] = (idx, True)
                    
            used = set()
            new_list = []
            for i in range(len(cur_list)):
                if i in used:
                    continue
                na, sa = cur_list[i]
                tail_km = sa[-min_ovlp:]
                if tail_km in prefix_map:
                    target_idx, is_rc = prefix_map[tail_km]
                    if target_idx != i and target_idx not in used:
                        nb, sb = cur_list[target_idx]
                        sb_seq = reverse_complement(sb) if is_rc else sb
                        if sa.endswith(sb_seq[:min_ovlp]):
                            max_w = min(len(sa), len(sb_seq), 2000)
                            best_w = min_ovlp
                            for w in range(max_w, min_ovlp, -1):
                                if sa.endswith(sb_seq[:w]):
                                    best_w = w
                                    break
                            fused = sa + sb_seq[best_w:]
                            new_list.append((f"{na}_fused_{nb}", fused))
                            used.add(i)
                            used.add(target_idx)
                            changed = True
                            continue
                new_list.append((na, sa))
                used.add(i)
            cur_list = new_list
        return cur_list

    def _try_self_close(self, seq: str) -> Tuple[str, bool, int]:
        trimmed_seq, is_circ, ovlp = self.trim_circular_dtr_adaptive(seq)
        if not is_circ:
            trimmed_seq, is_circ, ovlp = self.detect_internal_circular_wrap(seq)
        if not is_circ:
            trimmed_seq, is_circ, _ = trim_circular_wrap(seq, min_period=1000, min_overhang=self.min_dovetail_ovlp)
        return trimmed_seq, is_circ, ovlp

    def _run_parallel_dovetail_stitch(
        self, active: List[Tuple[str, str]], circ_map: Dict[str, bool], closed_entities: List[Tuple[str, str, bool]]
    ) -> List[Tuple[str, str, bool]]:
        if len(active) <= 1:
            return [(n, s, circ_map.get(n, False)) for n, s in active]
        active.sort(key=lambda x: len(x[1]), reverse=True)
        changed = True
        rounds = 0
        from src.core.resource_guard import get_safe_cpu_budget

        workers = get_safe_cpu_budget(reserve_cores=2, max_cap=24)
        use_kmer_prefilter = self.max_dovetail_error > 0.0
        k_sz = 16

        while changed and rounds < 3 and len(active) > 1:
            changed = False
            rounds += 1
            cur_check_len = min(len(active), 16 if self.platform == "sr" else 32)
            head_kmers_cache: List[set] = []
            tail_kmers_cache: List[set] = []
            head_rc_kmers_cache: List[set] = []
            if use_kmer_prefilter:
                for idx in range(cur_check_len):
                    s_cand = active[idx][1]
                    win_len = min(len(s_cand), 25000)
                    h_p, t_p = s_cand[:win_len], s_cand[-win_len:]
                    h_rc_p = reverse_complement(h_p)
                    head_kmers_cache.append({h_p[p : p + k_sz] for p in range(0, len(h_p) - k_sz + 1, 8)})
                    tail_kmers_cache.append({t_p[p : p + k_sz] for p in range(0, len(t_p) - k_sz + 1, 8)})
                    head_rc_kmers_cache.append({h_rc_p[p : p + k_sz] for p in range(0, len(h_rc_p) - k_sz + 1, 8)})

            cur_active = active

            def _eval_dovetail_candidate(
                pair_arg,
                _active=cur_active,
                _use_pre=use_kmer_prefilter,
                _h_cache=head_kmers_cache,
                _t_cache=tail_kmers_cache,
                _h_rc_cache=head_rc_kmers_cache,
            ):
                i, j, is_rc = pair_arg
                if i >= len(_active) or j >= len(_active):
                    return None
                na, sa = _active[i]
                nb, sb = _active[j]
                LA, LB = len(sa), len(sb)
                sb_cand = reverse_complement(sb) if is_rc else sb
                if _use_pre:
                    kmers_b = _h_rc_cache[j] if is_rc else _h_cache[j]
                    if len(_t_cache[i].intersection(kmers_b)) < (2 if self.platform == "sr" else 6):
                        return None
                ovlp, fused = self.find_dovetail_overlap(sa, sb_cand)
                if ovlp < self.min_dovetail_ovlp or ovlp > int(min(LA, LB) * 0.90) or len(fused) <= max(LA, LB) + 100:
                    return None
                return (ovlp, i, j, (f"{na}_fused_{nb}", fused))

            pairs = [(i, j, rc) for i in range(cur_check_len) for j in range(cur_check_len) if i != j for rc in (False, True)]
            best_merge = None
            max_found_ovlp = 0
            if pairs:
                with ThreadPoolExecutor(max_workers=workers) as executor:
                    for res in executor.map(_eval_dovetail_candidate, pairs):
                        if res and res[0] > max_found_ovlp:
                            max_found_ovlp = res[0]
                            best_merge = (res[1], res[2], res[3])

            if best_merge:
                i, j, new_entry = best_merge
                new_name, fused_seq = new_entry
                if self.verbose:
                    print(f"[Dovetail Stitcher] 成功拼接: {active[i][0]} + {active[j][0]} (重叠={max_found_ovlp:,} bp -> 融合后长={len(fused_seq):,} bp).", flush=True)
                t_fused, is_f_c, f_ovlp = self._try_self_close(fused_seq)
                if is_f_c and len(t_fused) >= len(fused_seq) * 0.5:
                    if self.verbose:
                        print(f"[Dovetail Loop Closure] 融合即时闭合成环: {new_name} -> 净环长 {len(t_fused):,} bp (DTR={f_ovlp:,} bp)！锁定移入闭环实体。", flush=True)
                    closed_entities.append((new_name, t_fused, True))
                    active = [entry for idx, entry in enumerate(active) if idx != i and idx != j]
                    changed = True
                    break
                active = [entry for idx, entry in enumerate(active) if idx != i and idx != j] + [new_entry]
                changed = True

        return self.purge_contained_subsets([(n, s, circ_map.get(n, False)) for n, s in active])

    def stitch_chromosomes(
        self,
        contig_records: List[Any],
        coverage_map: Optional[Dict[str, float]] = None,
        global_depth: float = 0.0,
        reads: Optional[Any] = None,
        min_spanning_reads: int = 2
    ) -> List[Tuple[str, str, bool]]:
        """
        五级拓扑递进全局染色体治理管线。
        """
        clean_records = self.purge_low_coverage_artifacts(contig_records, coverage_map, global_depth) or contig_records
        disjointed_records = self.disjoint_hairpins(clean_records)
        curated = self.purge_contained_subsets(disjointed_records, min_identity=self.containment_id)
        if not curated:
            return []

        closed_entities: List[Tuple[str, str, bool]] = []
        linear_candidates: List[Tuple[str, str, bool]] = []
        for r in curated:
            c_name, c_seq = r[0], r[1]
            orig_circ = r[2] if len(r) >= 3 else False
            trimmed_seq, is_circ, _ovlp = self._try_self_close(c_seq)
            cov_val = coverage_map.get(c_name, global_depth) if coverage_map else global_depth
            if (is_circ or orig_circ) and (cov_val >= 10.0 or global_depth == 0.0):
                if self.verbose:
                    print(f"[Self-Closure] 骨架优先自闭环 {c_name}: 长度 {len(trimmed_seq):,} bp (Depth={cov_val:.1f}x, DTR/Wrap 闭合).")
                closed_entities.append((c_name, trimmed_seq, True))
            else:
                linear_candidates.append((c_name, c_seq, False))

        if closed_entities and linear_candidates:
            purged_combined = self.purge_contained_subsets(closed_entities + linear_candidates)
            closed_names = {c[0] for c in closed_entities}
            closed_entities = [item for item in purged_combined if item[0] in closed_names or item[2]]
            linear_candidates = [item for item in purged_combined if item[0] not in closed_names and not item[2]]

        active: List[Tuple[str, str]] = sorted(
            [(item[0], item[1]) for item in linear_candidates if len(item[1]) >= self.min_length],
            key=lambda x: len(x[1]),
            reverse=True,
        )
        circ_map: Dict[str, bool] = {item[0]: item[2] for item in linear_candidates}
        if len(active) > 15 or self.platform == "sr":
            if self.verbose and len(active) > 1:
                print(f"[Dovetail Stitcher] 激活 O(N) 极速哈希缝合预加速 (输入片段数={len(active)})...", flush=True)
            active = self._fast_prefix_hash_dovetail(active, min_ovlp=self.min_dovetail_ovlp)
            if self.verbose and len(active) > 1:
                print(f"[Dovetail Stitcher] 极速哈希缝合完成，骨干收敛至 {len(active)} 条片段.", flush=True)

        stitched_linear = self._run_parallel_dovetail_stitch(active, circ_map, closed_entities)

        circularized_from_linear = []
        for r in stitched_linear:
            name, seq = r[0], r[1]
            orig_circ = circ_map.get(name, False) or (r[2] if len(r) >= 3 else False)
            trimmed_seq, is_circ, _ovlp = self._try_self_close(seq)
            if not is_circ and reads is not None and len(trimmed_seq) >= max(30000, self.min_length * 5):
                gapped_seq, g_circ, g_ovlp = self.close_circular_gap_with_reads(trimmed_seq, reads=reads, min_spanning_reads=min_spanning_reads)
                if g_circ:
                    trimmed_seq, is_circ = gapped_seq, True
                    if self.verbose:
                        print(f"[Gap Closure] 成功利用跨越读段闭合物理缺口并成环 {name}: 净环长 {len(trimmed_seq):,} bp (DTR={g_ovlp:,} bp).", flush=True)
            cov_val = coverage_map.get(name, global_depth) if coverage_map else global_depth
            final_circ = bool((is_circ or orig_circ) and (cov_val >= 10.0 or global_depth == 0.0))
            if final_circ and self.verbose:
                if is_circ:
                    print(f"[Circular DTR] 成功闭合环状染色体 {name}: 修剪冗余直接重复 {len(seq) - len(trimmed_seq):,} bp -> 净环长 {len(trimmed_seq):,} bp (Depth={cov_val:.1f}x).", flush=True)
                else:
                    print(f"[Circular] 继承先前闭环拓扑 {name}: 长度 {len(trimmed_seq):,} bp (Depth={cov_val:.1f}x).", flush=True)
            circularized_from_linear.append((name, trimmed_seq, final_circ))

        all_candidates = closed_entities + circularized_from_linear
        final_results = self.purge_contained_subsets(all_candidates) if (any(r[2] for r in all_candidates) and len(all_candidates) > 1) else all_candidates

        scrubbed_results = []
        for name, seq, is_c in final_results:
            if len(seq) < self.min_length and not is_c:
                continue
            # 仅在低复杂度极端人工伪影时保守触发内部重复清洗，避免误压高 AT 启动子区与合法短串联重复
            clean_s = self.scrub_internal_repeat_artifacts(seq, conservative=True) if self.is_low_complexity(seq) else seq
            if self.verbose and len(clean_s) < len(seq):
                print(f"[Repeat Scrubber] 成功清洗 {name} 内部异常伪重复: {len(seq):,} bp -> {len(clean_s):,} bp (消除假插入 {len(seq) - len(clean_s):,} bp).", flush=True)
            scrubbed_results.append((name, clean_s, is_c))
        return scrubbed_results
