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
#include <cstring>
#include <limits>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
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

inline double strand_bias_zero_p(uint32_t tot_err, uint32_t depth, uint32_t ref_err) noexcept {
    if (ref_err == 0u || tot_err < ref_err || depth < tot_err) return 1.0;
    const double lp = std::lgamma(static_cast<double>(tot_err) + 1.0)
                    - std::lgamma(static_cast<double>(tot_err - ref_err) + 1.0)
                    - std::lgamma(static_cast<double>(depth) + 1.0)
                    + std::lgamma(static_cast<double>(depth - ref_err) + 1.0);
    return std::exp(lp);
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

inline bool terminal_mm_explained_by_indel_2bit(
    const uint8_t* c2,
    size_t clen,
    const uint8_t* q2,
    size_t rlen,
    size_t s0,
    bool near_left,
    bool near_right
) noexcept {
    constexpr int MAX_INDEL = 10;
    if (rlen < 20u) return false;
    for (int delta = -MAX_INDEL; delta <= MAX_INDEL; ++delta) {
        if (delta == 0) continue;
        const size_t del_len = (delta > 0) ? static_cast<size_t>(delta) : 0u;
        const size_t ins_len = (delta < 0) ? static_cast<size_t>(-delta) : 0u;
        if (near_right && s0 + rlen + del_len >= ins_len && (s0 + rlen + del_len - ins_len) <= clen) {
            const size_t r_end = s0 + rlen + del_len - ins_len;
            bool ok = true;
            for (size_t t = 0; t < 5u; ++t) {
                if (q2[rlen - 1u - t] != c2[r_end - 1u - t]) { ok = false; break; }
            }
            if (ok) return true;
        }
        if (near_left) {
            const int64_t ns0 = static_cast<int64_t>(s0) + static_cast<int64_t>(ins_len) - static_cast<int64_t>(del_len);
            if (ns0 >= 0 && static_cast<size_t>(ns0) + 5u <= clen) {
                bool ok = true;
                for (size_t t = 0; t < 5u; ++t) {
                    if (q2[t] != c2[static_cast<size_t>(ns0) + t]) { ok = false; break; }
                }
                if (ok) return true;
            }
        }
    }
    return false;
}

// Extract an oriented 2-bit base buffer directly from ReadPairPool (reverse complement uses b ^ 3).
// Returns false if any N/invalid base is encountered (in 4-bit mode; 2-bit slots are pre-filtered via has_n_in_slot).
inline bool extract_slot_2bit_oriented(
    const ReadPairPool& pool,
    size_t slot,
    bool fwd,
    std::vector<uint8_t>& q2buf
) {
    const uint64_t b0 = pool.base_offsets[slot];
    const uint64_t b1 = pool.base_offsets[slot + 1u];
    const size_t rlen = static_cast<size_t>(b1 - b0);
    q2buf.resize(rlen);
    const uint8_t* pdata = pool.data.data();
    uint8_t* out = q2buf.data();

    if (pool.packed_2bit) {
        size_t i = 0u;
        if (fwd) {
            while (i < rlen && (((b0 + i) & 3ULL) != 0ULL)) {
                const uint64_t bp = b0 + i;
                const uint8_t shift = static_cast<uint8_t>((3u - (bp & 3ULL)) * 2u);
                out[i] = static_cast<uint8_t>((pdata[static_cast<size_t>(bp >> 2)] >> shift) & 0x03u);
                ++i;
            }
            while (i + 4u <= rlen) {
                const uint8_t byte = pdata[static_cast<size_t>((b0 + i) >> 2)];
                out[i]      = static_cast<uint8_t>((byte >> 6) & 0x03u);
                out[i + 1u] = static_cast<uint8_t>((byte >> 4) & 0x03u);
                out[i + 2u] = static_cast<uint8_t>((byte >> 2) & 0x03u);
                out[i + 3u] = static_cast<uint8_t>(byte & 0x03u);
                i += 4u;
            }
            while (i < rlen) {
                const uint64_t bp = b0 + i;
                const uint8_t shift = static_cast<uint8_t>((3u - (bp & 3ULL)) * 2u);
                out[i] = static_cast<uint8_t>((pdata[static_cast<size_t>(bp >> 2)] >> shift) & 0x03u);
                ++i;
            }
        } else {
            while (i < rlen && (((b0 + i) & 3ULL) != 0ULL)) {
                const uint64_t bp = b0 + i;
                const uint8_t shift = static_cast<uint8_t>((3u - (bp & 3ULL)) * 2u);
                out[rlen - 1u - i] = static_cast<uint8_t>(((pdata[static_cast<size_t>(bp >> 2)] >> shift) & 0x03u) ^ 0x03u);
                ++i;
            }
            while (i + 4u <= rlen) {
                const uint8_t byte = pdata[static_cast<size_t>((b0 + i) >> 2)];
                const size_t dst = rlen - 1u - i;
                out[dst]      = static_cast<uint8_t>(((byte >> 6) & 0x03u) ^ 0x03u);
                out[dst - 1u] = static_cast<uint8_t>(((byte >> 4) & 0x03u) ^ 0x03u);
                out[dst - 2u] = static_cast<uint8_t>(((byte >> 2) & 0x03u) ^ 0x03u);
                out[dst - 3u] = static_cast<uint8_t>((byte & 0x03u) ^ 0x03u);
                i += 4u;
            }
            while (i < rlen) {
                const uint64_t bp = b0 + i;
                const uint8_t shift = static_cast<uint8_t>((3u - (bp & 3ULL)) * 2u);
                out[rlen - 1u - i] = static_cast<uint8_t>(((pdata[static_cast<size_t>(bp >> 2)] >> shift) & 0x03u) ^ 0x03u);
                ++i;
            }
        }
        return true;
    }

    if (fwd) {
        for (size_t i = 0; i < rlen; ++i) {
            const uint64_t bp = b0 + i;
            const uint8_t byte = pdata[static_cast<size_t>(bp >> 1)];
            const uint8_t nib = (bp & 1ULL) ? static_cast<uint8_t>(byte & 0x0Fu) : static_cast<uint8_t>(byte >> 4);
            const uint8_t b2 = BIT4_TO_2BIT_LUT[nib];
            if (b2 > 3u) return false;
            out[i] = b2;
        }
    } else {
        for (size_t i = 0; i < rlen; ++i) {
            const uint64_t bp = b0 + i;
            const uint8_t byte = pdata[static_cast<size_t>(bp >> 1)];
            const uint8_t nib = (bp & 1ULL) ? static_cast<uint8_t>(byte & 0x0Fu) : static_cast<uint8_t>(byte >> 4);
            const uint8_t b2 = BIT4_TO_2BIT_LUT[nib];
            if (b2 > 3u) return false;
            out[rlen - 1u - i] = static_cast<uint8_t>(b2 ^ 0x03u);
        }
    }
    return true;
}

template <typename ValType>
inline FlatRobinHoodMap<uint64_t, ValType> make_polisher_part(size_t) {
    return FlatRobinHoodMap<uint64_t, ValType>(64u, 0.72f);
}

template <typename ValType, size_t... Is>
inline std::array<FlatRobinHoodMap<uint64_t, ValType>, 64>
make_polisher_parts_impl(std::index_sequence<Is...>) {
    return {{make_polisher_part<ValType>(Is)...}};
}

} // namespace detail_polisher

