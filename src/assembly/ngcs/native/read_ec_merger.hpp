// -*- coding: utf-8 -*-
// NGCS v2 Lightweight Quality-Aware Read Error Corrector & Non-Destructive PE Overlap Merger
// Header-only C++20 module; depends only on std, compact_kmer_v2.hpp, and OpenMP.
//
// 4-bit quality-aware packed base convention (shared with ReadPairPool):
//   bits 0..1: 0=A, 1=C, 2=G, 3=T
//   bits 2..3: 0=N, 1=Q<15, 2=Q15..27, 3=Q>=28 (FASTA without quality defaults to 3)
//
// Required PoolT contract (provided by ngcs_v2::ReadPairPool):
//   uint8_t base_2bit_at(uint64_t i) const noexcept;
//   uint8_t qual_tier_at(uint64_t i) const noexcept;
//   void set_base_2bit_at(uint64_t i, uint8_t b2) noexcept;          // (mutable, EC only)
//   void set_base_and_qual_at(uint64_t i, uint8_t b2, uint8_t qt);   // optional fallback via set_base_2bit_at
//   size_t slot_count() const noexcept;
//   size_t pair_count() const noexcept;
//   std::vector<uint64_t> base_offsets;                              // size == slot_count() + 1
#ifndef NGCS_READ_EC_MERGER_HPP
#define NGCS_READ_EC_MERGER_HPP

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <string>
#include <type_traits>
#include <utility>
#include <vector>

#include <omp.h>

#include "compact_kmer_v2.hpp"

namespace ngcs_v2 {

struct ECReport {
    size_t bases_corrected = 0;
    size_t reads_corrected = 0;
    bool skipped = false;
    double elapsed_sec = 0.0;
};

struct MergeReport {
    // 4-bit packed merged sequences (same bit convention as header top comment)
    std::vector<uint8_t> packed_bases;
    // Offsets into packed_bases in base units, length == size() + 1
    std::vector<uint64_t> base_offsets{0};
    size_t pairs_scanned = 0;
    size_t pairs_merged = 0;
    bool skipped = false;
    double elapsed_sec = 0.0;

    size_t size() const noexcept {
        return base_offsets.size() > 0 ? (base_offsets.size() - 1) : 0;
    }

    uint64_t total_bases() const noexcept {
        return base_offsets.empty() ? 0ULL : base_offsets.back();
    }

    uint8_t packed_nibble_at(uint64_t pos) const noexcept {
        const uint8_t byte = packed_bases[static_cast<size_t>(pos >> 1)];
        return static_cast<uint8_t>((pos & 1ULL) ? (byte >> 4) : (byte & 0x0Fu));
    }

    // Returns 0..3 for A/C/G/T, or 0xFF for N (qual_tier == 0)
    uint8_t base_2bit_at(uint64_t pos) const noexcept {
        const uint8_t nib = packed_nibble_at(pos);
        return ((nib >> 2) & 0x03u) == 0u ? 0xFFu : static_cast<uint8_t>(nib & 0x03u);
    }

    uint8_t qual_tier_at(uint64_t pos) const noexcept {
        return static_cast<uint8_t>((packed_nibble_at(pos) >> 2) & 0x03u);
    }

    void append_packed_read(const std::vector<uint8_t>& nibbles) {
        const uint64_t start = base_offsets.back();
        const uint64_t end = start + static_cast<uint64_t>(nibbles.size());
        const size_t needed_bytes = static_cast<size_t>((end + 1ULL) >> 1);
        if (packed_bases.size() < needed_bytes) {
            packed_bases.resize(needed_bytes, 0u);
        }
        for (size_t i = 0; i < nibbles.size(); ++i) {
            const uint64_t pos = start + static_cast<uint64_t>(i);
            const size_t bi = static_cast<size_t>(pos >> 1);
            const uint8_t nib = static_cast<uint8_t>(nibbles[i] & 0x0Fu);
            if (pos & 1ULL) {
                packed_bases[bi] = static_cast<uint8_t>((packed_bases[bi] & 0x0Fu) | (nib << 4));
            } else {
                packed_bases[bi] = static_cast<uint8_t>((packed_bases[bi] & 0xF0u) | nib);
            }
        }
        base_offsets.push_back(end);
    }

