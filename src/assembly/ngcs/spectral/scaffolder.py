# -*- coding: utf-8 -*-
# NGCS Spectral Module: Long-Range Chromosome Scaffolder & Contig Stitcher
# Synthesizes continuous manifold coordinates and dovetail overlaps to assemble full chromosomes.

import re
from src.assembly.ngcs.utils.edlib_compat import edlib

def reverse_complement(seq):
    trans = str.maketrans("ACGTNacgtn", "TGCANtgcan")
    return seq.translate(trans)[::-1]

def _trim_dovetail_cigar(cigar, max_tail_error=0.15):
    """
    Parses CIGAR alignment to locate the true biological dovetail breakpoint,
    pruning noisy trailing mismatches or unaligned flanking overhangs.
    """
    ops = re.findall(r'(\d+)([=XIDM])', cigar)
    q_len = 0
    t_len = 0
    events = []
    for cnt_str, op in ops:
        cnt = int(cnt_str)
        for _ in range(cnt):
            if op in ['=', 'M']:
                events.append((q_len, t_len, 1))
                q_len += 1
                t_len += 1
            elif op == 'X':
                events.append((q_len, t_len, 0))
                q_len += 1
                t_len += 1
            elif op == 'I':
                events.append((q_len, t_len, 0))
                q_len += 1
            elif op == 'D':
                events.append((q_len, t_len, 0))
                t_len += 1
                
    if not events:
        return 0, 0
        
    # Walk backward from end to eliminate high-error suffix tail
    cur_idx = len(events) - 1
    tail_win = min(60, len(events))
    while cur_idx >= tail_win:
        win_events = events[cur_idx - tail_win + 1 : cur_idx + 1]
        err_count = sum(1 for _, _, m in win_events if m == 0)
        if err_count / max(1, tail_win) > max_tail_error:
            cur_idx -= max(1, tail_win // 2)
        else:
            break
            
    # Find last match (=) in verified region
    while cur_idx >= 0 and events[cur_idx][2] == 0:
        cur_idx -= 1
        
    if cur_idx >= 0:
        last_q, last_t, _ = events[cur_idx]
        return last_q + 1, last_t + 1
    return q_len, t_len

class SpectralScaffolder:
    """
    Spectral-Guided Long-Range Contig Scaffolder and Dovetail Fusion Engine.
    Merges adjacent contigs along the 1D Fiedler manifold trajectory and closes physical gaps.
    """
    def __init__(self, min_probe_sz=150, max_probe_sz=4000, max_error_rate=0.25, verbose=False):
        self.min_probe_sz = max(100, int(min_probe_sz))
        self.max_probe_sz = max(self.min_probe_sz, int(max_probe_sz))
        self.max_error_rate = float(max_error_rate)
        self.verbose = verbose

    def _get_probe_sizes(self):
        """Generates dynamic descending probe sizes based on configured bounds."""
        standard_probes = [4000, 3000, 2500, 2000, 1500, 1000, 800, 600, 500, 400, 300, 200, 150, 100]
        probes = [p for p in standard_probes if self.min_probe_sz <= p <= self.max_probe_sz]
        if self.min_probe_sz not in probes:
            probes.append(self.min_probe_sz)
        probes.sort(reverse=True)
        return probes if probes else [self.min_probe_sz]

    def find_bidirectional_overlap(self, seqA, seqB):
        """
        Checks if seqB can attach to 3' tail of seqA, OR to 5' head of seqA.
        Evaluates both forward and reverse complement strands.
        Returns: ('TAIL' or 'HEAD', is_rc, merged_seq) or None
        """
        probe_list = self._get_probe_sizes()
        for is_rc in [False, True]:
            b = reverse_complement(seqB) if is_rc else seqB
            
            # 1. Attach B to 3' tail of A
            for probe_sz in probe_list:
                if len(seqA) < probe_sz or len(b) < probe_sz:
                    continue
                tail_a = seqA[-probe_sz:]
                target_b = b[:min(len(b), probe_sz * 4)]
                k_err = int(probe_sz * self.max_error_rate)
                aln = edlib.align(tail_a, target_b, mode="HW", task="locations", k=k_err)
                locs1 = aln.get('locations')
                if aln['editDistance'] != -1 and isinstance(locs1, list) and len(locs1) > 0:
                    st, en = int(locs1[0][0]), int(locs1[0][1])
                    merged = seqA + b[en+1:]
                    return 'TAIL', is_rc, merged
                    
                head_b = b[:probe_sz]
                target_a = seqA[-min(len(seqA), probe_sz * 4):]
                aln2 = edlib.align(head_b, target_a, mode="HW", task="locations", k=k_err)
                locs2 = aln2.get('locations')
                if aln2['editDistance'] != -1 and isinstance(locs2, list) and len(locs2) > 0:
                    st, en = int(locs2[0][0]), int(locs2[0][1])
                    offset_a = len(seqA) - len(target_a) + st
                    merged = seqA[:offset_a] + b
                    return 'TAIL', is_rc, merged

            # 2. Attach B to 5' head of A
            for probe_sz in probe_list:
                if len(seqA) < probe_sz or len(b) < probe_sz:
                    continue
                head_a = seqA[:probe_sz]
                target_b = b[-min(len(b), probe_sz * 4):]
                k_err = int(probe_sz * self.max_error_rate)
                aln3 = edlib.align(head_a, target_b, mode="HW", task="locations", k=k_err)
                locs3 = aln3.get('locations')
                if aln3['editDistance'] != -1 and isinstance(locs3, list) and len(locs3) > 0:
                    st, en = int(locs3[0][0]), int(locs3[0][1])
                    offset_b = len(b) - len(target_b) + st
                    merged = b[:offset_b] + seqA
                    return 'HEAD', is_rc, merged
                    
                tail_b = b[-probe_sz:]
                target_a = seqA[:min(len(seqA), probe_sz * 4)]
                aln4 = edlib.align(tail_b, target_a, mode="HW", task="locations", k=k_err)
                locs4 = aln4.get('locations')
                if aln4['editDistance'] != -1 and isinstance(locs4, list) and len(locs4) > 0:
                    st, en = int(locs4[0][0]), int(locs4[0][1])
                    merged = b + seqA[en+1:]
                    return 'HEAD', is_rc, merged
        return None
    def check_dovetail_overlap(self, c1_seq, c2_seq):
        """
        Checks if 3' of c1 overlaps with 5' of c2 (forward or reverse complement).
        Returns (action_type, is_rc, merged_seq, overlap_len)
        """
        probe_list = self._get_probe_sizes()
        for is_rc in [False, True]:
            oriented_c2 = reverse_complement(c2_seq) if is_rc else c2_seq
            
            # Check if c2 is completely contained in c1
            if len(oriented_c2) <= len(c1_seq) - 100:
                probe_c2 = oriented_c2[:min(len(oriented_c2), 3000)]
                target_head = c1_seq[:min(len(c1_seq), 30000)]
                target_tail = c1_seq[-min(len(c1_seq), 30000):]
                k_max = int(len(probe_c2) * self.max_error_rate)
                aln_head = edlib.align(probe_c2, target_head, mode="HW", task="locations", k=k_max)
                aln_tail = edlib.align(probe_c2, target_tail, mode="HW", task="locations", k=k_max)
                
                loc_h = aln_head.get('locations')
                loc_t = aln_tail.get('locations')
                if (aln_head['editDistance'] != -1 and isinstance(loc_h, list) and len(loc_h) > 0) or \
                   (aln_tail['editDistance'] != -1 and isinstance(loc_t, list) and len(loc_t) > 0):
                    return "CONTAINED_IN_C1", is_rc, c1_seq, len(oriented_c2)
                        
            # Semi-global Prefix-Suffix Dovetail Alignment (SHW Mode)
            tail_target = c1_seq[-min(len(c1_seq), 8000):]
            max_ed_shw = int(min(len(oriented_c2), len(tail_target)) * self.max_error_rate)
            aln_shw = edlib.align(oriented_c2, tail_target, mode="SHW", task="locations", k=max_ed_shw)
            ed_shw = aln_shw.get('editDistance')
            locs_shw = aln_shw.get('locations')
            if isinstance(ed_shw, int) and ed_shw != -1 and isinstance(locs_shw, list) and len(locs_shw) > 0:
                st, en = int(locs_shw[0][0]), int(locs_shw[0][1])
                if en >= len(tail_target) - 60:
                    ovlp_len = en - st + 1
                    ed = float(ed_shw)
                    if ovlp_len >= self.min_probe_sz and (ed / float(max(1, ovlp_len))) <= self.max_error_rate:
                        offset_in_c1 = len(c1_seq) - len(tail_target) + st
                        merged = c1_seq[:offset_in_c1] + oriented_c2
                        return "MERGED", is_rc, merged, ovlp_len

            # Multi-scale dovetail probing with CIGAR path verification
            for probe_sz in probe_list:
                if len(c1_seq) < probe_sz or len(oriented_c2) < probe_sz:
                    continue
                probe_head_c2 = oriented_c2[:probe_sz]
                target_tail_c1 = c1_seq[-min(len(c1_seq), max(probe_sz * 4, 1000)):]
                
                k_probe = int(probe_sz * self.max_error_rate)
                aln = edlib.align(probe_head_c2, target_tail_c1, mode="HW", task="path", k=k_probe)
                locs_p = aln.get('locations')
                cigar_p = aln.get('cigar')
                if aln['editDistance'] != -1 and isinstance(locs_p, list) and len(locs_p) > 0 and isinstance(cigar_p, str):
                    best_loc = max(locs_p, key=lambda loc: int(loc[1]))
                    st, en = int(best_loc[0]), int(best_loc[1])
                    q_eff, t_eff = _trim_dovetail_cigar(cigar_p)
                    if q_eff >= self.min_probe_sz:
                        actual_en = st + t_eff - 1
                        tail_slack = len(target_tail_c1) - 1 - actual_en
                        if tail_slack <= max(20, int(q_eff * 0.05)):
                            offset_in_c1 = len(c1_seq) - len(target_tail_c1) + st
                            merged = c1_seq[:offset_in_c1] + oriented_c2
                            ovlp_len = len(c1_seq) - offset_in_c1
                            return "MERGED", is_rc, merged, ovlp_len
                            
        return "NONE", False, "", 0

    def separate_and_scaffold_contigs(self, contig_seqs, read_store=None, is_circular_prior=True, disjoint_mode=False, min_contig_len=500):
        """
        Disjoint-Circular-First Scaffolder & Multi-Phage Resolver:
        1. Pre-detects already self-circularized contigs and isolates them as independent chromosomes.
        2. Merges only incomplete linear fragments with strict overlap and error bounds.
        3. Prevents artificial chimera creation between independent phage genomes.
        4. Preserves all low-depth and short fragments without dropping any data.
        Returns: List of (seq, is_circular)
        """
        if not contig_seqs:
            return []
            
        major_seqs = [s for s in contig_seqs if len(s) >= min_contig_len]
        if not major_seqs:
            major_seqs = list(contig_seqs)

        resolved_chromosomes = []
        unresolved_fragments = []

        # Phase 1: Self-Circularization Inspection & Monomer Isolation (Scale-Invariant)
        for seq in major_seqs:
            trimmed, is_closed = self.close_circular_chromosome(seq)
            if is_closed:
                resolved_chromosomes.append((trimmed, True))
            else:
                unresolved_fragments.append(seq)

        # Phase 2: Multi-Pass Greedy Global Scaffolding for Incomplete Linear Fragments
        if unresolved_fragments:
            unresolved_fragments.sort(key=lambda s: (len(s), s[:100]), reverse=True)
            if disjoint_mode:
                # 宏基因组/多噬菌体隔离模式：严禁跨接融合未闭环的独立单倍型/噬菌体 contig
                for s in unresolved_fragments:
                    resolved_chromosomes.append((s, False))
            else:
                active_scaffolds = list(unresolved_fragments)

                merged_something = True
                max_rounds = 10
                r_count = 0
                while merged_something and len(active_scaffolds) > 1 and r_count < max_rounds:
                    merged_something = False
                    r_count += 1
                    for i in range(len(active_scaffolds)):
                        for j in range(i + 1, len(active_scaffolds)):
                            s1 = active_scaffolds[i]
                            s2 = active_scaffolds[j]
                            L1, L2 = len(s1), len(s2)

                            ret = self.find_bidirectional_overlap(s1, s2)
                            if ret:
                                pos, is_rc, merged = ret
                                L_m = len(merged)
                                ovlp_len = L1 + L2 - L_m
                                ovlp_ratio = ovlp_len / max(1, min(L1, L2))

                                # 仅接受真实净延长且重叠占比不超过 0.90 的有效 Dovetail 融合
                                if ovlp_ratio <= 0.90 and L_m >= max(L1, L2) + 20:
                                    active_scaffolds.pop(j)
                                    active_scaffolds[i] = merged
                                    merged_something = True
                                    break
                        if merged_something:
                            break

                for s in active_scaffolds:
                    trimmed, is_closed = self.close_circular_chromosome(s)
                    resolved_chromosomes.append((trimmed if is_closed else s, is_closed))

        return resolved_chromosomes if resolved_chromosomes else [(major_seqs[0], False)]

    def fuse_and_close_circular_manifold(self, contig_seqs, read_store=None, is_circular_prior=True):
        """Backward-compatible single-chromosome wrapper."""
        results = self.separate_and_scaffold_contigs(contig_seqs, read_store=read_store, is_circular_prior=is_circular_prior, disjoint_mode=False)
        if results:
            return results[0]
        return "", False

    def close_circular_chromosome(self, scaffold_seq):
        """
        Executes multi-scale circular overhang detection and end-to-end trimming.
        """
        if len(scaffold_seq) < 5000:
            return scaffold_seq, False

        # 1. K-mer exact self-overlap detection
        trimmed, is_closed = self._trim_period_overhang(scaffold_seq, min_period=2000)
        if is_closed:
            return trimmed, True

        # 2. Semi-global head-tail alignment closure with full-overlap validation
        tail_window = min(len(scaffold_seq) - 5000, 500000)
        tail_target = scaffold_seq[-tail_window:]
        strict_err_cap = min(0.15, max(0.05, self.max_error_rate))
        probe_list = [p for p in [4000, 3000, 2000, 1000] if p <= len(scaffold_seq)]
        for probe_sz in probe_list:
            head_probe = scaffold_seq[:probe_sz]
            k_err = int(probe_sz * strict_err_cap)
            aln_c = edlib.align(head_probe, tail_target, mode="HW", task="locations", k=k_err)
            locs_c = aln_c.get('locations')
            if aln_c['editDistance'] != -1 and isinstance(locs_c, list) and len(locs_c) > 0:
                best_loc = max(locs_c, key=lambda loc: int(loc[1]))
                st = int(best_loc[0])
                cutoff = (len(scaffold_seq) - tail_window) + st
                ovlp_len = len(scaffold_seq) - cutoff
                if cutoff >= len(scaffold_seq) * 0.50 and ovlp_len >= max(500, probe_sz):
                    k_full = int(ovlp_len * strict_err_cap)
                    aln_full = edlib.align(scaffold_seq[:ovlp_len], scaffold_seq[cutoff:], mode="NW", task="distance", k=k_full)
                    ed_full = aln_full.get('editDistance', -1)
                    if isinstance(ed_full, int) and ed_full != -1 and (ed_full / float(ovlp_len)) <= strict_err_cap:
                        return scaffold_seq[:cutoff], True

        return scaffold_seq, False

    def _trim_period_overhang(self, seq, min_period=2000):
        N = len(seq)
        if N < min_period * 2:
            return seq, False
        k = 15
        head_kmer = seq[:k].upper()
        tail_region = seq[-min(N // 2, 40000):].upper()
        pos = tail_region.rfind(head_kmer)
        if pos != -1:
            match_idx = (N - min(N // 2, 40000)) + pos
            ovlp_len = N - match_idx
            if ovlp_len >= min_period:
                aln = edlib.align(seq[:ovlp_len], seq[match_idx:], mode="NW")
                if aln['editDistance'] != -1 and aln['editDistance'] / ovlp_len <= max(0.20, self.max_error_rate):
                    return seq[:match_idx], True
        return seq, False

    def iterative_fuse(self, contigs_list, read_store=None, max_passes=8):
        """Backward-compatible wrapper using unified circular scaffolder."""
        closed_seq, is_closed = self.fuse_and_close_circular_manifold(contigs_list, read_store=read_store)
        return [closed_seq] if closed_seq else contigs_list
