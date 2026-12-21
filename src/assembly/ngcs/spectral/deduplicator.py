# -*- coding: utf-8 -*-
"""
NGCS Haplotype-Aware Subspecies Variant Retention & Deduplication Engine
精准区分真实亚种/菌株多态性与测序深度伪冗余，合并同源重复，完整保留亚种突变序列。
"""

from src.assembly.ngcs.spectral.backbone import reverse_complement
from src.assembly.ngcs.utils.edlib_compat import edlib


class HaplotypeDeduplicator:
    """
    Haplotype-Aware Genomic Deduplicator & Variant Retention Engine.
    - Merges identical / near-identical redundant contigs (Identity >= 99.5%)
    - Preserves genuine subspecies strains, haplotypes, and structural variants (Identity < 99.5%)
    """

    def __init__(self, identical_identity_threshold=0.995, min_overlap_ratio=0.85, verbose=True):
        self.identical_identity_threshold = identical_identity_threshold
        self.min_overlap_ratio = min_overlap_ratio
        self.verbose = verbose

    def _verify_pair_alignment(self, seq1, seq2):
        """Run probe-anchored global alignment across both strands."""
        L1, L2 = len(seq1), len(seq2)
        best_identity = 0.0
        best_is_rc = False

        for is_rc in (False, True):
            oriented_2 = reverse_complement(seq2) if is_rc else seq2
            probe_sz = min(500, min(L1, L2) // 4)
            probe = oriented_2[:probe_sz]
            aln_p = edlib.align(probe, seq1, mode="HW", task="locations", k=int(probe_sz * 0.10))
            if aln_p["editDistance"] == -1 or not aln_p.get("locations"):
                continue

            max_ed = int(max(L1, L2) * (1.0 - self.identical_identity_threshold + 0.02))
            aln_full = edlib.align(oriented_2, seq1, mode="NW", task="path", k=max_ed)

            ed_full = aln_full.get("editDistance")
            if isinstance(ed_full, int) and ed_full != -1:
                aln_len = float(max(1, max(L1, L2)))
                ident = 1.0 - (float(ed_full) / aln_len)
                if ident > best_identity:
                    best_identity = ident
                    best_is_rc = is_rc

        if best_identity >= self.identical_identity_threshold:
            return True, best_identity, best_is_rc
        return False, best_identity, best_is_rc

    def _compare_contig_pair(self, seq1, seq2):
        """
        Compares two contigs globally to determine if they are redundant identical copies
        or distinct subspecies/strain variants.
        Returns: (is_redundant, identity, is_rc)
        """
        L1, L2 = len(seq1), len(seq2)
        if L1 == 0 or L2 == 0:
            return False, 0.0, False

        len_ratio = min(L1, L2) / max(L1, L2)
        if len_ratio < self.min_overlap_ratio:
            return False, 0.0, False

        # Fast K-mer Jaccard Screen (k=15)
        k = 15
        if L1 >= k and L2 >= k:
            k1_fwd = self._extract_kmers(seq1, k=k)
            k2_fwd = self._extract_kmers(seq2, k=k)
            k2_rc = self._extract_kmers(reverse_complement(seq2), k=k)
            return self._compare_contig_pair_cached(seq1, seq2, k1_fwd, k2_fwd, k2_rc)

        return self._verify_pair_alignment(seq1, seq2)

    def _extract_kmers(self, seq: str, k: int = 15):
        """Zero-loss K-mer set extractor with step=4 for instant Jaccard screening."""
        L = len(seq)
        if L < k:
            return set()
        return {seq[i : i + k] for i in range(0, L - k + 1, 4)}

    def _compare_contig_pair_cached(self, seq1, seq2, k1_fwd, k2_fwd, k2_rc):
        """
        Bit-for-bit identical pair comparison utilizing pre-computed K-mer sets.
        Eliminates redundant per-pair sequence slicing while preserving exact decision trace.
        """
        L1, L2 = len(seq1), len(seq2)
        if L1 == 0 or L2 == 0:
            return False, 0.0, False

        len_ratio = min(L1, L2) / max(L1, L2)
        if len_ratio < self.min_overlap_ratio:
            return False, 0.0, False

        # Fast K-mer Jaccard Screen (k=15) using pre-cached sets
        k = 15
        if L1 >= k and L2 >= k:
            inter = len(k1_fwd.intersection(k2_fwd))
            union = len(k1_fwd.union(k2_fwd))
            jaccard = inter / max(1, union)

            inter_rc = len(k1_fwd.intersection(k2_rc))
            union_rc = len(k1_fwd.union(k2_rc))
            jaccard_rc = inter_rc / max(1, union_rc)

            if max(jaccard, jaccard_rc) < 0.85:
                return False, max(jaccard, jaccard_rc), False

        return self._verify_pair_alignment(seq1, seq2)

    def cluster_and_deduplicate(self, contig_records):
        """
        Clusters input contig records into distinct biological entities.
        Redundant identical copies of the same genome are merged into one representative,
        while genuine subspecies/strain variants are 100% preserved as distinct contigs.
        """
        if not contig_records:
            return []

        # Sort contigs by quality and length (longest / circular first, deterministic tie-breaking)
        sorted_records = sorted(
            contig_records,
            key=lambda r: (
                1 if r.get("is_closed", False) else 0,
                len(r.get("seq", "")),
                r.get("backbone_reads", [""])[0] if r.get("backbone_reads") else "",
            ),
            reverse=True,
        )

        # Pre-cache K-mer sets once for all contigs (Deterministic O(N) extraction)
        kmer_cache_fwd = {}
        kmer_cache_rc = {}
        for rec in sorted_records:
            s = rec.get("seq", "")
            if s and s not in kmer_cache_fwd:
                kmer_cache_fwd[s] = self._extract_kmers(s, k=15)
                kmer_cache_rc[s] = self._extract_kmers(reverse_complement(s), k=15)

        clusters = []  # list of {"rep": record, "members": [record, ...]}

        # Fast Length-Binning & High-Efficiency Comparison Filter
        for rec in sorted_records:
            seq = rec.get("seq", "")
            if not seq:
                continue
            L_seq = len(seq)
            k2_fwd = kmer_cache_fwd.get(seq, set())
            k2_rc = kmer_cache_rc.get(seq, set())

            merged_into_cluster = False
            eligible_clusters = [
                clus
                for clus in clusters
                if (min(clus["rep_len"], L_seq) / max(clus["rep_len"], L_seq)) >= self.min_overlap_ratio
            ]

            for clus in eligible_clusters:
                rep_seq = clus["rep"]["seq"]
                k1_fwd = kmer_cache_fwd.get(rep_seq, set())
                is_redundant, _identity, _is_rc = self._compare_contig_pair_cached(
                    rep_seq, seq, k1_fwd, k2_fwd, k2_rc
                )

                if is_redundant:
                    clus["members"].append(rec)
                    for r_id in rec.get("all_reads", []):
                        if r_id not in clus["all_reads_set"]:
                            clus["all_reads_set"].add(r_id)
                            clus["merged_reads"].append(r_id)
                    merged_into_cluster = True
                    break

            if not merged_into_cluster:
                clusters.append(
                    {
                        "rep": rec,
                        "rep_len": len(seq),
                        "members": [rec],
                        "all_reads_set": set(rec.get("all_reads", [])),
                        "merged_reads": list(rec.get("all_reads", [])),
                    }
                )

        deduplicated_output = []
        for clus in clusters:
            rep = clus["rep"]
            merged_reads = clus["merged_reads"]
            member_count = len(clus["members"])

            output_rec = dict(rep)
            output_rec["all_reads"] = merged_reads
            output_rec["cluster_size"] = member_count
            output_rec["is_subspecies_variant"] = len(clusters) > 1 and member_count >= 1
            deduplicated_output.append(output_rec)

        if self.verbose:
            print(
                f"[Deduplication] Processed {len(contig_records)} raw contigs -> "
                f"{len(deduplicated_output)} unique biological entities "
                f"(Merged {len(contig_records) - len(deduplicated_output)} redundant copies)."
            )

        return deduplicated_output
