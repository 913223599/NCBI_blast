# -*- coding: utf-8 -*-
# NGCS Spectral Module: Fast Bidirectional Hybrid Spectral-Graph Backbone Solver

import logging
from collections import Counter
import numpy as np
from src.assembly.ngcs.utils.edlib_compat import edlib

logger = logging.getLogger("Assembly.NGCS.Backbone")

def reverse_complement(seq):
    trans = str.maketrans("ACGTNacgtn", "TGCANtgcan")
    return seq.translate(trans)[::-1]

def _safe_get_locations(aln_res):
    if not isinstance(aln_res, dict):
        return []
    locs = aln_res.get("locations")
    if not locs or not isinstance(locs, list):
        return []
    res = []
    for item in locs:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            try:
                res.append((int(item[0]), int(item[1])))
            except (ValueError, TypeError):
                continue
    return res

def _match_head_anchor(tail_buf, oriented, min_ovlp, max_error, is_rc):
    """主锚点: 在 tail_buf 后缀中定位 candidate 5' 头部探针并全长校验重叠。"""
    L_t = len(tail_buf)
    L_c = len(oriented)
    search_w = min(L_t, max(L_c + 200, 8000))
    tail_win = tail_buf[-search_w:]
    tail_win_offset = L_t - search_w
    best_match = None

    for p_sz in [2000, 1000, 500, 250, 120, 60]:
        if L_t < p_sz or L_c < p_sz:
            continue
        k_probe = max(1, int(p_sz * max_error))
        aln = edlib.align(oriented[:p_sz], tail_win, mode="HW", task="locations", k=k_probe)
        locs = _safe_get_locations(aln)
        if not (isinstance(aln, dict) and aln.get("editDistance", -1) != -1 and locs):
            continue
        best_local = None
        for st_w, _en_w in locs:
            ovlp_start = tail_win_offset + st_w
            approx_ovlp = L_t - ovlp_start
            if approx_ovlp < min_ovlp or approx_ovlp > L_c + max(64, int(L_c * 0.10)):
                continue
            t_seg = tail_buf[ovlp_start:]
            c_seg_len = min(L_c, approx_ovlp + max(64, int(approx_ovlp * 0.10)))
            k_full = max(1, int(len(t_seg) * max_error))
            aln_full = edlib.align(t_seg, oriented[:c_seg_len], mode="SHW", task="locations", k=k_full)
            ed_f = aln_full.get("editDistance", -1) if isinstance(aln_full, dict) else -1
            locs_f = _safe_get_locations(aln_full)
            if isinstance(ed_f, int) and ed_f != -1 and locs_f:
                ovlp_eff = len(t_seg)
                err_rate = float(ed_f) / float(max(1, ovlp_eff))
                if ovlp_eff >= min_ovlp and err_rate <= max_error:
                    score = (err_rate, -ovlp_eff)
                    if best_local is None or score < (best_local[0], best_local[1]):
                        best_local = (err_rate, -ovlp_eff, ovlp_eff, locs_f[0][1] + 1)
        if best_local is not None:
            err_rate, _, ovlp_eff, c_end = best_local
            ext = oriented[c_end:]
            if len(ext) >= 20:
                best_match = ("EXTEND", is_rc, ext, ovlp_eff, err_rate)
            break
    return best_match