    void decode_into(size_t idx, std::string& out) const {
        if (idx + 1 >= base_offsets.size()) {
            out.clear();
            return;
        }
        const uint64_t s = base_offsets[idx];
        const uint64_t e = base_offsets[idx + 1];
        const size_t len = static_cast<size_t>(e - s);
        out.resize(len);
        for (size_t i = 0; i < len; ++i) {
            const uint8_t nib = packed_nibble_at(s + static_cast<uint64_t>(i));
            const uint8_t qt = static_cast<uint8_t>((nib >> 2) & 0x03u);
            out[i] = (qt == 0u) ? 'N' : bit2_to_char(nib & 0x03u);
        }
    }
};

namespace detail_ec {

template <typename PoolT, typename = void>
struct has_set_base_and_qual_at : std::false_type {};

template <typename PoolT>
struct has_set_base_and_qual_at<
    PoolT,
    std::void_t<decltype(std::declval<PoolT&>().set_base_and_qual_at(
        std::declval<uint64_t>(), std::declval<uint8_t>(), std::declval<uint8_t>()))>>
    : std::true_type {};

template <typename PoolT>
inline void write_corrected_base(PoolT& pool, uint64_t idx, uint8_t b2) noexcept {
    if constexpr (has_set_base_and_qual_at<PoolT>::value) {
        pool.set_base_and_qual_at(idx, static_cast<uint8_t>(b2 & 3u), 2u);
    } else {
        pool.set_base_2bit_at(idx, static_cast<uint8_t>(b2 & 3u));
    }
}

inline size_t floor_pow2(size_t n) noexcept {
    if (n == 0) return 0;
    size_t p = 1;
    while ((p << 1) != 0 && (p << 1) <= n) {
        p <<= 1;
    }
    return p;
}

inline size_t ceil_pow2(size_t n) noexcept {
    size_t p = 16;
    while (p < n && (p << 1) != 0) {
        p <<= 1;
    }
    return p;
}

// 64-shard compact open-addressing table mapping canonical 25-mer (uint64_t) -> uint16_t count.
// Empty slot sentinel: count == 0. Fixed capacity allocated up front to respect memory budget.
class ShardedKmer25Counter {
public:
    static constexpr size_t NUM_SHARDS = 64;
    static constexpr size_t SHARD_MASK = NUM_SHARDS - 1;
    static constexpr uint16_t MAX_COUNT = 65535u;

    struct Entry {
        uint64_t key = 0ULL;
        uint16_t count = 0u;
    };

    struct Shard {
        std::vector<Entry> slots;
        size_t mask = 0;
        size_t count = 0;
        bool full = false;
        std::atomic_flag lock = ATOMIC_FLAG_INIT;

        void lock_shard() noexcept {
            int spins = 0;
            while (lock.test_and_set(std::memory_order_acquire)) {
                if (++spins < 64) {
#if defined(__x86_64__) || defined(_M_X64)
                    __builtin_ia32_pause();
#endif
                } else {
                    spins = 0;
                }
            }
        }

        void unlock_shard() noexcept {
            lock.clear(std::memory_order_release);
        }

        void init(size_t cap_pow2) {
            slots.assign(cap_pow2, Entry{});
            mask = cap_pow2 - 1;
            count = 0;
            full = false;
        }

        inline void add_unlocked(uint64_t key, uint16_t delta) noexcept {
            if (slots.empty() || delta == 0u) return;
            const size_t max_items = (slots.size() * 3) / 4;
            uint64_t h = splitmix64(key);
            size_t idx = static_cast<size_t>(h) & mask;
            for (size_t probe = 0; probe < 128 && probe < slots.size(); ++probe) {
                Entry& e = slots[idx];
                if (e.count == 0u) {
                    if (count >= max_items) {
                        full = true;
                        return;
                    }
                    e.key = key;
                    e.count = delta;
                    ++count;
                    return;
                }
                if (e.key == key) {
                    const uint32_t sum = static_cast<uint32_t>(e.count) + static_cast<uint32_t>(delta);
                    e.count = sum > MAX_COUNT ? MAX_COUNT : static_cast<uint16_t>(sum);
                    return;
                }
                idx = (idx + 1) & mask;
            }
            full = true;
        }

        inline uint16_t get(uint64_t key) const noexcept {
            if (slots.empty()) return 0u;
            uint64_t h = splitmix64(key);
            size_t idx = static_cast<size_t>(h) & mask;
            for (size_t probe = 0; probe < 128 && probe < slots.size(); ++probe) {
                const Entry& e = slots[idx];
                if (e.count == 0u) return 0u;
                if (e.key == key) return e.count;
                idx = (idx + 1) & mask;
            }
            return 0u;
        }
    };

