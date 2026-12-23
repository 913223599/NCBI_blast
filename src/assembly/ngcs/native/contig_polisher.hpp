// -*- coding: utf-8 -*-
// NGCS v3 Unambiguous Read-Backed Contig SNP Polisher
// Pure standard C++20 header-only module; depends only on compact_kmer_v2.hpp, read_path_index.hpp & OpenMP.
#ifndef NGCS_CONTIG_POLISHER_HPP
#define NGCS_CONTIG_POLISHER_HPP

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include <omp.h>

#include "compact_kmer_v2.hpp"
#include "read_path_index.hpp"

namespace ngcs_v2 {

struct PolishReport {
    size_t snps_corrected = 0;
    size_t mapped_reads = 0;
    double elapsed_sec = 0.0;
    size_t indels_corrected = 0;
};

namespace detail_polisher {

struct IndelKey {
    uint32_t local_ci = 0;
    uint32_t pos = 0;
    uint8_t del_len = 0;
    std::string ins_seq;

    bool operator==(const IndelKey& o) const noexcept {
        return local_ci == o.local_ci && pos == o.pos && del_len == o.del_len && ins_seq == o.ins_seq;
    }
};

struct IndelKeyHash {
    size_t operator()(const IndelKey& k) const noexcept {
        uint64_t h = splitmix64((static_cast<uint64_t>(k.local_ci) << 32) ^ k.pos ^ (static_cast<uint64_t>(k.del_len) << 24));
        for (char c : k.ins_seq) h = splitmix64(h ^ static_cast<uint8_t>(c));
        return static_cast<size_t>(h);
    }
};

struct StrandVotes {
    uint32_t fwd = 0;
    uint32_t rev = 0;
};

inline void left_normalize_indel(const std::string& cseq, uint32_t& pos, uint8_t del_len, std::string& ins_seq) {
    if (del_len == 0u && !ins_seq.empty()) {
        while (pos > 0u && cseq[pos - 1u] == ins_seq.back()) {
            char ch = ins_seq.back();
            ins_seq.pop_back();
            ins_seq.insert(ins_seq.begin(), ch);
            pos--;
        }
    } else if (del_len > 0u && ins_seq.empty()) {
        while (pos > 0u && static_cast<size_t>(pos + del_len - 1u) < cseq.size() &&
               cseq[pos - 1u] == cseq[pos + del_len - 1u]) {
            pos--;
        }
    }
}

inline bool strand_support_ok(
    bool has_r2,
    uint32_t tot_f,
    uint32_t tot_r,
    uint32_t alt_f,
    uint32_t alt_r,
    uint32_t depth,
    uint32_t alt_cnt
) noexcept {
    if (!has_r2 && (tot_f == 0u || tot_r == 0u)) {
        return depth >= 10u;
    }
    if (alt_f < 1u || alt_r < 1u) return false;
    if (std::min(tot_f, tot_r) >= 4u && depth >= 20u) {
        uint32_t minor_alt = std::min(alt_f, alt_r);
        if (minor_alt < 2u && static_cast<double>(minor_alt) < 0.05 * static_cast<double>(alt_cnt)) {
            return false;
        }
    }
    return true;
}

struct IndelCall {
    bool valid = false;
    uint32_t pos = 0;
    uint8_t del_len = 0;
    std::string ins_seq;
    int mismatches = 99;
};

// Locate a single 1..10 bp indel using LCP/LCS breakpoint narrowing anchored by at least one
// unique 25-mer seed. Supports breakpoints anywhere in the read provided both matching flanks
// are >= MIN_FLANK bp. Returns normalized indel call (or valid=false on ambiguity / failure).
inline IndelCall find_short_indel_lcp_lcs(
    const std::string& cseq,
    const std::string& qbuf,
    int64_t primary_r_start,
    size_t anchor_min_p,
    size_t anchor_max_p,
    size_t seed_k,
    int64_t hint_delta
) {
    constexpr int MAX_INDEL = 10;
    constexpr size_t MIN_FLANK = 15u;
    constexpr size_t PREFILTER_LEN = 8u;

    IndelCall best;
    const size_t rlen = qbuf.size();
    const size_t clen = cseq.size();
    if (rlen < MIN_FLANK * 2u + 1u || clen < MIN_FLANK * 2u) return best;

    // Candidate deltas: prioritize hint_delta if valid, then scan [-MAX_INDEL..+MAX_INDEL] \ {0}
    std::array<int, MAX_INDEL * 2 + 1> deltas{};
    size_t n_deltas = 0;
    if (hint_delta != 0 && std::abs(hint_delta) <= MAX_INDEL) {
        deltas[n_deltas++] = static_cast<int>(hint_delta);
    }
    for (int d = 1; d <= MAX_INDEL; ++d) {
        if (d != hint_delta) deltas[n_deltas++] = d;
        if (-d != hint_delta) deltas[n_deltas++] = -d;
    }

    int best_mm = 2; // Strictly require <= 1 mismatch outside the indel
    bool ambiguous = false;

    auto verify_candidate = [&](size_t s0, int delta, size_t lcp_hint, size_t lcs_hint) {
        const uint8_t del_len = (delta > 0) ? static_cast<uint8_t>(delta) : 0u;
        const size_t ins_len = (delta < 0) ? static_cast<size_t>(-delta) : 0u;
        if (rlen <= ins_len + MIN_FLANK * 2u) return;
        const size_t ref_span = rlen + static_cast<size_t>(del_len) - ins_len;
        if (s0 + ref_span > clen) return;

        // Breakpoint interval in qbuf coordinates deduced from LCP and LCS.
        // In homopolymers / tandem repeats, LCP and LCS overlap (q_after_from_lcs <= lcp_hint)
        // and any breakpoint inside the overlap yields the same left-normalized indel.
        const size_t q_after_from_lcs = (rlen > lcs_hint + ins_len) ? (rlen - lcs_hint - ins_len) : 0u;
        const size_t hi_lim = rlen - ins_len - MIN_FLANK;
        size_t lo_bp = 0u;
        size_t hi_bp = 0u;
        if (q_after_from_lcs <= lcp_hint) {
            lo_bp = std::max<size_t>(MIN_FLANK, q_after_from_lcs);
            hi_bp = std::min<size_t>(hi_lim, lcp_hint);
            if (lo_bp > hi_bp) return;
            // Any breakpoint inside the overlap normalizes to the same left-aligned indel
            hi_bp = lo_bp;
        } else {
            if (q_after_from_lcs - lcp_hint > 3u && best_mm == 0) return;
            lo_bp = std::max<size_t>(MIN_FLANK, lcp_hint > 1u ? (lcp_hint - 1u) : 0u);
            hi_bp = std::min<size_t>(hi_lim, q_after_from_lcs + 1u);
        }
        if (lo_bp > hi_bp) return;

        int local_best_mm = 2;
        size_t local_best_bp = SIZE_MAX;
        for (size_t bp = lo_bp; bp <= hi_bp; ++bp) {
            int mm = 0;
            for (size_t i = 0; i < bp; ++i) {
                if (qbuf[i] != cseq[s0 + i] && ++mm > 1) break;
            }
            if (mm <= 1) {
                const size_t q_after = bp + ins_len;
                const size_t r_after = s0 + bp + static_cast<size_t>(del_len);
                const size_t rem = rlen - q_after;
                for (size_t i = 0; i < rem; ++i) {
                    if (qbuf[q_after + i] != cseq[r_after + i] && ++mm > 1) break;
                }
            }
            if (mm <= 1 && mm < local_best_mm) {
                local_best_mm = mm;
                local_best_bp = bp;
                if (mm == 0) break;
            }
        }
        if (local_best_bp == SIZE_MAX) return;
        if (local_best_mm > best_mm) return;

        uint32_t ipos = static_cast<uint32_t>(s0 + local_best_bp);
        std::string ins_seq = (ins_len > 0u) ? qbuf.substr(local_best_bp, ins_len) : std::string{};
        left_normalize_indel(cseq, ipos, del_len, ins_seq);

        if (local_best_mm < best_mm) {
            best_mm = local_best_mm;
            best.valid = true;
            best.pos = ipos;
            best.del_len = del_len;
            best.ins_seq = std::move(ins_seq);
            best.mismatches = local_best_mm;
            ambiguous = false;
        } else if (best.valid &&
                   (best.pos != ipos || best.del_len != del_len || best.ins_seq != ins_seq)) {
            ambiguous = true;
        }
    };

    // View A: Primary anchor belongs to the LEFT flank (s0 = primary_r_start)
    if (primary_r_start >= 0) {
        const size_t s0 = static_cast<size_t>(primary_r_start);
        if (s0 < clen) {
            // Exact LCP from read start
            size_t lcp = 0;
            const size_t lim_l = std::min(rlen, clen - s0);
            while (lcp < lim_l && qbuf[lcp] == cseq[s0 + lcp]) lcp++;
            // Also extend right from primary anchor to bypass an unrelated left-flank SNP
            size_t anc_lcp = lcp;
            const size_t anc_start = std::min(anchor_max_p + seed_k, lim_l);
            if (anc_start > lcp) {
                size_t ext = anc_start;
                while (ext < lim_l && qbuf[ext] == cseq[s0 + ext]) ext++;
                if (ext > anc_lcp) anc_lcp = ext;
            }
            if (anc_lcp >= MIN_FLANK) {
                for (size_t di = 0; di < n_deltas; ++di) {
                    const int delta = deltas[di];
                    const size_t del_len = (delta > 0) ? static_cast<size_t>(delta) : 0u;
                    const size_t ins_len = (delta < 0) ? static_cast<size_t>(-delta) : 0u;
                    if (rlen <= ins_len + MIN_FLANK * 2u) continue;
                    const size_t ref_span = rlen + del_len - ins_len;
                    if (s0 + ref_span > clen) continue;
                    // Fast right-end prefilter (allow <= 1 mismatch in last 8 bp)
                    int tail_mm = 0;
                    for (size_t t = 0; t < PREFILTER_LEN; ++t) {
                        if (qbuf[rlen - PREFILTER_LEN + t] != cseq[s0 + ref_span - PREFILTER_LEN + t]) {
                            if (++tail_mm > 1) break;
                        }
                    }
                    if (tail_mm > 1) continue;
                    // Compute exact LCS on the shifted right end
                    size_t lcs = 0;
                    const size_t max_lcs = std::min(rlen - ins_len, ref_span);
                    while (lcs < max_lcs && qbuf[rlen - 1u - lcs] == cseq[s0 + ref_span - 1u - lcs]) lcs++;
                    verify_candidate(s0, delta, anc_lcp, lcs);
                    // Handle a single unrelated sequencing error in the right flank
                    if (tail_mm == 1 && (!best.valid || best.mismatches > 1)) {
                        size_t lcs_tol = lcs;
                        if (lcs_tol + 1u < max_lcs) {
                            lcs_tol++;
                            while (lcs_tol < max_lcs && qbuf[rlen - 1u - lcs_tol] == cseq[s0 + ref_span - 1u - lcs_tol]) {
                                lcs_tol++;
                            }
                            verify_candidate(s0, delta, anc_lcp, lcs_tol);
                        }
                    }
                }
            }
        }
    }

    // View B: Primary anchor belongs to the RIGHT flank (ref_end = primary_r_start + rlen)
    const int64_t ref_end64 = primary_r_start + static_cast<int64_t>(rlen);
    if (ref_end64 > 0 && static_cast<size_t>(ref_end64) <= clen) {
        const size_t ref_end = static_cast<size_t>(ref_end64);
        const size_t lim_r = std::min(rlen, ref_end);
        // Exact LCS from read end
        size_t lcs = 0;
        while (lcs < lim_r && qbuf[rlen - 1u - lcs] == cseq[ref_end - 1u - lcs]) lcs++;
        // Also extend left from primary anchor to bypass an unrelated right-flank SNP
        size_t anc_lcs = lcs;
        if (anchor_min_p < lim_r) {
            const size_t from_end = lim_r - anchor_min_p;
            if (from_end > lcs) {
                size_t ext = from_end;
                while (ext < lim_r && qbuf[rlen - 1u - ext] == cseq[ref_end - 1u - ext]) ext++;
                if (ext > anc_lcs) anc_lcs = ext;
            }
        }
        if (anc_lcs >= MIN_FLANK) {
            for (size_t di = 0; di < n_deltas; ++di) {
                const int delta = deltas[di];
                const size_t del_len = (delta > 0) ? static_cast<size_t>(delta) : 0u;
                const size_t ins_len = (delta < 0) ? static_cast<size_t>(-delta) : 0u;
                if (rlen <= ins_len + MIN_FLANK * 2u) continue;
                const size_t ref_span = rlen + del_len - ins_len;
                if (ref_span > ref_end) continue;
                const size_t s0 = ref_end - ref_span;
                // Fast left-end prefilter (allow <= 1 mismatch in first 8 bp)
                int head_mm = 0;
                for (size_t t = 0; t < PREFILTER_LEN; ++t) {
                    if (qbuf[t] != cseq[s0 + t]) {
                        if (++head_mm > 1) break;
                    }
                }
                if (head_mm > 1) continue;
                // Compute exact LCP on the shifted left end
                size_t lcp = 0;
                const size_t max_lcp = std::min(rlen - ins_len, ref_span);
                while (lcp < max_lcp && qbuf[lcp] == cseq[s0 + lcp]) lcp++;
                verify_candidate(s0, delta, lcp, anc_lcs);
                if (head_mm == 1 && (!best.valid || best.mismatches > 1)) {
                    size_t lcp_tol = lcp;
                    if (lcp_tol + 1u < max_lcp) {
                        lcp_tol++;
                        while (lcp_tol < max_lcp && qbuf[lcp_tol] == cseq[s0 + lcp_tol]) lcp_tol++;
                        verify_candidate(s0, delta, lcp_tol, anc_lcs);
                    }
                }
            }
        }
    }

    if (ambiguous) {
        best.valid = false;
    }
    return best;
}

// Guard against terminal mm<=2 reads that actually clip into a 1..10 bp indel edge
// polluting the ungapped reference allele counts.
inline bool terminal_mm_explained_by_indel(
    const std::string& cseq,
    const std::string& qbuf,
    size_t s0,
    bool near_left,
    bool near_right
) noexcept {
    constexpr int MAX_INDEL = 10;
    const size_t rlen = qbuf.size();
    const size_t clen = cseq.size();
    if (rlen < 20u) return false;
    for (int delta = -MAX_INDEL; delta <= MAX_INDEL; ++delta) {
        if (delta == 0) continue;
        const size_t del_len = (delta > 0) ? static_cast<size_t>(delta) : 0u;
        const size_t ins_len = (delta < 0) ? static_cast<size_t>(-delta) : 0u;
        if (near_right && s0 + rlen + del_len >= ins_len && (s0 + rlen + del_len - ins_len) <= clen) {
            // Check shifted tail match (0 mismatch on last 5 bp)
            const size_t r_end = s0 + rlen + del_len - ins_len;
            bool ok = true;
            for (size_t t = 0; t < 5u; ++t) {
                if (qbuf[rlen - 1u - t] != cseq[r_end - 1u - t]) { ok = false; break; }
            }
            if (ok) return true;
        }
        if (near_left) {
            const int64_t ns0 = static_cast<int64_t>(s0) + static_cast<int64_t>(ins_len) - static_cast<int64_t>(del_len);
            if (ns0 >= 0 && static_cast<size_t>(ns0) + 5u <= clen) {
                bool ok = true;
                for (size_t t = 0; t < 5u; ++t) {
                    if (qbuf[t] != cseq[static_cast<size_t>(ns0) + t]) { ok = false; break; }
                }
                if (ok) return true;
            }
        }
    }
    return false;
}

} // namespace detail_polisher

class ContigPolisher {
public:
    static PolishReport polish_contigs(
        std::vector<Unitig>& contigs,
        const ReadPairPool& pool,
        int threads,
        int seed_k = 25
    ) {
        auto t0 = std::chrono::steady_clock::now();
        PolishReport rep;
        if (contigs.empty() || !pool.loaded || pool.slot_count() == 0u) return rep;

        const int sk = std::clamp(seed_k, 17, 31);
        const int n_threads = std::max(1, threads);
        const size_t n_slots = pool.slot_count();

        // 收集活跃且长度 >= 200 bp 的 contig，按总碱基 <= 64 Mbp 分批以控制内存峰值
        constexpr size_t MAX_BATCH_BASES = 64000000ULL;
        constexpr size_t MIN_CONTIG_LEN = 200u;

        std::vector<size_t> active_idxs;
        active_idxs.reserve(contigs.size());
        for (size_t i = 0; i < contigs.size(); ++i) {
            if (contigs[i].active && contigs[i].seq.size() >= MIN_CONTIG_LEN) {
                active_idxs.push_back(i);
            }
        }
        if (active_idxs.empty()) return rep;

        KmerCodec<uint64_t> codec(sk);

        struct UniqueSeedPos {
            uint32_t local_ci = 0;
            uint32_t pos = 0;
            uint8_t is_rc = 0;
        };
        static constexpr uint32_t DUP_MARK = UINT32_MAX;

        size_t cursor = 0;
        while (cursor < active_idxs.size()) {
            std::vector<size_t> batch;
            size_t batch_bases = 0;
            while (cursor < active_idxs.size()) {
                size_t ci = active_idxs[cursor];
                size_t L = contigs[ci].seq.size();
                if (!batch.empty() && batch_bases + L > MAX_BATCH_BASES) break;
                batch.push_back(ci);
                batch_bases += L;
                cursor++;
            }
            const size_t nb = batch.size();

            // 为本批构建 25-mer 唯一位置索引（重复出现两次及以上的 k-mer 显式标记 DUP_MARK 并丢弃）
            size_t est_kmers = std::max<size_t>(4096u, batch_bases);
            FlatRobinHoodMap<uint64_t, UniqueSeedPos> seed_idx(est_kmers, 0.72f);
            for (size_t bi = 0; bi < nb; ++bi) {
                const std::string& seq = contigs[batch[bi]].seq;
                const size_t L = seq.size();
                if (L < static_cast<size_t>(sk)) continue;
                uint64_t curr = 0;
                int valid = 0;
                for (size_t p = 0; p < L; ++p) {
                    uint8_t b = char_to_2bit(seq[p]);
                    if (b == 0xFF) { curr = 0; valid = 0; continue; }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= sk) {
                        uint64_t rc = codec.rev_comp(curr);
                        uint64_t ck = (curr < rc) ? curr : rc;
                        uint8_t is_rc = (curr < rc) ? 0u : 1u;
                        uint32_t start_p = static_cast<uint32_t>(p + 1u - static_cast<size_t>(sk));
                        UniqueSeedPos* ptr = seed_idx.find(ck);
                        if (!ptr) {
                            seed_idx.set(ck, UniqueSeedPos{static_cast<uint32_t>(bi), start_p, is_rc});
                        } else {
                            ptr->local_ci = DUP_MARK;
                        }
                    }
                }
            }

            std::vector<size_t> base_off(nb + 1u, 0u);
            for (size_t bi = 0; bi < nb; ++bi) {
                base_off[bi + 1u] = base_off[bi] + contigs[batch[bi]].seq.size();
            }
            // 每位点使用 uint16_t 饱和计数（fwd/rev 各 4 槽，合计 16B/bp，内存减半）
            std::vector<std::atomic<uint16_t>> fwd_cnt(batch_bases * 4u);
            std::vector<std::atomic<uint16_t>> rev_cnt(batch_bases * 4u);
            for (size_t i = 0; i < batch_bases * 4u; ++i) {
                fwd_cnt[i].store(0u, std::memory_order_relaxed);
                rev_cnt[i].store(0u, std::memory_order_relaxed);
            }

            std::vector<size_t> t_mapped(static_cast<size_t>(n_threads), 0u);
            std::vector<std::unordered_map<detail_polisher::IndelKey, detail_polisher::StrandVotes, detail_polisher::IndelKeyHash>> t_indels(static_cast<size_t>(n_threads));

            // 并行扫描读段：无间隙唯一比对用于 SNP；双端唯一偏移差 (1..5 bp) 触发短 Indel 验证
            #pragma omp parallel num_threads(n_threads)
            {
                int tid = omp_get_thread_num();
                std::string rbuf;
                std::string qbuf;
                rbuf.reserve(256);
                qbuf.reserve(256);
                size_t local_mapped = 0u;
                auto& local_indels = t_indels[static_cast<size_t>(tid)];

                struct SeedVote {
                    uint32_t local_ci = 0;
                    uint8_t fwd = 1;
                    int64_t r_start = 0;
                    size_t min_p = 0;
                    size_t max_p = 0;
                    int votes = 0;
                };
                std::vector<SeedVote> votes;
                votes.reserve(16);

                #pragma omp for schedule(static, 1024)
                for (size_t si = 0; si < n_slots; ++si) {
                    pool.decode_slot_into(si, rbuf);
                    const size_t rlen = rbuf.size();
                    if (rlen < static_cast<size_t>(sk + 8)) continue;

                    votes.clear();
                    const size_t max_pos = rlen - static_cast<size_t>(sk);
                    // 均匀抽取最多 10 个探针（覆盖首尾两端以实现双端锚定）
                    constexpr size_t N_PROBES = 10u;
                    const size_t step = (max_pos > 0u) ? std::max<size_t>(1u, max_pos / (N_PROBES - 1u)) : 1u;
                    bool hit_dup = false;
                    size_t dup_hits = 0u;
                    size_t total_probes = 0u;

                    auto probe = [&](size_t p) {
                        uint64_t km = 0;
                        if (!codec.encode(rbuf, p, km)) return;
                        total_probes++;
                        uint64_t rc = codec.rev_comp(km);
                        uint64_t ck = (km < rc) ? km : rc;
                        uint8_t r_is_rc = (km < rc) ? 0u : 1u;
                        const UniqueSeedPos* sp = seed_idx.find(ck);
                        if (!sp) return;
                        if (sp->local_ci == DUP_MARK) {
                            hit_dup = true;
                            dup_hits++;
                            return;
                        }
                        bool fwd = (r_is_rc == sp->is_rc);
                        int64_t r_start = fwd
                            ? (static_cast<int64_t>(sp->pos) - static_cast<int64_t>(p))
                            : (static_cast<int64_t>(sp->pos + static_cast<uint32_t>(sk) + p) - static_cast<int64_t>(rlen));
                        size_t orient_p = fwd ? p : (max_pos - p);
                        bool merged = false;
                        for (auto& v : votes) {
                            if (v.local_ci == sp->local_ci && v.fwd == (fwd ? 1u : 0u) && v.r_start == r_start) {
                                v.votes++;
                                if (orient_p < v.min_p) v.min_p = orient_p;
                                if (orient_p > v.max_p) v.max_p = orient_p;
                                merged = true;
                                break;
                            }
                        }
                        if (!merged && votes.size() < 16u) {
                            votes.push_back(SeedVote{sp->local_ci, static_cast<uint8_t>(fwd ? 1u : 0u), r_start, orient_p, orient_p, 1});
                        }
                    };

                    for (size_t p = 0; p <= max_pos; p += step) probe(p);
                    if (max_pos > 0u && (max_pos % step) != 0u) probe(max_pos);

                    if (hit_dup && total_probes > 0u && dup_hits * 2u >= total_probes) continue;
                    if (votes.empty()) continue;

                    // Rank anchors by vote count so an isolated random noise seed never drops a valid read
                    std::sort(votes.begin(), votes.end(), [](const SeedVote& a, const SeedVote& b) {
                        if (a.votes != b.votes) return a.votes > b.votes;
                        return a.min_p < b.min_p;
                    });
                    const SeedVote primary = votes[0];
                    int64_t hint_delta = 0;
                    bool has_same_contig_indel_hint = false;
                    bool competing_locus = false;
                    for (size_t vi = 1; vi < votes.size(); ++vi) {
                        const SeedVote& sv = votes[vi];
                        if (sv.local_ci == primary.local_ci && sv.fwd == primary.fwd) {
                            const int64_t d = sv.r_start - primary.r_start;
                            if (d != 0 && std::abs(d) <= 10) {
                                if (!has_same_contig_indel_hint || sv.votes >= 2) {
                                    // Order delta as tail - head based on read orientation
                                    hint_delta = (primary.min_p <= sv.min_p) ? d : -d;
                                    has_same_contig_indel_hint = true;
                                }
                            } else if (sv.votes >= 2 && sv.votes * 2 >= primary.votes) {
                                competing_locus = true;
                                break;
                            }
                        } else if (sv.votes >= 2 && sv.votes * 2 >= primary.votes) {
                            competing_locus = true;
                            break;
                        }
                    }
                    if (competing_locus) continue;

                    const bool fwd = (primary.fwd != 0u);
                    const std::string& cseq = contigs[batch[primary.local_ci]].seq;
                    qbuf.resize(rlen);
                    bool has_n = false;
                    for (size_t i = 0; i < rlen; ++i) {
                        char ch = fwd ? rbuf[i] : BidirectedUnitigGraph::comp_base_char(rbuf[rlen - 1u - i]);
                        if (char_to_2bit(ch) > 3u) { has_n = true; break; }
                        qbuf[i] = ch;
                    }
                    if (has_n) continue;

                    // Try ungapped extension when no strong same-contig indel hint overrides it
                    bool ungapped_ok = false;
                    bool skip_ref_pollute = false;
                    if (!has_same_contig_indel_hint &&
                        primary.r_start >= 0 &&
                        static_cast<size_t>(primary.r_start) + rlen <= cseq.size()) {
                        const size_t start_pos = static_cast<size_t>(primary.r_start);
                        int mm = 0;
                        bool mm_near_left = false;
                        bool mm_near_right = false;
                        bool mm_interior = false;
                        for (size_t i = 0; i < rlen; ++i) {
                            if (qbuf[i] != cseq[start_pos + i]) {
                                if (++mm > 2) break;
                                if (i < 5u) mm_near_left = true;
                                else if (i + 5u >= rlen) mm_near_right = true;
                                else mm_interior = true;
                            }
                        }
                        if (mm <= 2) {
                            if (mm > 0 && !mm_interior &&
                                detail_polisher::terminal_mm_explained_by_indel(cseq, qbuf, start_pos, mm_near_left, mm_near_right)) {
                                // Read end clips into a real indel edge: block from polluting ref counts
                                skip_ref_pollute = true;
                            } else {
                                ungapped_ok = true;
                            }
                        }
                    }

                    if (ungapped_ok) {
                        // Require >= 2 agreeing anchors for ungapped SNP reference accumulation
                        if (primary.votes < 2) continue;
                        const size_t start_pos = static_cast<size_t>(primary.r_start);
                        const size_t c_off = base_off[primary.local_ci];
                        auto& target = fwd ? fwd_cnt : rev_cnt;
                        for (size_t i = 0; i < rlen; ++i) {
                            const uint8_t r2 = char_to_2bit(qbuf[i]);
                            if (r2 > 3u) continue;
                            const size_t idx = (c_off + start_pos + i) * 4u + static_cast<size_t>(r2);
                            if (target[idx].load(std::memory_order_relaxed) < 65000u) {
                                target[idx].fetch_add(1u, std::memory_order_relaxed);
                            }
                        }
                        local_mapped++;
                        continue;
                    }

                    if (skip_ref_pollute) {
                        continue;
                    }

                    // Indel branch: at least 1 unique 25-mer anchor failed ungapped extension (mm > 2)
                    // or carried a 1..10 bp same-contig offset hint -> locate breakpoint via LCP/LCS.
                    detail_polisher::IndelCall ic = detail_polisher::find_short_indel_lcp_lcs(
                        cseq, qbuf, primary.r_start, primary.min_p, primary.max_p,
                        static_cast<size_t>(sk), hint_delta
                    );
                    if (ic.valid) {
                        detail_polisher::IndelKey ik{primary.local_ci, ic.pos, ic.del_len, std::move(ic.ins_seq)};
                        auto& sv = local_indels[ik];
                        if (fwd) sv.fwd++;
                        else sv.rev++;
                        local_mapped++;
                    }
                }
                t_mapped[static_cast<size_t>(tid)] = local_mapped;
            }

            for (size_t c : t_mapped) rep.mapped_reads += c;

            // 原地修正高置信 SNP：深度 >= 5x、严格双链校验、非参考最优占比 >= 0.80
            for (size_t bi = 0; bi < nb; ++bi) {
                std::string& cseq = contigs[batch[bi]].seq;
                const size_t L = cseq.size();
                const size_t c_off = base_off[bi];
                for (size_t pos = 0; pos < L; ++pos) {
                    uint8_t ref_b = char_to_2bit(cseq[pos]);
                    if (ref_b > 3u) continue;
                    const size_t base_idx = (c_off + pos) * 4u;
                    uint32_t tot_f = 0u, tot_r = 0u;
                    uint32_t best_b = ref_b;
                    uint32_t best_cnt = 0u;
                    std::array<uint32_t, 4> f_arr{}, r_arr{}, tot_arr{};
                    for (uint32_t b = 0; b < 4u; ++b) {
                        uint32_t fc = fwd_cnt[base_idx + b].load(std::memory_order_relaxed);
                        uint32_t rc = rev_cnt[base_idx + b].load(std::memory_order_relaxed);
                        f_arr[b] = fc;
                        r_arr[b] = rc;
                        uint32_t tc = fc + rc;
                        tot_arr[b] = tc;
                        tot_f += fc;
                        tot_r += rc;
                        if (tc > best_cnt) {
                            best_cnt = tc;
                            best_b = b;
                        }
                    }
                    const uint32_t depth = tot_f + tot_r;
                    if (depth < 5u || best_b == ref_b) continue;
                    if (!detail_polisher::strand_support_ok(
                            pool.has_r2, tot_f, tot_r, f_arr[best_b], r_arr[best_b], depth, best_cnt)) {
                        continue;
                    }
                    // 非参考最优碱基占比 >= 0.80 且压倒参考碱基（防止等比例杂合位点误改）
                    if (static_cast<double>(best_cnt) >= 0.80 * static_cast<double>(depth) &&
                        best_cnt > tot_arr[ref_b] * 3u) {
                        cseq[pos] = bit2_to_char(static_cast<uint8_t>(best_b));
                        rep.snps_corrected++;
                    }
                }
            }

            // 汇总并应用唯一锚定 LCP/LCS 校验的高置信 1..10 bp 短 Indel
            std::unordered_map<detail_polisher::IndelKey, detail_polisher::StrandVotes, detail_polisher::IndelKeyHash> merged_indels;
            for (const auto& mp : t_indels) {
                for (const auto& kv : mp) {
                    auto& dst = merged_indels[kv.first];
                    dst.fwd += kv.second.fwd;
                    dst.rev += kv.second.rev;
                }
            }
            if (!merged_indels.empty()) {
                struct IndelCand {
                    uint32_t pos = 0;
                    uint8_t del_len = 0;
                    std::string ins_seq;
                    uint32_t votes = 0;
                    double frac = 0.0;
                };
                std::vector<std::vector<IndelCand>> per_contig(nb);
                for (const auto& kv : merged_indels) {
                    const auto& ik = kv.first;
                    const uint32_t alt_f = kv.second.fwd;
                    const uint32_t alt_r = kv.second.rev;
                    const uint32_t alt_tot = alt_f + alt_r;
                    if (alt_tot < 5u) continue;
                    const size_t L = contigs[batch[ik.local_ci]].seq.size();
                    if (static_cast<size_t>(ik.pos) + static_cast<size_t>(ik.del_len) > L) continue;

                    const size_t c_off = base_off[ik.local_ci];
                    auto site_depth = [&](size_t p) -> std::pair<uint32_t, uint32_t> {
                        if (p >= L) return {0u, 0u};
                        uint32_t df = 0u, dr = 0u;
                        const size_t idx0 = (c_off + p) * 4u;
                        for (uint32_t b = 0; b < 4u; ++b) {
                            df += fwd_cnt[idx0 + b].load(std::memory_order_relaxed);
                            dr += rev_cnt[idx0 + b].load(std::memory_order_relaxed);
                        }
                        return {df, dr};
                    };
                    auto d_left = (ik.pos > 0u) ? site_depth(ik.pos - 1u) : site_depth(ik.pos);
                    const size_t r_idx = std::min<size_t>(L - 1u, static_cast<size_t>(ik.pos) + static_cast<size_t>(ik.del_len));
                    auto d_right = site_depth(r_idx);
                    // Use mean flanking coverage (and min with interior for deletions) instead of max(d_left, d_right)
                    // so single-flank spikes never inflate the denominator and suppress valid indels.
                    uint32_t ref_f = (d_left.first + d_right.first) / 2u;
                    uint32_t ref_r = (d_left.second + d_right.second) / 2u;
                    if (ik.del_len > 0u) {
                        const size_t mid_idx = std::min<size_t>(L - 1u, static_cast<size_t>(ik.pos) + static_cast<size_t>(ik.del_len / 2u));
                        auto d_mid = site_depth(mid_idx);
                        ref_f = std::min(ref_f, d_mid.first);
                        ref_r = std::min(ref_r, d_mid.second);
                    }
                    const uint32_t tot_f = ref_f + alt_f;
                    const uint32_t tot_r = ref_r + alt_r;
                    const uint32_t eff_depth = std::max(ref_f + ref_r, alt_tot);
                    if (!detail_polisher::strand_support_ok(
                            pool.has_r2, tot_f, tot_r, alt_f, alt_r, eff_depth, alt_tot)) {
                        continue;
                    }
                    const double denom = static_cast<double>(ref_f + ref_r + alt_tot);
                    const double frac = (denom > 0.0) ? (static_cast<double>(alt_tot) / denom) : 0.0;
                    if (frac >= 0.75) {
                        per_contig[ik.local_ci].push_back(IndelCand{ik.pos, ik.del_len, ik.ins_seq, alt_tot, frac});
                    }
                }
                for (size_t bi = 0; bi < nb; ++bi) {
                    auto& cands = per_contig[bi];
                    if (cands.empty()) continue;
                    std::sort(cands.begin(), cands.end(), [](const IndelCand& a, const IndelCand& b) {
                        if (a.frac != b.frac) return a.frac > b.frac;
                        if (a.votes != b.votes) return a.votes > b.votes;
                        return a.pos < b.pos;
                    });
                    std::vector<IndelCand> selected;
                    selected.reserve(cands.size());
                    for (const auto& c : cands) {
                        const uint32_t c_end = c.pos + static_cast<uint32_t>(c.del_len);
                        bool clash = false;
                        for (const auto& s : selected) {
                            const uint32_t s_end = s.pos + static_cast<uint32_t>(s.del_len);
                            if (c.pos <= s_end && s.pos <= c_end) { clash = true; break; }
                        }
                        if (!clash) selected.push_back(c);
                    }
                    std::sort(selected.begin(), selected.end(), [](const IndelCand& a, const IndelCand& b) {
                        return a.pos > b.pos;
                    });
                    std::string& cseq = contigs[batch[bi]].seq;
                    for (const auto& s : selected) {
                        if (static_cast<size_t>(s.pos) + static_cast<size_t>(s.del_len) > cseq.size()) continue;
                        cseq.replace(static_cast<size_t>(s.pos), static_cast<size_t>(s.del_len), s.ins_seq);
                        rep.indels_corrected++;
                    }
                }
            }
        }

        auto t1 = std::chrono::steady_clock::now();
        rep.elapsed_sec = std::chrono::duration<double>(t1 - t0).count();
        return rep;
    }
};

} // namespace ngcs_v2

#endif // NGCS_CONTIG_POLISHER_HPP