def _match_tail_anchor(tail_buf, oriented, min_ovlp, max_error, is_rc, max_lead_trim):
    """副锚点: 容忍 candidate 5' 端 <= 300 bp 的未对齐前缀噪声。"""
    L_t = len(tail_buf)
    L_c = len(oriented)
    best_match = None

    for p_sz in [1000, 500, 250, 120]:
        if L_t < p_sz or L_c < p_sz:
            continue
        cand_win = oriented[:min(L_c, max(p_sz * 4, 8000))]
        k_probe = max(1, int(p_sz * max_error))
        aln = edlib.align(tail_buf[-p_sz:], cand_win, mode="HW", task="locations", k=k_probe)
        locs = _safe_get_locations(aln)
        if not (isinstance(aln, dict) and aln.get("editDistance", -1) != -1 and locs):
            continue
        for st_c, en_c in locs:
            ovlp_est = en_c + 1
            if ovlp_est < min_ovlp or ovlp_est > L_t + 300 or en_c + 1 >= L_c:
                continue
            if st_c - max(0, min(st_c, max_lead_trim)) > max_lead_trim:
                continue
            c_sub = oriented[0:en_c + 1]
            t_sub_len = min(L_t, len(c_sub) + max(64, int(len(c_sub) * 0.10)))
            t_sub = tail_buf[-t_sub_len:]
            k_full = max(1, int(len(c_sub) * max_error))
            aln_f = edlib.align(c_sub, t_sub, mode="HW", task="locations", k=k_full)
            ed_f = aln_f.get("editDistance", -1) if isinstance(aln_f, dict) else -1
            locs_f = _safe_get_locations(aln_f)
            if not (isinstance(ed_f, int) and ed_f != -1 and locs_f):
                continue
            if len(t_sub) - (locs_f[0][1] + 1) > 60:
                continue
            ovlp_eff = len(c_sub)
            err_rate = float(ed_f) / float(max(1, ovlp_eff))
            ext = oriented[en_c + 1:]
            if ovlp_eff >= min_ovlp and err_rate <= max_error and len(ext) >= 20:
                cand = ("EXTEND", is_rc, ext, ovlp_eff, err_rate)
                if best_match is None or (cand[4], -cand[3]) < (best_match[4], -best_match[3]):
                    best_match = cand
        if best_match is not None:
            break
    return best_match


def check_overlap_fast(tail_buf, cand_seq, min_ovlp=80, max_error=0.22):
    """
    Ultra-Fast & High-Fidelity Dovetail Extension & Containment Checker.
    Two-Stage Mechanism: Reverse Head-Anchor (oriented[:p_sz] in tail_buf) + Full-Overlap Verification.
    Accurately detects both short (80-300 bp) and long (4500-6000+ bp) noisy overlaps.
    Returns (action, is_rc, ext_seq, ovlp_len, error_rate).
    """
    L_t = len(tail_buf)
    L_c = len(cand_seq)
    if L_t < min_ovlp or L_c < min_ovlp:
        return "NONE", False, "", 0, 1.0

    best_match = ("NONE", False, "", 0, 1.0)
    max_lead_trim = min(300, max(0, L_c - min_ovlp))

    for is_rc in [False, True]:
        oriented = reverse_complement(cand_seq) if is_rc else cand_seq

        cand_head = _match_head_anchor(tail_buf, oriented, min_ovlp, max_error, is_rc)
        if cand_head is not None and (cand_head[4], -cand_head[3]) < (best_match[4], -best_match[3]):
            best_match = cand_head
            if best_match[4] <= 0.03 and best_match[3] >= 500:
                return best_match

        if best_match[0] != "EXTEND" and max_lead_trim > 0:
            cand_tail = _match_tail_anchor(tail_buf, oriented, min_ovlp, max_error, is_rc, max_lead_trim)
            if cand_tail is not None and (cand_tail[4], -cand_tail[3]) < (best_match[4], -best_match[3]):
                best_match = cand_tail

        if L_c <= L_t - 50 and best_match[0] != "EXTEND":
            target_cont = tail_buf[-min(L_t, 30000):]
            aln_cont = edlib.align(oriented, target_cont, mode="HW", task="locations", k=int(L_c * max_error))
            locs_c = _safe_get_locations(aln_cont)
            ed_cont = aln_cont.get("editDistance") if isinstance(aln_cont, dict) else -1
            if isinstance(ed_cont, int) and ed_cont != -1 and locs_c:
                cont_err = float(ed_cont) / float(max(1, L_c))
                if cont_err < best_match[4]:
                    best_match = ("CONTAINED", is_rc, "", L_c, cont_err)

    return best_match if best_match[0] != "NONE" else ("NONE", False, "", 0, 1.0)