class ContigPolisher {
public:
    static PolishReport polish_contigs(
        std::vector<Unitig>& contigs,
        const ReadPairPool& pool,
        int threads,
        int seed_k = 25,
        bool allow_indel = true,
        const std::string& mode = "isolate",
        int max_snp_passes = 2
    ) {
        auto t0 = std::chrono::steady_clock::now();
        PolishReport rep;
        if (contigs.empty() || !pool.loaded || pool.slot_count() == 0u) return rep;
        const bool is_meta = (mode == "metagenome" || mode == "meta");

        const int sk = std::clamp(seed_k, 17, 31);
        const int n_threads = std::max(1, threads);
        const size_t n_slots = pool.slot_count();

        // 收集活跃且长度 >= 200 bp 的 contig，按总碱基 <= 64 Mbp 分批以控制内存峰值
        constexpr size_t MAX_BATCH_BASES = 64000000ULL;
        constexpr size_t MIN_CONTIG_LEN = 200u;
        constexpr int NUM_PARTS = 64;
        constexpr size_t CHUNK_BP = 65536u;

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

        const int n_passes = std::max(1, max_snp_passes);
        for (int pass = 0; pass < n_passes; ++pass) {
            const bool pass_allow_indel = (pass == 0) && allow_indel;
            bool pass_modified = false;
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

            // Build circular seam wrap-padding (min(L/2, 300) bp) so reads spanning 0|L polish without blindspots,
            // while indexing each circular sk-mer start [0, orig_len) exactly once (zero DUP_MARK self-shadowing).
            std::vector<size_t> orig_lens(nb, 0u);
            std::vector<size_t> wrap_pads(nb, 0u);
            std::vector<uint8_t> is_circ_b(nb, 0u);
            std::vector<std::string> circ_ext_seqs(nb);
            std::vector<size_t> cnt_off(nb + 1u, 0u);
            std::vector<size_t> base_off(nb + 1u, 0u);
            size_t ext_batch_bases = 0u;
            for (size_t bi = 0; bi < nb; ++bi) {
                const Unitig& u = contigs[batch[bi]];
                const size_t L = u.seq.size();
                orig_lens[bi] = L;
                if (u.is_circular && L >= MIN_CONTIG_LEN) {
                    const size_t pad = std::min<size_t>(L / 2u, 300u);
                    if (pad >= static_cast<size_t>(sk)) {
                        is_circ_b[bi] = 1u;
                        wrap_pads[bi] = pad;
                        circ_ext_seqs[bi].reserve(L + pad);
                        circ_ext_seqs[bi].append(u.seq);
                        circ_ext_seqs[bi].append(u.seq.data(), pad);
                    }
                }
                cnt_off[bi + 1u] = cnt_off[bi] + L;
                ext_batch_bases += L + wrap_pads[bi];
                base_off[bi + 1u] = ext_batch_bases;
            }
            auto get_work_seq = [&](size_t bi) -> const std::string& {
                return is_circ_b[bi] ? circ_ext_seqs[bi] : contigs[batch[bi]].seq;
            };

            // Pre-pack batch contigs (including circular wrap pads) into flat 2-bit array for fast ungapped comparison
            std::vector<uint8_t> batch_c2bit(ext_batch_bases, 0xFFu);
            if (ext_batch_bases >= 200000u && n_threads > 1) {
                #pragma omp parallel for num_threads(n_threads) schedule(dynamic, 1)
                for (size_t bi = 0; bi < nb; ++bi) {
                    const std::string& seq = get_work_seq(bi);
                    uint8_t* dst = batch_c2bit.data() + base_off[bi];
                    for (size_t p = 0; p < seq.size(); ++p) {
                        dst[p] = char_to_2bit(seq[p]);
                    }
                }
            } else {
                for (size_t bi = 0; bi < nb; ++bi) {
                    const std::string& seq = get_work_seq(bi);
                    uint8_t* dst = batch_c2bit.data() + base_off[bi];
                    for (size_t p = 0; p < seq.size(); ++p) {
                        dst[p] = char_to_2bit(seq[p]);
                    }
                }
            }

            // Build 64-sharded unique sk-mer index via shift_left_pair (parallelized on large batches)
            auto seed_parts = detail_polisher::make_polisher_parts_impl<UniqueSeedPos>(
                std::make_index_sequence<static_cast<size_t>(NUM_PARTS)>{}
            );
            const size_t est_per_part = std::max<size_t>(
                64u,
                (batch_bases / static_cast<size_t>(NUM_PARTS)) +
                (batch_bases / (static_cast<size_t>(NUM_PARTS) * 4u)) + 64u
            );

            struct ContigSlice {
                uint32_t bi = 0;
                size_t p_begin = 0;
                size_t p_end = 0;
            };
            std::vector<ContigSlice> slices;
            slices.reserve(nb);
            for (size_t bi = 0; bi < nb; ++bi) {
                const size_t L = orig_lens[bi];
                if (L < static_cast<size_t>(sk)) continue;
                const size_t total_p = is_circ_b[bi] ? L : (L - static_cast<size_t>(sk) + 1u);
                for (size_t pb = 0; pb < total_p; pb += CHUNK_BP) {
                    const size_t pe = std::min(total_p, pb + CHUNK_BP);
                    slices.push_back(ContigSlice{static_cast<uint32_t>(bi), pb, pe});
                }
            }

            auto visit_contig_slice = [&](const ContigSlice& sl, auto&& fn) {
                const uint8_t* c2 = batch_c2bit.data() + base_off[sl.bi];
                const size_t i_end = sl.p_end + static_cast<size_t>(sk) - 1u;
                uint64_t fwd = 0ULL;
                uint64_t rc = 0ULL;
                int valid = 0;
                for (size_t i = sl.p_begin; i < i_end; ++i) {
                    const uint8_t b = c2[i];
                    if (b == 0xFFu) {
                        fwd = 0ULL;
                        rc = 0ULL;
                        valid = 0;
                        continue;
                    }
                    if (valid < sk) {
                        fwd = codec.shift_left(fwd, b);
                        valid++;
                        if (valid < sk) continue;
                        rc = codec.rev_comp(fwd);
                    } else {
                        codec.shift_left_pair(fwd, rc, b);
                    }
                    const uint64_t ck = (fwd < rc) ? fwd : rc;
                    const uint8_t is_rc = (fwd < rc) ? 0u : 1u;
                    const uint32_t start_p = static_cast<uint32_t>(i + 1u - static_cast<size_t>(sk));
                    fn(ck, sl.bi, start_p, is_rc);
                }
            };

            if (batch_bases < 200000u || n_threads <= 1) {
                for (int p = 0; p < NUM_PARTS; ++p) {
                    seed_parts[static_cast<size_t>(p)].reserve(est_per_part);
                }
                for (const auto& sl : slices) {
                    visit_contig_slice(sl, [&](uint64_t ck, uint32_t bi, uint32_t start_p, uint8_t is_rc) {
                        const uint64_t h = splitmix64(ck);
                        const int part = static_cast<int>((h >> 58) & static_cast<uint64_t>(NUM_PARTS - 1));
                        auto& mp = seed_parts[static_cast<size_t>(part)];
                        UniqueSeedPos* ptr = mp.find_by_hash(ck, h);
                        if (!ptr) {
                            mp.set(ck, UniqueSeedPos{bi, start_p, is_rc});
                        } else {
                            ptr->local_ci = DUP_MARK;
                        }
                    });
                }
            } else {
                #pragma omp parallel for num_threads(n_threads) schedule(static)
                for (int p = 0; p < NUM_PARTS; ++p) {
                    seed_parts[static_cast<size_t>(p)].reserve(est_per_part);
                }
                std::array<SpinLock, NUM_PARTS> part_locks;
                const size_t n_slices = slices.size();
                #pragma omp parallel num_threads(n_threads)
                {
                    struct SeedItem {
                        uint64_t ck;
                        uint64_t h;
                        UniqueSeedPos pos;
                    };
                    constexpr size_t FLUSH_THRESH = 256u;
                    std::array<std::vector<SeedItem>, NUM_PARTS> tbufs;
                    for (int p = 0; p < NUM_PARTS; ++p) {
                        tbufs[static_cast<size_t>(p)].reserve(FLUSH_THRESH);
                    }
                    auto flush_part = [&](int p) {
                        auto& vec = tbufs[static_cast<size_t>(p)];
                        if (vec.empty()) return;
                        SpinLockGuard guard(part_locks[static_cast<size_t>(p)]);
                        auto& mp = seed_parts[static_cast<size_t>(p)];
                        for (const auto& item : vec) {
                            UniqueSeedPos* ptr = mp.find_by_hash(item.ck, item.h);
                            if (!ptr) {
                                mp.set(item.ck, item.pos);
                            } else {
                                ptr->local_ci = DUP_MARK;
                            }
                        }
                        vec.clear();
                    };

                    #pragma omp for schedule(dynamic, 1)
                    for (size_t si = 0; si < n_slices; ++si) {
                        visit_contig_slice(slices[si], [&](uint64_t ck, uint32_t bi, uint32_t start_p, uint8_t is_rc) {
                            const uint64_t h = splitmix64(ck);
                            const int part = static_cast<int>((h >> 58) & static_cast<uint64_t>(NUM_PARTS - 1));
                            auto& vec = tbufs[static_cast<size_t>(part)];
                            vec.push_back(SeedItem{ck, h, UniqueSeedPos{bi, start_p, is_rc}});
                            if (vec.size() >= FLUSH_THRESH) {
                                flush_part(part);
                            }
                        });
                    }
                    for (int p = 0; p < NUM_PARTS; ++p) {
                        flush_part(p);
                    }
                }
            }

            // 每位点使用 uint16_t 饱和计数（fwd/rev 各 4 槽，合计 16B/bp）。
            // 当 batch_bases <= 1,000,000（如噬菌体 / 小质粒超高深度）时改用每线程私有非原子缓冲，
            // 扫描后并行归约到 fwd_cnt/rev_cnt，彻底消除高深度原子写缓存行竞争。
            const size_t total_cells = batch_bases * 4u;
            const bool use_thread_local_cnt = (batch_bases <= 1000000ULL);
            std::vector<std::atomic<uint16_t>> fwd_cnt(total_cells);
            std::vector<std::atomic<uint16_t>> rev_cnt(total_cells);
            std::vector<std::vector<uint16_t>> t_fwd;
            std::vector<std::vector<uint16_t>> t_rev;
            if (use_thread_local_cnt) {
                t_fwd.resize(static_cast<size_t>(n_threads));
                t_rev.resize(static_cast<size_t>(n_threads));
            } else {
                #pragma omp parallel for num_threads(n_threads) schedule(static, 4096)
                for (size_t i = 0; i < total_cells; ++i) {
                    fwd_cnt[i].store(0u, std::memory_order_relaxed);
                    rev_cnt[i].store(0u, std::memory_order_relaxed);
                }
            }

            std::vector<size_t> t_mapped(static_cast<size_t>(n_threads), 0u);
            std::vector<std::unordered_map<detail_polisher::IndelKey, detail_polisher::StrandVotes, detail_polisher::IndelKeyHash>> t_indels(static_cast<size_t>(n_threads));

            // 并行扫描读段：O(1) N 过滤 + 零解码 2-bit 探针 + 2-bit 主体堆叠；仅 Indel 分支按需转字符
            #pragma omp parallel num_threads(n_threads)
            {
                const int tid = omp_get_thread_num();
                std::string rbuf;
                std::string qbuf;
                std::vector<uint8_t> q2buf;
                rbuf.reserve(256);
                qbuf.reserve(256);
                q2buf.reserve(256);
                size_t local_mapped = 0u;
                auto& local_indels = t_indels[static_cast<size_t>(tid)];

                uint16_t* local_fwd_ptr = nullptr;
                uint16_t* local_rev_ptr = nullptr;
                if (use_thread_local_cnt) {
                    t_fwd[static_cast<size_t>(tid)].assign(total_cells, 0u);
                    t_rev[static_cast<size_t>(tid)].assign(total_cells, 0u);
                    local_fwd_ptr = t_fwd[static_cast<size_t>(tid)].data();
                    local_rev_ptr = t_rev[static_cast<size_t>(tid)].data();
                }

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
                    if (pool.packed_2bit && pool.has_n_in_slot(si)) continue;
                    const size_t rlen = pool.seq_len(si);
                    if (rlen < static_cast<size_t>(sk + 8)) continue;

                    votes.clear();
                    const size_t max_pos = rlen - static_cast<size_t>(sk);
                    // 均匀抽取最多 10 个探针（覆盖首尾两端以实现双端锚定）
                    constexpr size_t N_PROBES = 10u;
                    const size_t step = (max_pos > 0u) ? std::max<size_t>(1u, max_pos / (N_PROBES - 1u)) : 1u;
                    bool hit_dup = false;
                    size_t dup_hits = 0u;
                    size_t total_probes = 0u;

                    const uint64_t* n_lo = nullptr;
                    const uint64_t* n_hi = nullptr;
                    if (sk <= 29) {
                        pool.slot_n_range(si, n_lo, n_hi);
                    } else {
                        pool.decode_slot_into(si, rbuf);
                    }

                    auto probe = [&](size_t p) {
                        uint64_t km = 0;
                        const bool ok = (sk <= 29)
                            ? pool.encode_kmer_2bit(si, p, sk, n_lo, n_hi, km)
                            : codec.encode(rbuf, p, km);
                        if (!ok) return;
                        total_probes++;
                        const uint64_t rc = codec.rev_comp(km);
                        const uint64_t ck = (km < rc) ? km : rc;
                        const uint8_t r_is_rc = (km < rc) ? 0u : 1u;
                        const uint64_t h = splitmix64(ck);
                        const int part = static_cast<int>((h >> 58) & static_cast<uint64_t>(NUM_PARTS - 1));
                        const UniqueSeedPos* sp = seed_parts[static_cast<size_t>(part)].find_by_hash(ck, h);
                        if (!sp) return;
                        if (sp->local_ci == DUP_MARK) {
                            hit_dup = true;
                            dup_hits++;
                            return;
                        }
                        const bool fwd = (r_is_rc == sp->is_rc);
                        int64_t r_start = fwd
                            ? (static_cast<int64_t>(sp->pos) - static_cast<int64_t>(p))
                            : (static_cast<int64_t>(sp->pos + static_cast<uint32_t>(sk) + p) - static_cast<int64_t>(rlen));
                        if (is_circ_b[sp->local_ci] && r_start < 0) {
                            const int64_t shifted = r_start + static_cast<int64_t>(orig_lens[sp->local_ci]);
                            if (shifted >= 0 &&
                                static_cast<size_t>(shifted) <= orig_lens[sp->local_ci] + wrap_pads[sp->local_ci]) {
                                r_start = shifted;
                            }
                        }
                        const size_t orient_p = fwd ? p : (max_pos - p);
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
                    if (!detail_polisher::extract_slot_2bit_oriented(pool, si, fwd, q2buf)) {
                        continue;
                    }

                    const std::string& cseq = get_work_seq(primary.local_ci);
                    const size_t orig_L = orig_lens[primary.local_ci];
                    const bool circ_ci = (is_circ_b[primary.local_ci] != 0u);
                    const size_t c_ext_off = base_off[primary.local_ci];
                    const size_t c_cnt_off = cnt_off[primary.local_ci];
                    const uint8_t* c2_base = batch_c2bit.data() + c_ext_off;

                    // Try ungapped extension in 2-bit space (full-read with clustered multi-mm tolerance,
                    // plus partial overhanging reads on non-circular contig terminals).
                    bool ungapped_ok = false;
                    bool skip_ref_pollute = false;
                    bool partial_ov_ok = false;
                    size_t ov_r_lo = 0u, ov_r_hi = 0u, ov_q_lo = 0u;
                    const int max_mm_full = std::clamp<int>(static_cast<int>(rlen / 25u), 3, 5);
                    int full_mm_cnt = 0;
                    std::array<size_t, 5> mm_q_pos{};

                    if (!has_same_contig_indel_hint) {
                        if (primary.r_start >= 0 &&
                            static_cast<size_t>(primary.r_start) + rlen <= cseq.size()) {
                            const size_t start_pos = static_cast<size_t>(primary.r_start);
                            const uint8_t* c2_seg = c2_base + start_pos;
                            const uint8_t* q2 = q2buf.data();
                            if (std::memcmp(q2, c2_seg, rlen) == 0) {
                                ungapped_ok = true;
                            } else {
                                int mm = 0;
                                bool mm_near_left = false;
                                bool mm_near_right = false;
                                bool mm_interior = false;
                                for (size_t i = 0; i < rlen; ++i) {
                                    if (q2[i] != c2_seg[i]) {
                                        if (mm < 5) mm_q_pos[static_cast<size_t>(mm)] = i;
                                        if (++mm > max_mm_full) break;
                                        if (i < 5u) mm_near_left = true;
                                        else if (i + 5u >= rlen) mm_near_right = true;
                                        else mm_interior = true;
                                    }
                                }
                                if (mm <= max_mm_full) {
                                    // Reject dispersed mm>=3 reads (span > 30 bp) typical of paralogous repeats
                                    bool dispersed_multi_mm = false;
                                    if (mm >= 3) {
                                        size_t min_mp = mm_q_pos[0];
                                        size_t max_mp = mm_q_pos[0];
                                        for (int mi = 1; mi < mm && mi < 5; ++mi) {
                                            if (mm_q_pos[static_cast<size_t>(mi)] < min_mp) min_mp = mm_q_pos[static_cast<size_t>(mi)];
                                            if (mm_q_pos[static_cast<size_t>(mi)] > max_mp) max_mp = mm_q_pos[static_cast<size_t>(mi)];
                                        }
                                        if (max_mp - min_mp > 30u) dispersed_multi_mm = true;
                                    }
                                    if (dispersed_multi_mm) {
                                        skip_ref_pollute = true;
                                    } else if (mm > 0 && mm <= 2 && !mm_interior &&
                                        detail_polisher::terminal_mm_explained_by_indel_2bit(
                                            c2_base, cseq.size(), q2, rlen, start_pos, mm_near_left, mm_near_right)) {
                                        // Read end clips into a real indel edge: block from polluting ref counts
                                        skip_ref_pollute = true;
                                    } else {
                                        ungapped_ok = true;
                                        full_mm_cnt = mm;
                                    }
                                }
                            }
                        } else if (!circ_ci && primary.votes >= 2) {
                            // Terminal overhanging read against non-circular contig ends
                            const int64_t r_lo64 = std::max<int64_t>(0, primary.r_start);
                            const int64_t r_hi64 = std::min<int64_t>(static_cast<int64_t>(orig_L), primary.r_start + static_cast<int64_t>(rlen));
                            const int64_t ov_len64 = r_hi64 - r_lo64;
                            const int64_t min_ov = std::max<int64_t>(static_cast<int64_t>(sk) + 15, static_cast<int64_t>(rlen / 2u));
                            if (ov_len64 >= min_ov) {
                                const size_t r_lo = static_cast<size_t>(r_lo64);
                                const size_t r_hi = static_cast<size_t>(r_hi64);
                                const size_t q_lo = static_cast<size_t>(r_lo64 - primary.r_start);
                                const size_t ov_len = static_cast<size_t>(ov_len64);
                                const uint8_t* c2_seg = c2_base + r_lo;
                                const uint8_t* q2_seg = q2buf.data() + q_lo;
                                int mm = 0;
                                bool mm_near_l = false, mm_near_r = false, mm_int = false;
                                for (size_t i = 0; i < ov_len; ++i) {
                                    if (q2_seg[i] != c2_seg[i]) {
                                        if (++mm > 2) break;
                                        if (i < 5u) mm_near_l = true;
                                        else if (i + 5u >= ov_len) mm_near_r = true;
                                        else mm_int = true;
                                    }
                                }
                                if (mm <= 2 && !(mm > 0 && !mm_int &&
                                    detail_polisher::terminal_mm_explained_by_indel_2bit(
                                        c2_base, orig_L, q2_seg, ov_len, r_lo, mm_near_l, mm_near_r))) {
                                    partial_ov_ok = true;
                                    ov_r_lo = r_lo;
                                    ov_r_hi = r_hi;
                                    ov_q_lo = q_lo;
                                }
                            }
                        }
                    }

                    if (ungapped_ok) {
                        // Require >= 2 agreeing anchors for ungapped SNP reference accumulation
                        if (primary.votes < 2) continue;
                        const size_t start_pos = static_cast<size_t>(primary.r_start);
                        const uint8_t* q2 = q2buf.data();
                        auto skip_tail_mm = [&](size_t qi) noexcept -> bool {
                            if (full_mm_cnt < 3) return false;
                            if (qi >= 5u && qi + 5u < rlen) return false;
                            for (int mi = 0; mi < full_mm_cnt && mi < 5; ++mi) {
                                if (mm_q_pos[static_cast<size_t>(mi)] == qi) return true;
                            }
                            return false;
                        };
                        if (use_thread_local_cnt) {
                            uint16_t* target_local = fwd ? local_fwd_ptr : local_rev_ptr;
                            for (size_t i = 0; i < rlen; ++i) {
                                if (skip_tail_mm(i)) continue;
                                size_t rp = start_pos + i;
                                if (circ_ci && rp >= orig_L) rp -= orig_L;
                                if (rp >= orig_L) continue;
                                uint16_t& cell = target_local[(c_cnt_off + rp) * 4u + static_cast<size_t>(q2[i])];
                                if (cell < std::numeric_limits<uint16_t>::max()) {
                                    cell++;
                                }
                            }
                        } else {
                            auto& target = fwd ? fwd_cnt : rev_cnt;
                            for (size_t i = 0; i < rlen; ++i) {
                                if (skip_tail_mm(i)) continue;
                                size_t rp = start_pos + i;
                                if (circ_ci && rp >= orig_L) rp -= orig_L;
                                if (rp >= orig_L) continue;
                                const size_t idx = (c_cnt_off + rp) * 4u + static_cast<size_t>(q2[i]);
                                if (target[idx].load(std::memory_order_relaxed) < 65000u) {
                                    target[idx].fetch_add(1u, std::memory_order_relaxed);
                                }
                            }
                        }
                        local_mapped++;
                        continue;
                    }

                    if (partial_ov_ok) {
                        const uint8_t* q2 = q2buf.data();
                        if (use_thread_local_cnt) {
                            uint16_t* target_local = fwd ? local_fwd_ptr : local_rev_ptr;
                            for (size_t rp = ov_r_lo, qi = ov_q_lo; rp < ov_r_hi; ++rp, ++qi) {
                                uint16_t& cell = target_local[(c_cnt_off + rp) * 4u + static_cast<size_t>(q2[qi])];
                                if (cell < std::numeric_limits<uint16_t>::max()) cell++;
                            }
                        } else {
                            auto& target = fwd ? fwd_cnt : rev_cnt;
                            for (size_t rp = ov_r_lo, qi = ov_q_lo; rp < ov_r_hi; ++rp, ++qi) {
                                const size_t idx = (c_cnt_off + rp) * 4u + static_cast<size_t>(q2[qi]);
                                if (target[idx].load(std::memory_order_relaxed) < 65000u) {
                                    target[idx].fetch_add(1u, std::memory_order_relaxed);
                                }
                            }
                        }
                        local_mapped++;
                        continue;
                    }

                    if (skip_ref_pollute) {
                        continue;
                    }

                    if (!pass_allow_indel) {
                        continue;
                    }

                    // Indel branch: convert 2-bit buffer to chars on demand -> locate breakpoint via LCP/LCS.
                    qbuf.resize(rlen);
                    for (size_t i = 0; i < rlen; ++i) {
                        qbuf[i] = bit2_to_char(q2buf[i]);
                    }
                    detail_polisher::IndelCall ic = detail_polisher::find_short_indel_lcp_lcs(
                        cseq, qbuf, primary.r_start, primary.min_p, primary.max_p,
                        static_cast<size_t>(sk), hint_delta
                    );
                    if (ic.valid) {
                        uint32_t norm_pos = ic.pos;
                        if (circ_ci && norm_pos >= static_cast<uint32_t>(orig_L)) {
                            norm_pos -= static_cast<uint32_t>(orig_L);
                        }
                        if (static_cast<size_t>(norm_pos) + static_cast<size_t>(ic.del_len) <= orig_L) {
                            detail_polisher::IndelKey ik{primary.local_ci, norm_pos, ic.del_len, std::move(ic.ins_seq)};
                            auto& sv = local_indels[ik];
                            if (fwd) sv.fwd++;
                            else sv.rev++;
                            local_mapped++;
                        }
                    }
                }
                t_mapped[static_cast<size_t>(tid)] = local_mapped;
            }

            if (use_thread_local_cnt) {
                std::vector<const uint16_t*> active_fwd;
                std::vector<const uint16_t*> active_rev;
                active_fwd.reserve(static_cast<size_t>(n_threads));
                active_rev.reserve(static_cast<size_t>(n_threads));
                for (int t = 0; t < n_threads; ++t) {
                    if (t_fwd[static_cast<size_t>(t)].size() == total_cells) {
                        active_fwd.push_back(t_fwd[static_cast<size_t>(t)].data());
                        active_rev.push_back(t_rev[static_cast<size_t>(t)].data());
                    }
                }
                const size_t n_active_t = active_fwd.size();
                #pragma omp parallel for num_threads(n_threads) schedule(static, 4096)
                for (size_t k = 0; k < total_cells; ++k) {
                    uint32_t sf = 0u;
                    uint32_t sr = 0u;
                    for (size_t t = 0; t < n_active_t; ++t) {
                        sf += active_fwd[t][k];
                        sr += active_rev[t][k];
                    }
                    fwd_cnt[k].store(static_cast<uint16_t>(std::min<uint32_t>(sf, 65535u)), std::memory_order_relaxed);
                    rev_cnt[k].store(static_cast<uint16_t>(std::min<uint32_t>(sr, 65535u)), std::memory_order_relaxed);
                }
                t_fwd.clear();
                t_rev.clear();
            }

            if (pass == 0) {
                for (size_t c : t_mapped) rep.mapped_reads += c;
            }

            // Estimate single-copy median depth across batch to protect collapsed multi-copy repeats
            double genome_med_depth = 0.0;
            if (batch_bases >= 50000ULL) {
                std::vector<uint32_t> depth_samples;
                depth_samples.reserve(4096u);
                auto sample_at_step = [&](size_t min_len, size_t step_bp) {
                    for (size_t bi = 0; bi < nb; ++bi) {
                        const size_t L = orig_lens[bi];
                        if (L < min_len) continue;
                        const size_t c_off = cnt_off[bi];
                        for (size_t p = 0; p < L; p += step_bp) {
                            const size_t idx0 = (c_off + p) * 4u;
                            uint32_t d = 0u;
                            for (uint32_t b = 0; b < 4u; ++b) {
                                d += fwd_cnt[idx0 + b].load(std::memory_order_relaxed)
                                   + rev_cnt[idx0 + b].load(std::memory_order_relaxed);
                            }
                            if (d > 0u) depth_samples.push_back(d);
                        }
                    }
                };
                sample_at_step(2000u, 500u);
                if (depth_samples.size() < 20u) {
                    depth_samples.clear();
                    sample_at_step(MIN_CONTIG_LEN, 200u);
                }
                if (depth_samples.size() >= 20u) {
                    const size_t mid = depth_samples.size() / 2u;
                    std::nth_element(depth_samples.begin(), depth_samples.begin() + static_cast<ptrdiff_t>(mid), depth_samples.end());
                    genome_med_depth = static_cast<double>(depth_samples[mid]);
                }
            }

            // 原地修正高置信 SNP：经典 >=0.80 双链共识 + 非宏基因组单链偏倚系统错精确 Fisher 检定
            // 塌缩多拷贝重复位点（depth >= 1.65 * genome_med_depth）禁单链纠偏并收紧共识至 >=0.90
            for (size_t bi = 0; bi < nb; ++bi) {
                std::string& cseq = contigs[batch[bi]].seq;
                const size_t L = cseq.size();
                const size_t c_off = cnt_off[bi];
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
                    const bool collapsed_repeat_site = (
                        genome_med_depth >= 8.0 &&
                        static_cast<double>(depth) >= 1.65 * genome_med_depth
                    );
                    // 经典规则：单拷贝 >=0.80（>3x 参考），塌缩多拷贝重复收紧至 >=0.90（>6x 参考）
                    bool fix_snp = collapsed_repeat_site
                        ? (static_cast<double>(best_cnt) >= 0.90 * static_cast<double>(depth) &&
                           best_cnt > tot_arr[ref_b] * 6u)
                        : (static_cast<double>(best_cnt) >= 0.80 * static_cast<double>(depth) &&
                           best_cnt > tot_arr[ref_b] * 3u);
                    // 单链偏倚系统错纠偏（仅 isolate + PE 且非塌缩重复位点）：无错链全员支持 best_b 且 0 票支持 ref_b
                    if (!fix_snp && !collapsed_repeat_site && !is_meta && pool.has_r2) {
                        auto check_strand_bias = [&](uint32_t tot_clean, uint32_t ref_clean, uint32_t best_clean,
                                                     uint32_t tot_err, uint32_t ref_err, uint32_t best_err) noexcept -> bool {
                            if (ref_clean != 0u || tot_clean < 3u || best_clean != tot_clean) return false;
                            if (ref_err < 2u || best_err < 2u) return false;
                            if (best_cnt <= ref_err) return false;
                            const double p_sb = detail_polisher::strand_bias_zero_p(tot_err, depth, ref_err);
                            return (p_sb <= 0.05) || (best_cnt * 10u >= depth * 7u && best_cnt >= 2u * ref_err);
                        };
                        fix_snp = check_strand_bias(tot_f, f_arr[ref_b], f_arr[best_b], tot_r, r_arr[ref_b], r_arr[best_b]) ||
                                  check_strand_bias(tot_r, r_arr[ref_b], r_arr[best_b], tot_f, f_arr[ref_b], f_arr[best_b]);
                    }
                    if (fix_snp) {
                        cseq[pos] = bit2_to_char(static_cast<uint8_t>(best_b));
                        rep.snps_corrected++;
                        pass_modified = true;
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
                    const bool circ_ci = (is_circ_b[ik.local_ci] != 0u);
                    if (static_cast<size_t>(ik.pos) + static_cast<size_t>(ik.del_len) > L) continue;

                    const size_t c_off = cnt_off[ik.local_ci];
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
                    auto d_left = (ik.pos > 0u)
                        ? site_depth(ik.pos - 1u)
                        : (circ_ci ? site_depth(L - 1u) : site_depth(ik.pos));
                    const size_t raw_r = static_cast<size_t>(ik.pos) + static_cast<size_t>(ik.del_len);
                    const size_t r_idx = (raw_r < L) ? raw_r : (circ_ci ? (raw_r % L) : (L - 1u));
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
                        pass_modified = true;
                    }
                }
            }
            } // end while (cursor < active_idxs.size())
            if (!pass_modified) break;
        } // end for (pass)

        auto t1 = std::chrono::steady_clock::now();
        rep.elapsed_sec = std::chrono::duration<double>(t1 - t0).count();
        return rep;
    }
};

} // namespace ngcs_v2

#endif // NGCS_CONTIG_POLISHER_HPP