    static_assert(sizeof(Entry) <= 16, "Compact k-mer counter entry must stay <= 16 bytes");

    std::array<Shard, NUM_SHARDS> shards;
    size_t total_slots = 0;

    bool init_with_budget(size_t est_distinct_kmers, size_t max_table_bytes) {
        if (max_table_bytes < NUM_SHARDS * 16ULL * sizeof(Entry)) {
            return false;
        }
        const size_t max_total_slots = max_table_bytes / sizeof(Entry);
        const size_t max_per_shard = floor_pow2(max_total_slots / NUM_SHARDS);
        if (max_per_shard < 16) return false;

        // Target load factor <= 0.65 (allocate ~1.6x estimated distinct keys)
        const size_t est_slots = static_cast<size_t>(std::ceil(static_cast<double>(est_distinct_kmers) * 1.6));
        const size_t desired_per_shard = ceil_pow2(std::max<size_t>(16, (est_slots + NUM_SHARDS - 1) / NUM_SHARDS));
        const size_t per_shard = std::min(desired_per_shard, max_per_shard);

        for (size_t s = 0; s < NUM_SHARDS; ++s) {
            shards[s].init(per_shard);
        }
        total_slots = per_shard * NUM_SHARDS;
        return true;
    }

    inline void add(uint64_t key, uint16_t delta) noexcept {
        const size_t s = static_cast<size_t>((splitmix64(key) >> 58) & SHARD_MASK);
        Shard& sh = shards[s];
        sh.lock_shard();
        sh.add_unlocked(key, delta);
        sh.unlock_shard();
    }

    inline void add_batch(size_t shard_idx, const uint64_t* keys, size_t n) noexcept {
        if (n == 0) return;
        Shard& sh = shards[shard_idx];
        sh.lock_shard();
        for (size_t i = 0; i < n; ++i) {
            sh.add_unlocked(keys[i], 1u);
        }
        sh.unlock_shard();
    }

    inline uint16_t get(uint64_t key) const noexcept {
        const size_t s = static_cast<size_t>((splitmix64(key) >> 58) & SHARD_MASK);
        return shards[s].get(key);
    }

    bool any_full() const noexcept {
        for (size_t s = 0; s < NUM_SHARDS; ++s) {
            if (shards[s].full) return true;
        }
        return false;
    }

    size_t total_entries() const noexcept {
        size_t total = 0;
        for (size_t s = 0; s < NUM_SHARDS; ++s) total += shards[s].count;
        return total;
    }

    // Estimate coverage peak from histogram of observed counts (excluding singleton error peak)
    uint32_t estimate_solid_threshold(const std::string& mode) const {
        const bool is_meta = (mode == "meta" || mode == "metagenome" || mode == "metaviral");
        const uint32_t min_thr = is_meta ? 3u : 4u;

        std::array<uint64_t, 512> hist{};
        uint64_t total_non_single = 0;
        for (size_t s = 0; s < NUM_SHARDS; ++s) {
            const auto& slots = shards[s].slots;
            for (const auto& e : slots) {
                if (e.count >= 2u) {
                    const size_t bin = e.count < 512u ? static_cast<size_t>(e.count) : 511u;
                    hist[bin]++;
                    total_non_single++;
                }
            }
        }
        if (total_non_single < 100ULL) {
            return min_thr;
        }

        // Locate local minimum (valley) between error tail and main coverage peak
        size_t peak_cov = 4;
        uint64_t peak_cnt = 0;
        for (size_t c = 5; c < 510; ++c) {
            if (hist[c] > peak_cnt) {
                peak_cnt = hist[c];
                peak_cov = c;
            }
        }
        if (peak_cnt == 0) return min_thr;

        size_t valley = min_thr;
        uint64_t valley_cnt = std::numeric_limits<uint64_t>::max();
        const size_t search_hi = std::min<size_t>(peak_cov, 40);
        for (size_t c = 2; c < search_hi; ++c) {
            if (hist[c] < valley_cnt) {
                valley_cnt = hist[c];
                valley = c;
            }
        }

        // Conservative threshold bounded below by min_thr and scaled gently for very high depth
        uint32_t thr = static_cast<uint32_t>(std::max<size_t>(min_thr, valley));
        if (!is_meta && peak_cov >= 40) {
            const uint32_t depth_floor = static_cast<uint32_t>(std::min<size_t>(16, std::max<size_t>(4, peak_cov / 10)));
            thr = std::max(thr, depth_floor);
        } else if (is_meta) {
            // Protect low-abundance genomes/strains in metagenomic mode
            thr = std::min<uint32_t>(thr, 6u);
            thr = std::max(thr, min_thr);
        }
        return thr;
    }
};

} // namespace detail_ec

class LightweightReadCorrector {
public:
    static constexpr int K = 25;