def check_overlap_or_containment(contig_seq, cand_seq, min_ovlp=80, max_error=0.25):
    """Legacy API compatibility wrapper."""
    tail = contig_seq[-min(len(contig_seq), 4000):]
    res = check_overlap_fast(tail, cand_seq, min_ovlp=min_ovlp, max_error=max_error)
    return res[0], res[1], res[2], res[3]

def find_suffix_prefix_overlap(contig_seq, cand_seq, min_ovlp=80, max_error=0.25):
    """Legacy API compatibility wrapper."""
    action, is_rc, ext, ovlp = check_overlap_or_containment(contig_seq, cand_seq, min_ovlp=min_ovlp, max_error=max_error)
    if action == "EXTEND":
        return True, ext, ovlp
    return False, "", 0

def _nw_err_within(seq_a, seq_b, max_err):
    if not seq_a or not seq_b:
        return False
    aln = edlib.align(seq_a, seq_b, mode="NW", task="distance")
    if not isinstance(aln, dict):
        return False
    ed = aln.get("editDistance", -1)
    return isinstance(ed, int) and ed != -1 and (ed / max(1, len(seq_a))) <= max_err


def _detect_overhang_period_fast(seq, min_period, max_period):
    L = len(seq)
    k_anchor = 32
    max_ovlp = min(int(L * 0.30), 10000)
    if max_ovlp < 30 or L - max_ovlp < min_period:
        return 0
    probe_start = L - max_ovlp
    probe = seq[probe_start : probe_start + k_anchor]
    pos = seq.find(probe, 0, max_ovlp)
    while pos != -1:
        cand_p = probe_start - pos
        ovlp_sz = L - cand_p
        if min_period <= cand_p <= max_period and ovlp_sz >= 30 and cand_p >= 0.70 * L:
            if _nw_err_within(seq[cand_p:], seq[:ovlp_sz], 0.15):
                return cand_p
        pos = seq.find(probe, pos + 1, max_ovlp)
    return 0