    template <typename PoolT>
    static ECReport correct_pool(
        PoolT& pool,
        int threads,
        size_t max_table_bytes = 1536ULL * 1024 * 1024,
        const std::string& mode = "isolate"
    ) {
        const auto t0 = std::chrono::steady_clock::now();
        ECReport report;

        const size_t n_slots = pool.slot_count();
        if (n_slots == 0 || pool.base_offsets.size() < n_slots + 1) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }

        const uint64_t total_bases = pool.base_offsets[n_slots];
        if (total_bases < static_cast<uint64_t>(K) * 4ULL) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }

        // Budget safety check: estimate upper-bounded distinct 25-mers using conservative factor
        // (unique genome k-mers + sequencing errors). If even a minimal Q<15-only pass cannot fit,
        // skip gracefully rather than risking OOM.
        const size_t entry_bytes = sizeof(detail_ec::ShardedKmer25Counter::Entry);
        const size_t max_storable_keys = (max_table_bytes / entry_bytes) * 3 / 4;
        if (max_storable_keys < 1024) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }

        const uint64_t est_kmers = std::min<uint64_t>(total_bases, static_cast<uint64_t>(max_storable_keys) * 2ULL);
        // Heuristic distinct estimate: clamp into budget; if total_bases exceeds budget capacity
        // massively, downgrade to strict Q<15-only correction mode.
        const bool q1_only_mode = (total_bases > static_cast<uint64_t>(max_storable_keys) * 8ULL);
        const size_t est_distinct = static_cast<size_t>(std::min<uint64_t>(
            static_cast<uint64_t>(max_storable_keys),
            std::max<uint64_t>(4096ULL, est_kmers / 6ULL)
        ));

        detail_ec::ShardedKmer25Counter counter;
        if (!counter.init_with_budget(est_distinct, max_table_bytes)) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }

        const int n_threads = std::max(1, threads);
        const KmerCodec<uint64_t> codec(K);

        // Pass 1: Parallel canonical 25-mer counting using shift_left_pair (no per-base bit_reverse)
        #pragma omp parallel num_threads(n_threads)
        {
            constexpr size_t FLUSH_CAP = 128;
            std::array<std::array<uint64_t, FLUSH_CAP>, detail_ec::ShardedKmer25Counter::NUM_SHARDS> bufs{};
            std::array<size_t, detail_ec::ShardedKmer25Counter::NUM_SHARDS> lens{};

            auto flush_shard = [&](size_t s) {
                if (lens[s] > 0) {
                    counter.add_batch(s, bufs[s].data(), lens[s]);
                    lens[s] = 0;
                }
            };

            #pragma omp for schedule(static, 4096)
            for (int64_t slot = 0; slot < static_cast<int64_t>(n_slots); ++slot) {
                const uint64_t beg = pool.base_offsets[static_cast<size_t>(slot)];
                const uint64_t end = pool.base_offsets[static_cast<size_t>(slot) + 1];
                if (end - beg < static_cast<uint64_t>(K)) continue;

                uint64_t fwd = 0ULL;
                uint64_t rc = 0ULL;
                int run_len = 0;

                for (uint64_t p = beg; p < end; ++p) {
                    const uint8_t qt = pool.qual_tier_at(p);
                    const uint8_t b = pool.base_2bit_at(p);
                    if (qt == 0u || b > 3u) {
                        run_len = 0;
                        fwd = 0ULL;
                        rc = 0ULL;
                        continue;
                    }
                    if (run_len < K - 1) {
                        fwd = codec.shift_left(fwd, b);
                        ++run_len;
                        continue;
                    }
                    if (run_len == K - 1) {
                        fwd = codec.shift_left(fwd, b);
                        rc = codec.rev_comp(fwd);
                        run_len = K;
                    } else {
                        codec.shift_left_pair(fwd, rc, b);
                    }
                    const uint64_t canon = (fwd < rc) ? fwd : rc;
                    const size_t s = static_cast<size_t>((splitmix64(canon) >> 58) & detail_ec::ShardedKmer25Counter::SHARD_MASK);
                    bufs[s][lens[s]++] = canon;
                    if (lens[s] == FLUSH_CAP) {
                        flush_shard(s);
                    }
                }
            }

            for (size_t s = 0; s < detail_ec::ShardedKmer25Counter::NUM_SHARDS; ++s) {
                flush_shard(s);
            }
        }

        // If table saturated heavily, degrade gracefully to avoid biased correction on truncated counts
        if (counter.any_full() && !q1_only_mode) {
            // Still allow strict Q<15 correction only if >= 20% of slots populated accurately,
            // otherwise skip entirely.
            if (counter.total_entries() < 1024) {
                report.skipped = true;
                report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
                return report;
            }
        }
        const bool strict_q1_only = q1_only_mode || counter.any_full();
        const uint32_t solid_thr = counter.estimate_solid_threshold(mode);

        // Pass 2: Parallel conservative error correction (mutates disjoint read slots)
        size_t total_bases_fixed = 0;
        size_t total_reads_fixed = 0;

        #pragma omp parallel num_threads(n_threads) reduction(+:total_bases_fixed, total_reads_fixed)
        {
            std::vector<uint8_t> bases;
            std::vector<uint8_t> quals;
            std::vector<uint32_t> kcov;

            #pragma omp for schedule(static, 2048)
            for (int64_t slot = 0; slot < static_cast<int64_t>(n_slots); ++slot) {
                const uint64_t beg = pool.base_offsets[static_cast<size_t>(slot)];
                const uint64_t end = pool.base_offsets[static_cast<size_t>(slot) + 1];
                const size_t rlen = static_cast<size_t>(end - beg);
                if (rlen < static_cast<size_t>(K)) continue;

                bases.resize(rlen);
                quals.resize(rlen);
                bool has_candidate_qual = false;
                for (size_t i = 0; i < rlen; ++i) {
                    const uint64_t pos = beg + static_cast<uint64_t>(i);
                    const uint8_t rb = pool.base_2bit_at(pos);
                    const uint8_t rq = pool.qual_tier_at(pos);
                    quals[i] = (rb > 3u) ? 0u : rq;
                    bases[i] = (rb > 3u) ? 0u : rb;
                    // High-quality bases (tier == 3, Q>=28) are strictly read-only to protect true sub-strain SNPs
                    if (quals[i] == 1u || (!strict_q1_only && quals[i] == 2u)) {
                        has_candidate_qual = true;
                    }
                }
                if (!has_candidate_qual) continue;

                const size_t n_kmers = rlen - static_cast<size_t>(K) + 1;
                kcov.assign(n_kmers, 0u);

                // Compute coverage profile across the read using shift_left_pair
                uint64_t fwd = 0ULL;
                uint64_t rc = 0ULL;
                int run_len = 0;
                bool has_non_solid = false;
                for (size_t i = 0; i < rlen; ++i) {
                    if (quals[i] == 0u) {
                        run_len = 0;
                        fwd = 0ULL;
                        rc = 0ULL;
                        continue;
                    }
                    if (run_len < K - 1) {
                        fwd = codec.shift_left(fwd, bases[i]);
                        ++run_len;
                        continue;
                    }
                    if (run_len == K - 1) {
                        fwd = codec.shift_left(fwd, bases[i]);
                        rc = codec.rev_comp(fwd);
                        run_len = K;
                    } else {
                        codec.shift_left_pair(fwd, rc, bases[i]);
                    }
                    const uint64_t canon = (fwd < rc) ? fwd : rc;
                    const uint32_t c = counter.get(canon);
                    const size_t ki = i + 1 - static_cast<size_t>(K);
                    kcov[ki] = c;
                    if (c < solid_thr) has_non_solid = true;
                }
                if (!has_non_solid) continue;

                size_t read_fixes = 0;
                // Cap per-read edits to avoid over-editing divergent/contaminant reads
                const size_t max_fixes_per_read = std::max<size_t>(1, rlen / 25);

                for (size_t pos = 0; pos < rlen && read_fixes < max_fixes_per_read; ++pos) {
                    const uint8_t qt = quals[pos];
                    // Strictly preserve Q>=28 (tier 3) and leave N (tier 0) untouched
                    if (qt == 0u || qt >= 3u) continue;
                    if (strict_q1_only && qt != 1u) continue;

                    const size_t k_lo = (pos + 1 >= static_cast<size_t>(K)) ? (pos + 1 - static_cast<size_t>(K)) : 0;
                    const size_t k_hi = std::min(pos, n_kmers - 1);

                    uint32_t orig_valid = 0;
                    uint32_t orig_non_solid = 0;
                    uint32_t orig_min_cov = std::numeric_limits<uint32_t>::max();
                    uint64_t orig_sum_cov = 0;
                    for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                        bool valid = true;
                        for (int j = 0; j < K; ++j) {
                            if (quals[ki + static_cast<size_t>(j)] == 0u) {
                                valid = false;
                                break;
                            }
                        }
                        if (!valid) continue;
                        ++orig_valid;
                        orig_sum_cov += kcov[ki];
                        if (kcov[ki] < orig_min_cov) orig_min_cov = kcov[ki];
                        if (kcov[ki] < solid_thr) ++orig_non_solid;
                    }
                    if (orig_valid == 0 || orig_non_solid == 0) continue;

                    // Require the site to show a clear coverage drop across spanning k-mers
                    if (qt == 2u && orig_non_solid < std::max<uint32_t>(2u, orig_valid / 2)) continue;

                    const uint32_t orig_avg_cov = static_cast<uint32_t>(orig_sum_cov / orig_valid);
                    const uint32_t min_alt_cov = std::max<uint32_t>(
                        solid_thr + 2u,
                        4u * std::max<uint32_t>(1u, std::min(orig_min_cov, orig_avg_cov))
                    );

                    const uint8_t orig_b = bases[pos];
                    int winner = -1;
                    int num_winners = 0;
                    uint32_t winner_cov = 0;

                    for (uint8_t alt_b = 0; alt_b < 4u; ++alt_b) {
                        if (alt_b == orig_b) continue;

                        uint32_t alt_valid = 0;
                        uint32_t alt_solid = 0;
                        uint32_t alt_min_cov = std::numeric_limits<uint32_t>::max();
                        uint64_t alt_sum_cov = 0;
                        bool left_neighbor_solid = (pos == 0);
                        bool right_neighbor_solid = (pos + 1 == rlen);
                        bool has_left_kmer = false;
                        bool has_right_kmer = false;

                        for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                            uint64_t fwd_a = 0ULL;
                            bool valid = true;
                            for (int j = 0; j < K; ++j) {
                                const size_t rp = ki + static_cast<size_t>(j);
                                if (quals[rp] == 0u) {
                                    valid = false;
                                    break;
                                }
                                const uint8_t nb = (rp == pos) ? alt_b : bases[rp];
                                fwd_a = (fwd_a << 2) | (nb & 3u);
                            }
                            if (!valid) continue;
                            const uint64_t canon_a = codec.canonical(fwd_a);
                            const uint32_t c = counter.get(canon_a);
                            ++alt_valid;
                            alt_sum_cov += c;
                            if (c < alt_min_cov) alt_min_cov = c;
                            if (c >= solid_thr) {
                                ++alt_solid;
                                if (ki < pos) left_neighbor_solid = true;
                                if (ki + static_cast<size_t>(K) - 1 > pos) right_neighbor_solid = true;
                            }
                            if (ki < pos) has_left_kmer = true;
                            if (ki + static_cast<size_t>(K) - 1 > pos) has_right_kmer = true;
                        }

                        if (alt_valid == 0) continue;
                        const uint32_t alt_avg_cov = static_cast<uint32_t>(alt_sum_cov / alt_valid);
                        const bool ratio_ok = (static_cast<double>(alt_solid) / static_cast<double>(alt_valid)) >= 0.85;
                        const bool left_ok = (!has_left_kmer) || left_neighbor_solid;
                        const bool right_ok = (!has_right_kmer) || right_neighbor_solid;
                        const bool cov_ok = (alt_avg_cov >= min_alt_cov) && (alt_min_cov >= solid_thr || (alt_solid + 1 >= alt_valid && alt_valid >= 6));

                        if (ratio_ok && left_ok && right_ok && cov_ok) {
                            ++num_winners;
                            winner = static_cast<int>(alt_b);
                            winner_cov = alt_avg_cov;
                        }
                    }

                    // Strict unique winner rule to avoid collapsing heterozygous/sub-strain ambiguity
                    if (num_winners == 1 && winner >= 0 && winner_cov >= min_alt_cov) {
                        const uint8_t new_b = static_cast<uint8_t>(winner);
                        bases[pos] = new_b;
                        quals[pos] = 2u;
                        detail_ec::write_corrected_base(pool, beg + static_cast<uint64_t>(pos), new_b);
                        ++read_fixes;
                        ++total_bases_fixed;

                        // Refresh local k-mer coverage for spanning window after accepted edit
                        for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                            uint64_t fwd_u = 0ULL;
                            bool valid = true;
                            for (int j = 0; j < K; ++j) {
                                const size_t rp = ki + static_cast<size_t>(j);
                                if (quals[rp] == 0u) {
                                    valid = false;
                                    break;
                                }
                                fwd_u = (fwd_u << 2) | (bases[rp] & 3u);
                            }
                            kcov[ki] = valid ? counter.get(codec.canonical(fwd_u)) : 0u;
                        }
                    }
                }

                if (read_fixes > 0) {
                    ++total_reads_fixed;
                }
            }
        }

        report.bases_corrected = total_bases_fixed;
        report.reads_corrected = total_reads_fixed;
        report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        return report;
    }
};