def _detect_concatemer_period_fast(seq, min_period, max_period):
    L = len(seq)
    for divisor in (2, 3):
        cand_p = L // divisor
        if min_period <= cand_p <= max_period and 0.04 * L <= cand_p <= 0.85 * L and L >= 1.4 * cand_p:
            check_w = min(1500, cand_p // 2)
            if check_w >= 100 and _nw_err_within(seq[:check_w], seq[cand_p : cand_p + check_w], 0.12):
                if _nw_err_within(seq[:cand_p], seq[cand_p : 2 * cand_p], 0.15):
                    return cand_p
    return 0


def _detect_period_sparse_spectrum(seq, min_period, max_period):
    L = len(seq)
    k = 13
    step = max(2, L // 20000)
    bin_sz = max(50, step * 2)
    last_pos = {}
    bin_counts = Counter()
    diff_records = {}

    for i in range(0, L - k + 1, step):
        km = seq[i : i + k]
        prev = last_pos.get(km)
        if prev is not None:
            diff = i - prev
            if min_period <= diff <= max_period:
                b = round(diff / float(bin_sz)) * bin_sz
                bin_counts[b] += 1
                diff_list = diff_records.get(b)
                if diff_list is None:
                    diff_records[b] = [diff]
                elif len(diff_list) < 40:
                    diff_list.append(diff)
        last_pos[km] = i

    if not bin_counts:
        return 0

    min_cnt_concatemer = max(3, int(10 * (2.0 / step)))
    min_cnt_overhang = max(4, int(15 * (2.0 / step)))

    concatemer_bins = sorted(
        b for b, cnt in bin_counts.items()
        if cnt >= min_cnt_concatemer and 0.04 * L <= b <= 0.85 * L and L >= 1.4 * b
    )
    if concatemer_bins:
        best_bin = concatemer_bins[0]
        matched = diff_records.get(best_bin, [])
        cand_p = int(np.median(matched)) if matched else best_bin
        check_sz = min(1000, cand_p, L - cand_p)
        if check_sz < 100 or _nw_err_within(seq[:check_sz], seq[cand_p : cand_p + check_sz], 0.18):
            return cand_p

    overhang_bins = sorted(
        b for b, cnt in bin_counts.items()
        if cnt >= min_cnt_overhang and b >= 0.70 * L and L >= b + 30
    )
    for cand_bin in overhang_bins:
        matched = diff_records.get(cand_bin, [])
        med_p = int(np.median(matched)) if matched else cand_bin
        ovlp_sz = L - med_p
        if ovlp_sz < 30:
            continue
        if _nw_err_within(seq[med_p:], seq[:ovlp_sz], 0.15):
            return med_p
    return 0


def find_fundamental_monomer_period(seq, min_period=1000, max_period=10000000):
    """
    超低内存、极致性能的 K-mer 频谱基元单体周期探测器。
    严格满足物理法则：
    1. 滚环多聚体 (Rolling Concatemers): L >= 1.4 * P 且 0.04 * L <= P <= 0.85 * L
    2. 环状头尾悬臂 (Circular Overhangs): P >= 0.70 * L 且 L >= P + 30，且 NW 前缀比对通过
    """
    if len(seq) < 3000:
        return 0
    fast_ov = _detect_overhang_period_fast(seq, min_period, max_period)
    if fast_ov > 0:
        return fast_ov
    fast_cat = _detect_concatemer_period_fast(seq, min_period, max_period)
    if fast_cat > 0:
        return fast_cat
    return _detect_period_sparse_spectrum(seq, min_period, max_period)

def trim_circular_overhang(contig_seq, min_period=1000, max_period=10000000):
    p = find_fundamental_monomer_period(contig_seq, min_period=min_period, max_period=max_period)
    if p > 0:
        return contig_seq[:p], True
    try:
        from src.assembly.ngcs.spectral.circular_trimmer import trim_circular_wrap
        trimmed, is_circ, _ = trim_circular_wrap(contig_seq, min_period=min_period)
        if is_circ:
            return trimmed, True
    except Exception as exc:
        logger.debug("trim_circular_wrap 回退失败: %s", exc)
    return contig_seq, False


def _pick_extension_candidate(
    buf, cur_node, cur_pos, subG, ordered_reads, read_pos_map, unvisited,
    read_cache, is_circular_prior, direction, k_lookahead, absorbed_reads,
    allow_opposite_lookahead=False,
):
    """按图邻居择优、谱相位前瞻窗口兜底的顺序选择最佳延伸候选读段。"""
    n_tot = len(ordered_reads)
    if subG is not None and subG.has_node(cur_node):
        nbrs = [n for n in subG.neighbors(cur_node) if n in unvisited]
        nbrs.sort(key=lambda n: (subG[cur_node][n].get("weight", 1), n), reverse=True)
        best_nbr = None
        for cand_r in nbrs[:40]:
            cand_seq = read_cache.get(cand_r)
            if not cand_seq:
                continue
            action, _is_rc, ext, ovlp, err_rate = check_overlap_fast(buf, cand_seq)
            if action == "CONTAINED":
                unvisited.discard(cand_r)
                absorbed_reads.append(cand_r)
            elif action == "EXTEND":
                cand = (err_rate, -ovlp, cand_r, ext, ovlp)
                if best_nbr is None or (cand[0], cand[1]) < (best_nbr[0], best_nbr[1]):
                    best_nbr = cand
                if err_rate <= 0.08 and ovlp >= 500:
                    return (cand_r, ext, ovlp)
        if best_nbr is not None:
            return (best_nbr[2], best_nbr[3], best_nbr[4])

    if n_tot == 0:
        return None
    dirs = (direction, -direction) if allow_opposite_lookahead else (direction,)
    seen_indices = set()
    for d_sign in dirs:
        for offset in range(1, k_lookahead + 1):
            raw_idx = cur_pos + offset if d_sign == 1 else cur_pos - offset
            idx = raw_idx % n_tot if is_circular_prior else raw_idx
            if not (0 <= idx < n_tot) or idx in seen_indices:
                continue
            seen_indices.add(idx)
            cand_r = ordered_reads[idx]
            if cand_r not in unvisited:
                continue
            cand_seq = read_cache.get(cand_r)
            if not cand_seq:
                continue
            action, _is_rc, ext, ovlp, _err_rate = check_overlap_fast(buf, cand_seq)
            if action == "CONTAINED":
                unvisited.discard(cand_r)
                absorbed_reads.append(cand_r)
            elif action == "EXTEND":
                return (cand_r, ext, ovlp)
    return None


def _extend_direction(
    seed_r, init_buf, subG, ordered_reads, read_pos_map, unvisited,
    read_cache, is_circular_prior, direction, k_lookahead, used_in_contig, absorbed_reads,
):
    exts = []
    cur_node = seed_r
    buf = init_buf
    frontier = [seed_r]
    dead_backtrack = set()
    buf_cap = 8000
    while unvisited:
        cur_pos = read_pos_map.get(cur_node, 0)
        best = _pick_extension_candidate(
            buf, cur_node, cur_pos, subG, ordered_reads, read_pos_map, unvisited,
            read_cache, is_circular_prior, direction, k_lookahead, absorbed_reads,
            allow_opposite_lookahead=False,
        )
        # 局部相位反转或末端短读阻断时，先尝试反相位窗口与最近锚点图邻居回溯，避免误早停
        if not best and unvisited:
            best = _pick_extension_candidate(
                buf, cur_node, cur_pos, subG, ordered_reads, read_pos_map, unvisited,
                read_cache, is_circular_prior, direction, k_lookahead, absorbed_reads,
                allow_opposite_lookahead=True,
            )
        if not best and unvisited and subG is not None:
            checked = 0
            for anchor in reversed(frontier):
                if anchor in dead_backtrack or anchor == cur_node:
                    continue
                dead_backtrack.add(anchor)
                checked += 1
                a_pos = read_pos_map.get(anchor, 0)
                best = _pick_extension_candidate(
                    buf, anchor, a_pos, subG, ordered_reads, read_pos_map, unvisited,
                    read_cache, is_circular_prior, direction, 0, absorbed_reads,
                    allow_opposite_lookahead=False,
                )
                if best or checked >= 5:
                    break
        if not best:
            break
        cand_r, ext, _ovlp = best
        exts.append(ext)
        buf = (buf + ext)[-buf_cap:]
        unvisited.discard(cand_r)
        used_in_contig.append(cand_r)
        frontier.append(cand_r)
        cur_node = cand_r
    return exts


def _absorb_contained_reads(contig_seq, unvisited, read_cache, absorbed_reads):
    if not unvisited or len(contig_seq) < 1500:
        return
    contig_rc = reverse_complement(contig_seq)
    L_contig = len(contig_seq)
    for cand_r in list(unvisited):
        cand_seq = read_cache.get(cand_r)
        if not cand_seq or len(cand_seq) > L_contig:
            continue
        p_len = min(400, len(cand_seq))
        p_head = cand_seq[:p_len]
        k_err = int(p_len * 0.20)
        for target in (contig_seq, contig_rc):
            aln = edlib.align(p_head, target, mode="HW", task="locations", k=k_err)
            locs = _safe_get_locations(aln)
            if isinstance(aln, dict) and aln.get("editDistance", -1) != -1 and locs:
                if locs[0][0] + len(cand_seq) <= L_contig + 300:
                    absorbed_reads.append(cand_r)
                    unvisited.discard(cand_r)
                    break


def build_manifold_backbones(node_list, angles_dict, subG, read_store, is_circular_prior=False, min_contig_len=800):
    """
    Bidirectional Hybrid Spectral-Graph Backbone Solver.
    Executes symmetric forward (3') and backward (5') traversal to resolve whole contigs
    even when seed read starts in the middle of a low-depth manifold.
    Returns: List of {"seq": seq, "is_closed": bool, "reads": list_of_reads}
    """
    if not node_list:
        return []

    read_cache = read_store.get_many(node_list)
    ordered_reads = sorted(node_list, key=lambda r: (round(angles_dict.get(r, 0.0), 6), r))
    read_pos_map = {r: i for i, r in enumerate(ordered_reads)}
    unvisited = set(node_list)
    contig_records = []
    k_lookahead = 120

    while unvisited:
        seed_r = max(unvisited, key=lambda r: (len(read_cache.get(r, "")), r))
        seed_seq = read_cache.get(seed_r)
        unvisited.discard(seed_r)
        if not seed_seq:
            continue

        used_in_contig = [seed_r]
        absorbed_reads = []
        is_closed = False

        tail_buf = seed_seq[-8000:] if len(seed_seq) > 8000 else seed_seq
        fwd_exts = _extend_direction(
            seed_r, tail_buf, subG, ordered_reads, read_pos_map, unvisited,
            read_cache, is_circular_prior, 1, k_lookahead, used_in_contig, absorbed_reads,
        )

        head_buf = reverse_complement(seed_seq[:8000] if len(seed_seq) > 8000 else seed_seq)
        bwd_exts = _extend_direction(
            seed_r, head_buf, subG, ordered_reads, read_pos_map, unvisited,
            read_cache, is_circular_prior, -1, k_lookahead, used_in_contig, absorbed_reads,
        )

        prefix_seq = reverse_complement("".join(bwd_exts)) if bwd_exts else ""
        contig_seq = prefix_seq + seed_seq + ("".join(fwd_exts) if fwd_exts else "")

        if len(contig_seq) >= 1500:
            p = find_fundamental_monomer_period(contig_seq, min_period=1000, max_period=5000000)
            if p > 0:
                contig_seq = contig_seq[:p]
                is_closed = True
            else:
                trimmed_seq, trimmed_circ = trim_circular_overhang(contig_seq, min_period=1000)
                if trimmed_circ:
                    contig_seq = trimmed_seq
                    is_closed = True

        _absorb_contained_reads(contig_seq, unvisited, read_cache, absorbed_reads)
        for r in used_in_contig:
            unvisited.discard(r)
        for r in absorbed_reads:
            unvisited.discard(r)

        if unvisited and max(len(read_cache.get(r, "")) for r in unvisited) < min_contig_len // 2:
            absorbed_reads.extend(list(unvisited))
            unvisited.clear()

        if len(contig_seq) >= min_contig_len:
            contig_records.append({
                "seq": contig_seq,
                "is_closed": is_closed,
                "backbone_reads": used_in_contig,
                "absorbed_reads": absorbed_reads,
                "all_reads": sorted(set(used_in_contig + absorbed_reads)),
            })

    if not contig_records and node_list:
        longest_r = max(node_list, key=lambda r: (len(read_cache.get(r, "")), r))
        s_long = read_cache.get(longest_r, "")
        if s_long:
            contig_records.append({
                "seq": s_long,
                "is_closed": False,
                "backbone_reads": [longest_r],
                "absorbed_reads": [r for r in node_list if r != longest_r],
                "all_reads": sorted(node_list),
            })

    return contig_records

def build_manifold_backbone(node_list, angles_dict, subG, read_store, is_circular_prior=False, min_contig_len=800):
    """Backward-compatible single backbone layout API with subG support."""
    records = build_manifold_backbones(node_list, angles_dict, subG, read_store, is_circular_prior=is_circular_prior, min_contig_len=min_contig_len)
    if records:
        rec = max(records, key=lambda x: (len(x['seq']), x['seq'][:50]))
        return rec['seq'], rec['is_closed'], rec['all_reads']
    return "", False, []