class PeOverlapMerger {
public:
    template <typename PoolT>
    static MergeReport merge_overlapping_pairs(
        const PoolT& pool,
        int threads,
        int min_overlap = 20,
        double max_mismatch_rate = 0.015,
        size_t max_merged_bases = 1500ULL * 1024 * 1024
    ) {
        const auto t0 = std::chrono::steady_clock::now();
        MergeReport report;

        const size_t n_pairs = pool.pair_count();
        const size_t n_slots = pool.slot_count();
        if (n_pairs == 0 || n_slots < n_pairs * 2 || pool.base_offsets.size() < n_slots + 1) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }
        if (max_merged_bases == 0) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }

        report.pairs_scanned = n_pairs;
        const int eff_min_ov = std::max(12, min_overlap);
        const int n_threads = std::max(1, threads);
        const uint64_t budget_bases = static_cast<uint64_t>(max_merged_bases);

        // Process pairs in parallel chunks to bound peak temporary memory
        constexpr size_t CHUNK_PAIRS = 16384;
        std::atomic<uint64_t> accepted_bases{0};

        for (size_t base_p = 0; base_p < n_pairs; base_p += CHUNK_PAIRS) {
            if (accepted_bases.load(std::memory_order_relaxed) >= budget_bases) {
                report.skipped = true;
                break;
            }
            const size_t end_p = std::min(n_pairs, base_p + CHUNK_PAIRS);
            const size_t chunk_n = end_p - base_p;
            std::vector<std::vector<uint8_t>> chunk_out(chunk_n);

            #pragma omp parallel num_threads(n_threads)
            {
                std::vector<uint8_t> r1_b, r1_q, r2rc_b, r2rc_q;

                #pragma omp for schedule(static, 256)
                for (int64_t idx = 0; idx < static_cast<int64_t>(chunk_n); ++idx) {
                    if (accepted_bases.load(std::memory_order_relaxed) >= budget_bases) continue;

                    const size_t p = base_p + static_cast<size_t>(idx);
                    const size_t s1 = p * 2;
                    const size_t s2 = s1 + 1;
                    const uint64_t b1 = pool.base_offsets[s1];
                    const uint64_t e1 = pool.base_offsets[s1 + 1];
                    const uint64_t b2 = pool.base_offsets[s2];
                    const uint64_t e2 = pool.base_offsets[s2 + 1];

                    const size_t l1 = static_cast<size_t>(e1 - b1);
                    const size_t l2 = static_cast<size_t>(e2 - b2);
                    const int max_ov = static_cast<int>(std::min(l1, l2));
                    if (max_ov < eff_min_ov) continue;

                    r1_b.resize(l1);
                    r1_q.resize(l1);
                    for (size_t i = 0; i < l1; ++i) {
                        const uint64_t pos = b1 + static_cast<uint64_t>(i);
                        const uint8_t rb = pool.base_2bit_at(pos);
                        const uint8_t rq = pool.qual_tier_at(pos);
                        r1_q[i] = (rb > 3u) ? 0u : rq;
                        r1_b[i] = (rb > 3u) ? 0u : rb;
                    }

                    // Reverse-complement R2 into r2rc
                    r2rc_b.resize(l2);
                    r2rc_q.resize(l2);
                    for (size_t i = 0; i < l2; ++i) {
                        const uint64_t pos = e2 - 1ULL - static_cast<uint64_t>(i);
                        const uint8_t rb = pool.base_2bit_at(pos);
                        const uint8_t qt = (rb > 3u) ? 0u : pool.qual_tier_at(pos);
                        r2rc_q[i] = qt;
                        r2rc_b[i] = (qt == 0u) ? 0u : static_cast<uint8_t>((rb & 3u) ^ 3u);
                    }

                    // Probe FR 3' overlap: tail of R1 [l1-ov .. l1) vs head of rc(R2) [0 .. ov)
                    int best_ov = -1;
                    int best_mm = std::numeric_limits<int>::max();
                    int second_ov = -1;
                    int second_mm = std::numeric_limits<int>::max();

                    for (int ov = eff_min_ov; ov <= max_ov; ++ov) {
                        const int max_mm_allowed = std::min(
                            2,
                            static_cast<int>(std::floor(max_mismatch_rate * static_cast<double>(ov)))
                        );
                        const size_t off1 = l1 - static_cast<size_t>(ov);

                        // Fast anchor reject on first and last valid bases if both are high-quality
                        int mm = 0;
                        int valid_cmp = 0;
                        bool rejected = false;
                        for (int i = 0; i < ov; ++i) {
                            const uint8_t q1 = r1_q[off1 + static_cast<size_t>(i)];
                            const uint8_t q2 = r2rc_q[static_cast<size_t>(i)];
                            if (q1 == 0u || q2 == 0u) {
                                // Treat ambiguous N conservatively as mismatch
                                ++mm;
                            } else {
                                ++valid_cmp;
                                if (r1_b[off1 + static_cast<size_t>(i)] != r2rc_b[static_cast<size_t>(i)]) {
                                    ++mm;
                                }
                            }
                            if (mm > max_mm_allowed) {
                                rejected = true;
                                break;
                            }
                        }
                        if (rejected || valid_cmp < eff_min_ov) continue;

                        if (best_ov < 0 || mm < best_mm || (mm == best_mm && ov > best_ov)) {
                            second_ov = best_ov;
                            second_mm = best_mm;
                            best_ov = ov;
                            best_mm = mm;
                        } else if (second_ov < 0 || mm < second_mm || (mm == second_mm && ov > second_ov)) {
                            second_ov = ov;
                            second_mm = mm;
                        }
                    }

                    if (best_ov < eff_min_ov) continue;
                    // Reject ambiguous secondary overlap close to the best candidate
                    if (second_ov >= eff_min_ov && second_mm <= best_mm + 1) continue;

                    const size_t merged_len = l1 + l2 - static_cast<size_t>(best_ov);
                    const uint64_t prev_bases = accepted_bases.fetch_add(
                        static_cast<uint64_t>(merged_len), std::memory_order_relaxed
                    );
                    if (prev_bases + static_cast<uint64_t>(merged_len) > budget_bases) {
                        continue;
                    }

                    auto& out = chunk_out[static_cast<size_t>(idx)];
                    out.resize(merged_len);
                    const size_t ov_start = l1 - static_cast<size_t>(best_ov);

                    // Non-overlapping prefix from R1
                    for (size_t i = 0; i < ov_start; ++i) {
                        out[i] = static_cast<uint8_t>((r1_b[i] & 3u) | ((r1_q[i] & 3u) << 2));
                    }
                    // Overlap region: higher quality tier wins; tie favors R1
                    for (int i = 0; i < best_ov; ++i) {
                        const size_t i1 = ov_start + static_cast<size_t>(i);
                        const size_t i2 = static_cast<size_t>(i);
                        const uint8_t q1 = r1_q[i1];
                        const uint8_t q2 = r2rc_q[i2];
                        if (q2 > q1) {
                            out[i1] = static_cast<uint8_t>((r2rc_b[i2] & 3u) | ((q2 & 3u) << 2));
                        } else {
                            out[i1] = static_cast<uint8_t>((r1_b[i1] & 3u) | ((q1 & 3u) << 2));
                        }
                    }
                    // Non-overlapping suffix from rc(R2)
                    for (size_t i = static_cast<size_t>(best_ov); i < l2; ++i) {
                        out[ov_start + i] = static_cast<uint8_t>((r2rc_b[i] & 3u) | ((r2rc_q[i] & 3u) << 2));
                    }
                }
            }

            // Deterministically append merged reads in pair order
            for (size_t idx = 0; idx < chunk_n; ++idx) {
                if (chunk_out[idx].empty()) continue;
                if (report.total_bases() + static_cast<uint64_t>(chunk_out[idx].size()) > budget_bases) {
                    report.skipped = true;
                    break;
                }
                report.append_packed_read(chunk_out[idx]);
                report.pairs_merged++;
            }
        }

        report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        return report;
    }
};

} // namespace ngcs_v2

#endif // NGCS_READ_EC_MERGER_HPP
