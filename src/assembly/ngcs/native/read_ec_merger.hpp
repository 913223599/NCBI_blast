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
#include <memory>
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

inline int msb_index_u32(uint32_t v) noexcept {
    int idx = 0;
    while (v > 1u) {
        v >>= 1;
        ++idx;
    }
    return idx;
}

// 64-shard compact SoA open-addressing table mapping canonical 25-mer (uint64_t) -> uint16_t count,
// fronted by a lock-free per-shard 1-bit word-blocked Bloom filter (single atomic fetch_or).
// SoA layout eliminates the 6B/slot struct padding (10B/slot vs 16B/slot).
// Empty slot sentinel: counts[i] == 0. Fixed capacity allocated up front to respect memory budget.
class ShardedKmer25Counter {
public:
    static constexpr size_t NUM_SHARDS = 64;
    static constexpr size_t SHARD_MASK = NUM_SHARDS - 1;
    static constexpr uint16_t MAX_COUNT = 65535u;
    static constexpr size_t BYTES_PER_SLOT = sizeof(uint64_t) + sizeof(uint16_t);

    // Retained for backward compatibility of sizeof queries by callers
    struct Entry {
        uint64_t key = 0ULL;
        uint16_t count = 0u;
    };

    struct Shard {
        std::vector<uint64_t> keys;
        std::vector<uint16_t> counts;
        std::unique_ptr<std::atomic<uint64_t>[]> bloom_words;
        size_t bloom_word_mask = 0;
        bool bloom_enabled = false;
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

        void init(size_t cap_pow2, size_t bloom_words_pow2) {
            keys.assign(cap_pow2, 0ULL);
            counts.assign(cap_pow2, 0u);
            mask = cap_pow2 - 1;
            count = 0;
            full = false;
            if (bloom_words_pow2 > 0) {
                bloom_words = std::make_unique<std::atomic<uint64_t>[]>(bloom_words_pow2);
                for (size_t i = 0; i < bloom_words_pow2; ++i) {
                    bloom_words[i].store(0ULL, std::memory_order_relaxed);
                }
                bloom_word_mask = bloom_words_pow2 - 1;
                bloom_enabled = true;
            } else {
                bloom_words.reset();
                bloom_word_mask = 0;
                bloom_enabled = false;
            }
        }

        // Single-atomic word-blocked 2-bit Bloom check+set.
        // Returns true if both bits were already set (likely seen before).
        inline bool bloom_seen_before(uint64_t h) noexcept {
            if (!bloom_enabled) return true;
            const size_t wi = static_cast<size_t>(h >> 16) & bloom_word_mask;
            const uint32_t b0 = static_cast<uint32_t>(h & 63ULL);
            uint32_t b1 = static_cast<uint32_t>((h >> 6) & 63ULL);
            if (b1 == b0) b1 = (b0 + 17u) & 63u;
            const uint64_t bmask = (1ULL << b0) | (1ULL << b1);
            const uint64_t prev = bloom_words[wi].fetch_or(bmask, std::memory_order_relaxed);
            return (prev & bmask) == bmask;
        }

        // When post_bloom=true, the first occurrence was filtered out by Bloom, so inserting
        // into an empty slot records count = delta + 1 (exact for delta == 1 -> 2).
        inline void add_unlocked(uint64_t key, uint16_t delta, bool post_bloom = false) noexcept {
            if (keys.empty() || delta == 0u) return;
            const size_t max_items = (keys.size() * 3) / 4;
            const uint64_t h = splitmix64(key);
            size_t idx = static_cast<size_t>(h) & mask;
            for (size_t probe = 0; probe < 128 && probe < keys.size(); ++probe) {
                const uint16_t cur = counts[idx];
                if (cur == 0u) {
                    if (count >= max_items) {
                        full = true;
                        return;
                    }
                    keys[idx] = key;
                    const uint32_t init_cnt = static_cast<uint32_t>(delta) + (post_bloom ? 1u : 0u);
                    counts[idx] = init_cnt > MAX_COUNT ? MAX_COUNT : static_cast<uint16_t>(init_cnt);
                    ++count;
                    return;
                }
                if (keys[idx] == key) {
                    const uint32_t sum = static_cast<uint32_t>(cur) + static_cast<uint32_t>(delta);
                    counts[idx] = sum > MAX_COUNT ? MAX_COUNT : static_cast<uint16_t>(sum);
                    return;
                }
                idx = (idx + 1) & mask;
            }
            full = true;
        }

        inline uint16_t get(uint64_t key) const noexcept {
            if (keys.empty()) return 0u;
            const uint64_t h = splitmix64(key);
            size_t idx = static_cast<size_t>(h) & mask;
            for (size_t probe = 0; probe < 128 && probe < keys.size(); ++probe) {
                const uint16_t cur = counts[idx];
                if (cur == 0u) return 0u;
                if (keys[idx] == key) return cur;
                idx = (idx + 1) & mask;
            }
            return 0u;
        }
    };

    static_assert(sizeof(Entry) <= 16, "Compact k-mer counter entry must stay <= 16 bytes");

    std::array<Shard, NUM_SHARDS> shards;
    size_t total_slots = 0;
    size_t total_bloom_bytes = 0;
    bool bloom_active = false;

    bool init_with_budget(
        size_t est_distinct_kmers,
        size_t max_table_bytes,
        bool enable_bloom = true,
        size_t est_total_kmers = 0
    ) {
        if (max_table_bytes < NUM_SHARDS * 16ULL * BYTES_PER_SLOT) {
            return false;
        }

        // Reserve up to ~20% of budget (capped at 256 MiB) for the per-shard 1-bit Bloom pre-filter.
        size_t bloom_words_per_shard = 0;
        size_t reserved_bloom_bytes = 0;
        if (enable_bloom && max_table_bytes >= NUM_SHARDS * (16ULL * BYTES_PER_SLOT + 64ULL)) {
            const size_t max_bloom_bytes = std::min<size_t>(max_table_bytes / 5, 256ULL * 1024 * 1024);
            const size_t max_words_per_shard = floor_pow2((max_bloom_bytes / sizeof(uint64_t)) / NUM_SHARDS);
            const size_t ref_kmers = (est_total_kmers > 0) ? est_total_kmers : std::max<size_t>(4096, est_distinct_kmers * 4);
            // Target ~8 bits/expected-distinct-error-kmer for low 2-bit word-blocked FPR
            const size_t desired_bits = std::max<size_t>(NUM_SHARDS * 512ULL, ref_kmers);
            const size_t desired_words_per_shard = ceil_pow2((desired_bits / 64ULL + NUM_SHARDS - 1) / NUM_SHARDS);
            bloom_words_per_shard = std::min(desired_words_per_shard, max_words_per_shard);
            if (bloom_words_per_shard < 8) {
                bloom_words_per_shard = 0;
            } else {
                reserved_bloom_bytes = bloom_words_per_shard * sizeof(uint64_t) * NUM_SHARDS;
            }
        }

        const size_t table_bytes = max_table_bytes - reserved_bloom_bytes;
        const size_t max_total_slots = table_bytes / BYTES_PER_SLOT;
        const size_t max_per_shard = floor_pow2(max_total_slots / NUM_SHARDS);
        if (max_per_shard < 16) return false;

        // Target load factor <= 0.65 (allocate ~1.6x estimated distinct keys)
        const size_t est_slots = static_cast<size_t>(std::ceil(static_cast<double>(est_distinct_kmers) * 1.6));
        const size_t desired_per_shard = ceil_pow2(std::max<size_t>(16, (est_slots + NUM_SHARDS - 1) / NUM_SHARDS));
        const size_t per_shard = std::min(desired_per_shard, max_per_shard);

        for (size_t s = 0; s < NUM_SHARDS; ++s) {
            shards[s].init(per_shard, bloom_words_per_shard);
        }
        total_slots = per_shard * NUM_SHARDS;
        total_bloom_bytes = reserved_bloom_bytes;
        bloom_active = (bloom_words_per_shard > 0);
        return true;
    }

    inline bool bloom_seen_before(size_t shard_idx, uint64_t key_hash) noexcept {
        return shards[shard_idx].bloom_seen_before(key_hash);
    }

    inline void add(uint64_t key, uint16_t delta) noexcept {
        const size_t s = static_cast<size_t>((splitmix64(key) >> 58) & SHARD_MASK);
        Shard& sh = shards[s];
        sh.lock_shard();
        sh.add_unlocked(key, delta, false);
        sh.unlock_shard();
    }

    inline void add_batch(size_t shard_idx, const uint64_t* keys, size_t n, bool post_bloom = false) noexcept {
        if (n == 0) return;
        Shard& sh = shards[shard_idx];
        sh.lock_shard();
        for (size_t i = 0; i < n; ++i) {
            sh.add_unlocked(keys[i], 1u, post_bloom);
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

    // Estimate coverage peak from exact histogram [2..511] plus separate log-sub-binned
    // overflow histogram [512..65535] so ultra-high-depth overflow never collapses into hist[511].
    uint32_t estimate_solid_threshold(const std::string& mode) const {
        const bool is_meta = (mode == "meta" || mode == "metagenome" || mode == "metaviral");
        const uint32_t min_thr = is_meta ? 3u : 4u;

        // Exact counts for c in [2..511]
        std::array<uint64_t, 512> hist{};
        // Log-sub-bins for c in [512..65535]: 7 octaves (2^9..2^15) x 4 linear sub-bins = 28 bins
        constexpr size_t LOG_OCTAVE_BASE = 9u;
        constexpr size_t LOG_SUB_BINS = 28u;
        std::array<uint64_t, LOG_SUB_BINS> log_cnt{};
        std::array<uint64_t, LOG_SUB_BINS> log_sum{};
        uint64_t total_non_single = 0;
        uint64_t overflow_cnt = 0;

        for (size_t s = 0; s < NUM_SHARDS; ++s) {
            const auto& counts = shards[s].counts;
            for (const uint16_t c : counts) {
                if (c < 2u) continue;
                total_non_single++;
                if (c < 512u) {
                    hist[static_cast<size_t>(c)]++;
                } else {
                    overflow_cnt++;
                    const int msb = msb_index_u32(static_cast<uint32_t>(c)); // in [9..15]
                    const size_t oct = static_cast<size_t>(std::clamp(msb - static_cast<int>(LOG_OCTAVE_BASE), 0, 6));
                    const size_t sub = static_cast<size_t>((static_cast<uint32_t>(c) >> (msb - 2)) & 3u);
                    const size_t bi = oct * 4u + sub;
                    log_cnt[bi]++;
                    log_sum[bi] += static_cast<uint64_t>(c);
                }
            }
        }
        if (total_non_single < 100ULL) {
            return min_thr;
        }

        // Find density peak in exact linear region [5..511]
        size_t lin_peak_cov = 0;
        double lin_peak_density = 0.0;
        for (size_t c = 5; c < 512; ++c) {
            const double d = static_cast<double>(hist[c]);
            if (d > lin_peak_density) {
                lin_peak_density = d;
                lin_peak_cov = c;
            }
        }

        // Find density peak in overflow log-sub-binned region [512..65535]
        size_t ov_peak_cov = 0;
        double ov_peak_density = 0.0;
        for (size_t bi = 0; bi < LOG_SUB_BINS; ++bi) {
            if (log_cnt[bi] == 0u) continue;
            const size_t oct = bi / 4u;
            const double width = static_cast<double>(1ULL << (LOG_OCTAVE_BASE + oct - 2u));
            const double d = static_cast<double>(log_cnt[bi]) / width;
            if (d > ov_peak_density) {
                ov_peak_density = d;
                ov_peak_cov = static_cast<size_t>(log_sum[bi] / log_cnt[bi]);
            }
        }

        // Choose true main peak; overflow only wins if it carries substantial mass (not a small repeat tail)
        size_t peak_cov = lin_peak_cov;
        bool peak_from_overflow = false;
        if (lin_peak_density == 0.0) {
            if (ov_peak_cov > 0) {
                peak_cov = ov_peak_cov;
                peak_from_overflow = true;
            } else {
                return min_thr;
            }
        } else if (overflow_cnt * 2ULL >= total_non_single && ov_peak_cov > 0) {
            // Ultra-high-depth dataset where majority of solid k-mers exceed 511x
            peak_cov = ov_peak_cov;
            peak_from_overflow = true;
        }

        if (peak_cov < 5u) return min_thr;

        // Locate local minimum (valley) between error tail and main coverage peak
        size_t valley = min_thr;
        uint64_t valley_cnt = std::numeric_limits<uint64_t>::max();
        const size_t search_hi = std::min<size_t>(peak_cov, 40);
        for (size_t c = 2; c < search_hi; ++c) {
            if (hist[c] < valley_cnt) {
                valley_cnt = hist[c];
                valley = c;
            }
        }

        uint32_t thr = static_cast<uint32_t>(std::max<size_t>(min_thr, valley));
        if (!is_meta && peak_cov >= 40) {
            // Cap depth_floor cleanly and never let overflow bucket inflate it to an artificial cliff
            const size_t capped_peak = peak_from_overflow ? std::min<size_t>(lin_peak_cov > 0 ? lin_peak_cov : 80u, 120u) : peak_cov;
            const uint32_t depth_floor = static_cast<uint32_t>(std::min<size_t>(16, std::max<size_t>(4, capped_peak / 10)));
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

        // Budget safety check using compact 10B/slot SoA layout (~80% table + ~20% Bloom).
        // If even a minimal Q<15-only pass cannot fit, skip gracefully rather than risking OOM.
        const size_t slot_bytes = detail_ec::ShardedKmer25Counter::BYTES_PER_SLOT;
        const size_t table_budget_est = max_table_bytes - std::min<size_t>(max_table_bytes / 5, 256ULL * 1024 * 1024);
        const size_t max_storable_keys = (table_budget_est / slot_bytes) * 3 / 4;
        if (max_storable_keys < 1024) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }

        const uint64_t est_kmers = std::min<uint64_t>(total_bases, static_cast<uint64_t>(max_storable_keys) * 4ULL);
        // Heuristic distinct estimate: clamp into budget; if total_bases exceeds budget capacity
        // massively, downgrade to strict Q<15-only correction mode.
        const bool q1_only_mode = (total_bases > static_cast<uint64_t>(max_storable_keys) * 16ULL);
        const size_t est_distinct = static_cast<size_t>(std::min<uint64_t>(
            static_cast<uint64_t>(max_storable_keys),
            std::max<uint64_t>(4096ULL, est_kmers / 6ULL)
        ));

        detail_ec::ShardedKmer25Counter counter;
        if (!counter.init_with_budget(
                est_distinct,
                max_table_bytes,
                /*enable_bloom=*/true,
                static_cast<size_t>(std::min<uint64_t>(total_bases, (max_table_bytes / 5) * 8ULL)))) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }
        const bool use_bloom = counter.bloom_active;

        const int n_threads = std::max(1, threads);
        const KmerCodec<uint64_t> codec(K);

        // Pass 1: Parallel canonical 25-mer counting.
        // Quality gate skips Q<15 (qt <= 1) k-mers; single-atomic Bloom intercepts first-seen singletons.
        #pragma omp parallel num_threads(n_threads)
        {
            constexpr size_t FLUSH_CAP = 128;
            std::array<std::array<uint64_t, FLUSH_CAP>, detail_ec::ShardedKmer25Counter::NUM_SHARDS> bufs{};
            std::array<size_t, detail_ec::ShardedKmer25Counter::NUM_SHARDS> lens{};

            auto flush_shard = [&](size_t s) {
                if (lens[s] > 0) {
                    counter.add_batch(s, bufs[s].data(), lens[s], use_bloom);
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
                    // Skip N (qt == 0) and Q<15 noise bases (qt == 1) so error k-mers do not pollute counter
                    if (qt <= 1u || b > 3u) {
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
                    const uint64_t h = splitmix64(canon);
                    const size_t s = static_cast<size_t>((h >> 58) & detail_ec::ShardedKmer25Counter::SHARD_MASK);
                    if (use_bloom && !counter.bloom_seen_before(s, h)) {
                        continue;
                    }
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
        const bool is_meta = (mode == "metagenome" || mode == "meta");
        const bool allow_isolate_sys_err = (!is_meta && !strict_q1_only);
        const uint32_t solid_thr = counter.estimate_solid_threshold(mode);

        // Pass 2: Parallel conservative error correction (mutates disjoint read slots)
        size_t total_bases_fixed = 0;
        size_t total_reads_fixed = 0;

        #pragma omp parallel num_threads(n_threads) reduction(+:total_bases_fixed, total_reads_fixed)
        {
            std::vector<uint8_t> bases;
            std::vector<uint8_t> quals;
            std::vector<uint32_t> kcov;
            std::vector<uint64_t> kfwd;
            std::vector<uint64_t> krc;
            std::vector<uint8_t> kvalid;

            #pragma omp for schedule(static, 2048)
            for (int64_t slot = 0; slot < static_cast<int64_t>(n_slots); ++slot) {
                const uint64_t beg = pool.base_offsets[static_cast<size_t>(slot)];
                const uint64_t end = pool.base_offsets[static_cast<size_t>(slot) + 1];
                const size_t rlen = static_cast<size_t>(end - beg);
                if (rlen < static_cast<size_t>(K)) continue;

                bases.resize(rlen);
                quals.resize(rlen);
                // Fast quality check: only low/mid-quality bases set has_candidate_qual so
                // allow_isolate_sys_err does not disable fast skipping on clean Q>=28 reads.
                bool has_candidate_qual = false;
                for (size_t i = 0; i < rlen; ++i) {
                    const uint64_t pos = beg + static_cast<uint64_t>(i);
                    const uint8_t rb = pool.base_2bit_at(pos);
                    const uint8_t rq = pool.qual_tier_at(pos);
                    quals[i] = (rb > 3u) ? 0u : rq;
                    bases[i] = (rb > 3u) ? 0u : rb;
                    if (quals[i] == 1u || (!strict_q1_only && quals[i] == 2u)) {
                        has_candidate_qual = true;
                    }
                }
                if (!has_candidate_qual && !allow_isolate_sys_err) continue;

                const size_t n_kmers = rlen - static_cast<size_t>(K) + 1;
                kcov.assign(n_kmers, 0u);
                kfwd.resize(n_kmers);
                krc.resize(n_kmers);
                kvalid.assign(n_kmers, 0u);

                // Compute coverage profile and cache (fwd, rc) for O(1) XOR mutation probing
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
                    kfwd[ki] = fwd;
                    krc[ki] = rc;
                    kvalid[ki] = 1u;
                    kcov[ki] = c;
                    if (c < solid_thr) has_non_solid = true;
                }
                if (!has_non_solid) continue;

                // Conservative local-complexity / homopolymer guard for high-Q systematic error rewrites
                auto is_sys_err_context_safe = [&](size_t pos, uint8_t alt_b) noexcept -> bool {
                    const size_t w_lo = (pos >= static_cast<size_t>(K - 1)) ? (pos - static_cast<size_t>(K - 1)) : 0u;
                    const size_t w_hi = std::min(rlen, pos + static_cast<size_t>(K));
                    std::array<uint32_t, 4> bc{};
                    uint32_t w_valid = 0u;
                    for (size_t wp = w_lo; wp < w_hi; ++wp) {
                        if (quals[wp] == 0u) continue;
                        bc[bases[wp] & 3u]++;
                        w_valid++;
                    }
                    if (w_valid < static_cast<uint32_t>(K)) return false;
                    uint32_t max_b = 0u;
                    uint32_t distinct_b = 0u;
                    for (uint32_t c : bc) {
                        if (c > 0u) distinct_b++;
                        if (c > max_b) max_b = c;
                    }
                    // Block extreme low-complexity windows (single-base >= 75% or < 3 base species)
                    if (distinct_b < 3u || max_b * 4u >= w_valid * 3u) return false;

                    // Block homopolymer runs (orig >= 5 bp contiguous or alt creating >= 6 bp run)
                    size_t l_same = 0u, r_same = 0u;
                    for (size_t wp = pos; wp > 0u && quals[wp - 1u] != 0u && bases[wp - 1u] == bases[pos]; --wp) {
                        if (++l_same >= 5u) break;
                    }
                    for (size_t wp = pos + 1u; wp < rlen && quals[wp] != 0u && bases[wp] == bases[pos]; ++wp) {
                        if (++r_same >= 5u) break;
                    }
                    if (l_same + 1u + r_same >= 5u) return false;

                    size_t al_same = 0u, ar_same = 0u;
                    for (size_t wp = pos; wp > 0u && quals[wp - 1u] != 0u && bases[wp - 1u] == alt_b; --wp) {
                        if (++al_same >= 6u) break;
                    }
                    for (size_t wp = pos + 1u; wp < rlen && quals[wp] != 0u && bases[wp] == alt_b; ++wp) {
                        if (++ar_same >= 6u) break;
                    }
                    if (al_same + 1u + ar_same >= 6u) return false;
                    return true;
                };

                size_t read_fixes = 0;
                // Cap per-read edits to avoid over-editing divergent/contaminant reads
                const size_t max_fixes_per_read = std::max<size_t>(1, rlen / 25);

                for (size_t pos = 0; pos < rlen && read_fixes < max_fixes_per_read; ++pos) {
                    const uint8_t qt = quals[pos];
                    if (qt == 0u) continue;
                    if (strict_q1_only && qt != 1u) continue;
                    if (qt >= 3u && !allow_isolate_sys_err) continue;

                    const size_t k_lo = (pos + 1 >= static_cast<size_t>(K)) ? (pos + 1 - static_cast<size_t>(K)) : 0;
                    const size_t k_hi = std::min(pos, n_kmers - 1);

                    // Systematic Q>=28 error guard (isolate only): require solid flanking anchors on both sides
                    if (qt >= 3u) {
                        if (pos == 0 || pos + 1 >= rlen || pos < static_cast<size_t>(K) || pos + 1 >= n_kmers) continue;
                        if (kcov[pos - static_cast<size_t>(K)] < solid_thr || kcov[pos + 1] < solid_thr) continue;
                    }

                    uint32_t orig_valid = 0;
                    uint32_t orig_non_solid = 0;
                    uint32_t orig_min_cov = std::numeric_limits<uint32_t>::max();
                    uint64_t orig_sum_cov = 0;
                    for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                        if (!kvalid[ki]) continue;
                        ++orig_valid;
                        orig_sum_cov += kcov[ki];
                        if (kcov[ki] < orig_min_cov) orig_min_cov = kcov[ki];
                        if (kcov[ki] < solid_thr) ++orig_non_solid;
                    }
                    if (orig_valid == 0 || orig_non_solid == 0) continue;

                    // Require the site to show a clear coverage drop across spanning k-mers
                    if (qt == 2u && orig_non_solid < std::max<uint32_t>(2u, orig_valid / 2)) continue;
                    const uint32_t orig_avg_cov = static_cast<uint32_t>(orig_sum_cov / orig_valid);
                    if (qt >= 3u && (orig_valid < 6u || orig_non_solid != orig_valid || orig_avg_cov > 2u)) continue;

                    const uint32_t min_alt_cov = (qt >= 3u)
                        ? std::max<uint32_t>(std::max<uint32_t>(solid_thr * 2u, 10u), 8u * std::max<uint32_t>(1u, orig_avg_cov))
                        : std::max<uint32_t>(
                            solid_thr + 2u,
                            4u * std::max<uint32_t>(1u, std::min(orig_min_cov, orig_avg_cov))
                        );

                    const uint8_t orig_b = bases[pos];
                    int winner = -1;
                    int num_winners = 0;
                    uint32_t winner_cov = 0;

                    for (uint8_t alt_b = 0; alt_b < 4u; ++alt_b) {
                        if (alt_b == orig_b) continue;
                        if (qt >= 3u && !is_sys_err_context_safe(pos, alt_b)) continue;

                        const uint64_t xor_b = static_cast<uint64_t>(orig_b ^ alt_b);
                        uint32_t alt_valid = 0;
                        uint32_t alt_solid = 0;
                        uint32_t alt_min_cov = std::numeric_limits<uint32_t>::max();
                        uint64_t alt_sum_cov = 0;
                        bool left_neighbor_solid = (pos == 0);
                        bool right_neighbor_solid = (pos + 1 == rlen);
                        bool has_left_kmer = false;
                        bool has_right_kmer = false;

                        for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                            if (!kvalid[ki]) continue;
                            // O(1) 2-bit XOR mutation on cached (fwd, rc)
                            const size_t rel = pos - ki;
                            const uint64_t alt_fwd = kfwd[ki] ^ (xor_b << (2u * (static_cast<size_t>(K - 1) - rel)));
                            const uint64_t alt_rc = krc[ki] ^ (xor_b << (2u * rel));
                            const uint64_t canon_a = (alt_fwd < alt_rc) ? alt_fwd : alt_rc;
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
                        const bool ratio_ok = (qt >= 3u)
                            ? (alt_solid == alt_valid)
                            : ((static_cast<double>(alt_solid) / static_cast<double>(alt_valid)) >= 0.85);
                        const bool left_ok = (!has_left_kmer) || left_neighbor_solid;
                        const bool right_ok = (!has_right_kmer) || right_neighbor_solid;
                        const bool cov_ok = (qt >= 3u)
                            ? (alt_avg_cov >= min_alt_cov && alt_min_cov >= std::max<uint32_t>(solid_thr * 2u, 10u))
                            : ((alt_avg_cov >= min_alt_cov) && (alt_min_cov >= solid_thr || (alt_solid + 1 >= alt_valid && alt_valid >= 6)));

                        if (ratio_ok && left_ok && right_ok && cov_ok) {
                            ++num_winners;
                            winner = static_cast<int>(alt_b);
                            winner_cov = alt_avg_cov;
                        }
                    }

                    // Strict unique winner rule to avoid collapsing heterozygous/sub-strain ambiguity
                    if (num_winners == 1 && winner >= 0 && winner_cov >= min_alt_cov) {
                        const uint8_t new_b = static_cast<uint8_t>(winner);
                        const uint64_t xor_u = static_cast<uint64_t>(orig_b ^ new_b);
                        bases[pos] = new_b;
                        quals[pos] = 2u;
                        detail_ec::write_corrected_base(pool, beg + static_cast<uint64_t>(pos), new_b);
                        ++read_fixes;
                        ++total_bases_fixed;

                        // Refresh cached (fwd, rc) and k-mer coverage in O(1) per spanning k-mer
                        for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                            if (!kvalid[ki]) continue;
                            const size_t rel = pos - ki;
                            kfwd[ki] ^= (xor_u << (2u * (static_cast<size_t>(K - 1) - rel)));
                            krc[ki] ^= (xor_u << (2u * rel));
                            const uint64_t canon_u = (kfwd[ki] < krc[ki]) ? kfwd[ki] : krc[ki];
                            kcov[ki] = counter.get(canon_u);
                        }
                    }
                }

                // Adjacent 2-bp low-quality error correction anchored by flanking solid 25-mers
                if (read_fixes + 2 <= max_fixes_per_read && rlen >= static_cast<size_t>(K + 4)) {
                    for (size_t pos = 1; pos + 2 < rlen && read_fixes + 2 <= max_fixes_per_read; ++pos) {
                        const uint8_t q0 = quals[pos];
                        const uint8_t q1 = quals[pos + 1];
                        const bool q0_ok = (q0 == 1u) || (!strict_q1_only && q0 == 2u);
                        const bool q1_ok = (q1 == 1u) || (!strict_q1_only && q1 == 2u);
                        if (!q0_ok || !q1_ok) continue;
                        if (pos < static_cast<size_t>(K) || pos + 2 >= n_kmers) continue;
                        if (kcov[pos - static_cast<size_t>(K)] < solid_thr || kcov[pos + 2] < solid_thr) continue;

                        const size_t k_lo = pos + 1 - static_cast<size_t>(K);
                        const size_t k_hi = pos + 1;
                        uint32_t orig_valid = 0;
                        uint32_t orig_non_solid = 0;
                        uint32_t orig_min_cov = std::numeric_limits<uint32_t>::max();
                        uint64_t orig_sum_cov = 0;
                        for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                            if (!kvalid[ki]) continue;
                            ++orig_valid;
                            orig_sum_cov += kcov[ki];
                            if (kcov[ki] < orig_min_cov) orig_min_cov = kcov[ki];
                            if (kcov[ki] < solid_thr) ++orig_non_solid;
                        }
                        if (orig_valid < 6u || orig_non_solid != orig_valid) continue;
                        const uint32_t orig_avg_cov = static_cast<uint32_t>(orig_sum_cov / orig_valid);
                        const uint32_t min_alt_cov = std::max<uint32_t>(
                            solid_thr + 2u,
                            4u * std::max<uint32_t>(1u, std::min(orig_min_cov, orig_avg_cov))
                        );

                        const uint8_t orig0 = bases[pos];
                        const uint8_t orig1 = bases[pos + 1];
                        int win_pair = -1;
                        int num_win = 0;
                        uint32_t win_cov = 0;

                        for (uint8_t b0 = 0; b0 < 4u; ++b0) {
                            const uint64_t x0 = static_cast<uint64_t>(orig0 ^ b0);
                            for (uint8_t b1 = 0; b1 < 4u; ++b1) {
                                if (b0 == orig0 && b1 == orig1) continue;
                                const uint64_t x1 = static_cast<uint64_t>(orig1 ^ b1);
                                uint32_t alt_valid = 0, alt_solid = 0;
                                uint64_t alt_sum_cov = 0;
                                bool l_ok = false, r_ok = false;
                                for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                                    if (!kvalid[ki]) continue;
                                    uint64_t alt_fwd = kfwd[ki];
                                    uint64_t alt_rc = krc[ki];
                                    if (pos >= ki && pos < ki + static_cast<size_t>(K)) {
                                        const size_t rel0 = pos - ki;
                                        alt_fwd ^= (x0 << (2u * (static_cast<size_t>(K - 1) - rel0)));
                                        alt_rc ^= (x0 << (2u * rel0));
                                    }
                                    if (pos + 1 >= ki && pos + 1 < ki + static_cast<size_t>(K)) {
                                        const size_t rel1 = pos + 1 - ki;
                                        alt_fwd ^= (x1 << (2u * (static_cast<size_t>(K - 1) - rel1)));
                                        alt_rc ^= (x1 << (2u * rel1));
                                    }
                                    const uint32_t c = counter.get((alt_fwd < alt_rc) ? alt_fwd : alt_rc);
                                    ++alt_valid;
                                    alt_sum_cov += c;
                                    if (c >= solid_thr) {
                                        ++alt_solid;
                                        if (ki == k_lo) l_ok = true;
                                        if (ki == k_hi) r_ok = true;
                                    }
                                }
                                if (alt_valid == 0) continue;
                                const uint32_t alt_avg = static_cast<uint32_t>(alt_sum_cov / alt_valid);
                                if (l_ok && r_ok &&
                                    static_cast<double>(alt_solid) / static_cast<double>(alt_valid) >= 0.90 &&
                                    alt_avg >= min_alt_cov) {
                                    ++num_win;
                                    win_pair = static_cast<int>((b0 << 2) | b1);
                                    win_cov = alt_avg;
                                }
                            }
                        }

                        if (num_win == 1 && win_pair >= 0 && win_cov >= min_alt_cov) {
                            const uint8_t nb0 = static_cast<uint8_t>((win_pair >> 2) & 3);
                            const uint8_t nb1 = static_cast<uint8_t>(win_pair & 3);
                            const uint64_t x0 = static_cast<uint64_t>(orig0 ^ nb0);
                            const uint64_t x1 = static_cast<uint64_t>(orig1 ^ nb1);
                            bases[pos] = nb0;
                            bases[pos + 1] = nb1;
                            quals[pos] = 2u;
                            quals[pos + 1] = 2u;
                            detail_ec::write_corrected_base(pool, beg + static_cast<uint64_t>(pos), nb0);
                            detail_ec::write_corrected_base(pool, beg + static_cast<uint64_t>(pos + 1), nb1);
                            read_fixes += 2;
                            total_bases_fixed += 2;

                            for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                                if (!kvalid[ki]) continue;
                                if (pos >= ki && pos < ki + static_cast<size_t>(K)) {
                                    const size_t rel0 = pos - ki;
                                    kfwd[ki] ^= (x0 << (2u * (static_cast<size_t>(K - 1) - rel0)));
                                    krc[ki] ^= (x0 << (2u * rel0));
                                }
                                if (pos + 1 >= ki && pos + 1 < ki + static_cast<size_t>(K)) {
                                    const size_t rel1 = pos + 1 - ki;
                                    kfwd[ki] ^= (x1 << (2u * (static_cast<size_t>(K - 1) - rel1)));
                                    krc[ki] ^= (x1 << (2u * rel1));
                                }
                                kcov[ki] = counter.get((kfwd[ki] < krc[ki]) ? kfwd[ki] : krc[ki]);
                            }
                            ++pos;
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

        // Process pairs inside a single OpenMP parallel region in bounded chunks to avoid
        // repeated team spawn/barrier overhead while capping peak temporary memory.
        constexpr size_t CHUNK_PAIRS = 16384;
        constexpr int SEED_K = 12;
        constexpr uint32_t SEED_MASK = (1u << (2 * SEED_K)) - 1u;
        // Log-likelihood ratio weights (bits) for true FR overlap vs random DNA (H0: p_match=1/4, p_mm=3/4)
        // indexed by min quality tier (1: Q<15, eps=0.08; 2: Q15-27, eps=0.01; 3: Q>=28, eps=0.001).
        static constexpr std::array<double, 4> MATCH_LLR = {0.0, 1.88, 1.985, 1.998};
        static constexpr std::array<double, 4> MM_LLR = {0.0, -4.81, -7.81, -11.14};
        static constexpr double MIN_LLR_MARGIN = 10.0; // Bayes factor >= 2^10 (1024:1)

        std::atomic<uint64_t> accepted_bases{0};
        std::vector<std::vector<uint8_t>> chunk_out(std::min(n_pairs, CHUNK_PAIRS));
        bool stop_all = false;
        size_t chunk_n = 0;

        #pragma omp parallel num_threads(n_threads)
        {
            std::vector<uint8_t> r1_b, r1_q, r2rc_b, r2rc_q;
            std::vector<int> cand_ovs;
            cand_ovs.reserve(16);

            // Thread-local L1-friendly open-addressing 12-mer table for O(L) non-overlap pruning.
            // Multiple positions per identical 12-mer are chained via next_pos (int32_t).
            std::vector<uint32_t> ht_gen;
            std::vector<uint32_t> ht_key;
            std::vector<int32_t> ht_head;
            std::vector<int32_t> next_pos;
            uint32_t cur_gen = 0u;

            auto ensure_ht = [&](size_t l1) {
                const size_t need = detail_ec::ceil_pow2(std::max<size_t>(256u, l1 * 2u));
                if (ht_gen.size() < need) {
                    ht_gen.assign(need, 0u);
                    ht_key.assign(need, 0u);
                    ht_head.assign(need, -1);
                    cur_gen = 0u;
                }
                if (next_pos.size() < l1) {
                    next_pos.resize(l1, -1);
                }
                if (++cur_gen == 0u) {
                    std::fill(ht_gen.begin(), ht_gen.end(), 0u);
                    cur_gen = 1u;
                }
            };

            auto encode_12mer = [](const std::vector<uint8_t>& b, const std::vector<uint8_t>& q, size_t off, uint32_t& out) noexcept -> bool {
                uint32_t v = 0u;
                for (int t = 0; t < SEED_K; ++t) {
                    if (q[off + static_cast<size_t>(t)] == 0u) return false;
                    v = (v << 2) | (b[off + static_cast<size_t>(t)] & 3u);
                }
                out = v;
                return true;
            };

            auto ht_insert = [&](uint32_t key, int32_t pos) noexcept {
                const size_t mask = ht_gen.size() - 1u;
                size_t slot = (static_cast<size_t>(key) * 2654435761u) & mask;
                for (size_t probe = 0; probe < ht_gen.size(); ++probe) {
                    if (ht_gen[slot] != cur_gen) {
                        ht_gen[slot] = cur_gen;
                        ht_key[slot] = key;
                        next_pos[static_cast<size_t>(pos)] = -1;
                        ht_head[slot] = pos;
                        return;
                    }
                    if (ht_key[slot] == key) {
                        next_pos[static_cast<size_t>(pos)] = ht_head[slot];
                        ht_head[slot] = pos;
                        return;
                    }
                    slot = (slot + 1u) & mask;
                }
            };

            auto ht_lookup = [&](uint32_t key) noexcept -> int32_t {
                const size_t mask = ht_gen.size() - 1u;
                size_t slot = (static_cast<size_t>(key) * 2654435761u) & mask;
                for (size_t probe = 0; probe < ht_gen.size(); ++probe) {
                    if (ht_gen[slot] != cur_gen) return -1;
                    if (ht_key[slot] == key) return ht_head[slot];
                    slot = (slot + 1u) & mask;
                }
                return -1;
            };

            for (size_t base_p = 0; base_p < n_pairs; base_p += CHUNK_PAIRS) {
                #pragma omp single
                {
                    if (accepted_bases.load(std::memory_order_relaxed) >= budget_bases ||
                        report.total_bases() >= budget_bases) {
                        report.skipped = true;
                        stop_all = true;
                        chunk_n = 0;
                    } else {
                        chunk_n = std::min(CHUNK_PAIRS, n_pairs - base_p);
                        if (chunk_out.size() < chunk_n) chunk_out.resize(chunk_n);
                        for (size_t i = 0; i < chunk_n; ++i) chunk_out[i].clear();
                    }
                }
                if (stop_all) break;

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

                    // Build rolling 12-mer index on R1 (reused for both overlap pruning and indel fallback)
                    bool ht_built = false;
                    if (l1 >= static_cast<size_t>(SEED_K)) {
                        ensure_ht(l1);
                        uint32_t k12 = 0u;
                        int run12 = 0;
                        for (size_t i = 0; i < l1; ++i) {
                            if (r1_q[i] == 0u) { run12 = 0; k12 = 0u; continue; }
                            k12 = ((k12 << 2) | (r1_b[i] & 3u)) & SEED_MASK;
                            if (++run12 >= SEED_K) {
                                ht_insert(k12, static_cast<int32_t>(i + 1u - static_cast<size_t>(SEED_K)));
                            }
                        }
                        ht_built = true;
                    }

                    // Exact pigeonhole 12-mer seed pre-filter (guaranteed zero false negatives when
                    // max_mm_allowed <= 2 and first required 12-mer blocks of rc(R2) contain no N).
                    cand_ovs.clear();
                    bool use_seed_filter = false;
                    if (ht_built) {
                        const int m_hi = std::min(2, static_cast<int>(std::floor(max_mismatch_rate * static_cast<double>(max_ov))));
                        const int blocks_needed = m_hi + 1;
                        bool pigeonhole_ok = (eff_min_ov >= SEED_K) && (max_ov >= blocks_needed * SEED_K);
                        if (pigeonhole_ok && max_mismatch_rate > 0.0) {
                            const int ov_m1 = static_cast<int>(std::ceil(1.0 / max_mismatch_rate));
                            const int ov_m2 = static_cast<int>(std::ceil(2.0 / max_mismatch_rate));
                            if (m_hi >= 1 && std::max(eff_min_ov, ov_m1) < 2 * SEED_K) pigeonhole_ok = false;
                            if (m_hi >= 2 && std::max(eff_min_ov, ov_m2) < 3 * SEED_K) pigeonhole_ok = false;
                        }
                        if (pigeonhole_ok) {
                            bool blocks_clean = true;
                            std::array<uint32_t, 3> keys{};
                            for (int bi = 0; bi < blocks_needed; ++bi) {
                                if (!encode_12mer(r2rc_b, r2rc_q, static_cast<size_t>(bi * SEED_K), keys[static_cast<size_t>(bi)])) {
                                    blocks_clean = false;
                                    break;
                                }
                            }
                            if (blocks_clean) {
                                use_seed_filter = true;
                                for (int bi = 0; bi < blocks_needed; ++bi) {
                                    const size_t pos2 = static_cast<size_t>(bi * SEED_K);
                                    for (int32_t pos1 = ht_lookup(keys[static_cast<size_t>(bi)]); pos1 >= 0; pos1 = next_pos[static_cast<size_t>(pos1)]) {
                                        const int64_t ov64 = static_cast<int64_t>(l1) - static_cast<int64_t>(pos1) + static_cast<int64_t>(pos2);
                                        if (ov64 >= eff_min_ov && ov64 <= max_ov) {
                                            cand_ovs.push_back(static_cast<int>(ov64));
                                        }
                                    }
                                }
                                if (cand_ovs.size() > 1u) {
                                    std::sort(cand_ovs.begin(), cand_ovs.end());
                                    cand_ovs.erase(std::unique(cand_ovs.begin(), cand_ovs.end()), cand_ovs.end());
                                }
                            }
                        }
                    }

                    // Probe FR 3' overlap: tail of R1 [l1-ov .. l1) vs head of rc(R2) [0 .. ov)
                    int best_ov = -1;
                    double best_llr = -1e30;
                    int second_ov = -1;
                    double second_llr = -1e30;

                    auto eval_ov = [&](int ov) noexcept {
                        const int max_mm_allowed = std::min(
                            2,
                            static_cast<int>(std::floor(max_mismatch_rate * static_cast<double>(ov)))
                        );
                        const size_t off1 = l1 - static_cast<size_t>(ov);

                        int mm = 0;
                        int valid_cmp = 0;
                        double llr = 0.0;
                        bool rejected = false;
                        for (int i = 0; i < ov; ++i) {
                            const uint8_t q1 = r1_q[off1 + static_cast<size_t>(i)];
                            const uint8_t q2 = r2rc_q[static_cast<size_t>(i)];
                            // Skip N bases instead of penalizing them as mismatches
                            if (q1 == 0u || q2 == 0u) continue;
                            ++valid_cmp;
                            const uint8_t qmin = (q1 < q2) ? q1 : q2;
                            if (r1_b[off1 + static_cast<size_t>(i)] != r2rc_b[static_cast<size_t>(i)]) {
                                ++mm;
                                llr += MM_LLR[qmin & 3u];
                                if (mm > max_mm_allowed) {
                                    rejected = true;
                                    break;
                                }
                            } else {
                                llr += MATCH_LLR[qmin & 3u];
                            }
                        }
                        if (rejected || valid_cmp < eff_min_ov) return;
                        if (static_cast<double>(mm) > max_mismatch_rate * static_cast<double>(valid_cmp) + 1e-12) return;

                        if (best_ov < 0 || llr > best_llr || (llr == best_llr && ov > best_ov)) {
                            second_ov = best_ov;
                            second_llr = best_llr;
                            best_ov = ov;
                            best_llr = llr;
                        } else if (second_ov < 0 || llr > second_llr || (llr == second_llr && ov > second_ov)) {
                            second_ov = ov;
                            second_llr = llr;
                        }
                    };

                    if (use_seed_filter) {
                        for (int ov : cand_ovs) eval_ov(ov);
                    } else {
                        for (int ov = eff_min_ov; ov <= max_ov; ++ov) eval_ov(ov);
                    }

                    if (best_ov < eff_min_ov) {
                        // 12-mer dual-anchor +-1 bp single-indel overlap probe (reuses ht for O(1) hits_h)
                        if (ht_built && max_ov >= eff_min_ov + SEED_K) {
                            uint32_t k_head = 0u, k_tail = 0u;
                            if (encode_12mer(r2rc_b, r2rc_q, 0u, k_head) &&
                                encode_12mer(r1_b, r1_q, l1 - static_cast<size_t>(SEED_K), k_tail)) {
                                int hits_h = 0;
                                size_t pos_h = 0;
                                for (int32_t pos1 = ht_lookup(k_head); pos1 >= 0; pos1 = next_pos[static_cast<size_t>(pos1)]) {
                                    hits_h++;
                                    pos_h = static_cast<size_t>(pos1);
                                    if (hits_h > 1) break;
                                }
                                if (hits_h == 1) {
                                    int hits_t = 0;
                                    size_t pos_t = 0;
                                    uint32_t k2 = 0u;
                                    int run2 = 0;
                                    for (size_t i = 0; i < l2; ++i) {
                                        if (r2rc_q[i] == 0u) { run2 = 0; k2 = 0u; continue; }
                                        k2 = ((k2 << 2) | (r2rc_b[i] & 3u)) & SEED_MASK;
                                        if (++run2 >= SEED_K && k2 == k_tail) {
                                            hits_t++;
                                            pos_t = i + 1u - static_cast<size_t>(SEED_K);
                                            if (hits_t > 1) break;
                                        }
                                    }
                                    if (hits_t == 1) {
                                        const int ov_h = static_cast<int>(l1 - pos_h);
                                        const int ov_t = static_cast<int>(pos_t + static_cast<size_t>(SEED_K));
                                        const int diff = ov_h - ov_t; // +1: extra base in R1; -1: extra base in rc(R2)
                                        if (ov_h >= eff_min_ov && ov_t >= eff_min_ov && (diff == 1 || diff == -1)) {
                                            const size_t min_ov = static_cast<size_t>(std::min(ov_h, ov_t));
                                            const bool extra_in_r1 = (diff == 1);
                                            const size_t off1 = l1 - static_cast<size_t>(ov_h);
                                            size_t lcp = 0;
                                            while (lcp < min_ov &&
                                                   r1_q[off1 + lcp] != 0u && r2rc_q[lcp] != 0u &&
                                                   r1_b[off1 + lcp] == r2rc_b[lcp]) {
                                                lcp++;
                                            }
                                            size_t bp = SIZE_MAX;
                                            int bp_mm = 99;
                                            const size_t lo_bp = (lcp > 6u) ? std::max<size_t>(6u, lcp) : 6u;
                                            const size_t hi_bp = (min_ov > 6u) ? (min_ov - 6u) : 0u;
                                            for (size_t cand = lo_bp; cand <= hi_bp && cand <= lcp + 2u; ++cand) {
                                                int mm = 0;
                                                for (size_t i = 0; i < cand; ++i) {
                                                    if (r1_q[off1 + i] == 0u || r2rc_q[i] == 0u || r1_b[off1 + i] != r2rc_b[i]) {
                                                        if (++mm > 1) break;
                                                    }
                                                }
                                                if (mm <= 1) {
                                                    for (size_t i = cand; i < min_ov; ++i) {
                                                        const size_t i1 = off1 + i + (extra_in_r1 ? 1u : 0u);
                                                        const size_t i2 = i + (extra_in_r1 ? 0u : 1u);
                                                        if (r1_q[i1] == 0u || r2rc_q[i2] == 0u || r1_b[i1] != r2rc_b[i2]) {
                                                            if (++mm > 1) break;
                                                        }
                                                    }
                                                }
                                                if (mm <= 1 && mm < bp_mm) {
                                                    bp_mm = mm;
                                                    bp = cand;
                                                    if (mm == 0) break;
                                                }
                                            }
                                            if (bp != SIZE_MAX) {
                                                const uint8_t q_extra = extra_in_r1 ? r1_q[off1 + bp] : r2rc_q[bp];
                                                const uint8_t q_left = extra_in_r1
                                                    ? r2rc_q[bp > 0u ? (bp - 1u) : 0u]
                                                    : r1_q[off1 + (bp > 0u ? (bp - 1u) : 0u)];
                                                const uint8_t q_right = extra_in_r1
                                                    ? r2rc_q[std::min(l2 - 1u, bp)]
                                                    : r1_q[std::min(l1 - 1u, off1 + bp)];
                                                const bool keep_extra = (q_extra > std::max(q_left, q_right));
                                                const bool drop_extra = (q_extra < std::min(q_left, q_right));
                                                if (keep_extra || drop_extra) {
                                                    std::vector<uint8_t> merged;
                                                    merged.reserve(l1 + l2 - min_ov + 1u);
                                                    for (size_t i = 0; i < off1; ++i) {
                                                        merged.push_back(static_cast<uint8_t>((r1_b[i] & 3u) | ((r1_q[i] & 3u) << 2)));
                                                    }
                                                    for (size_t i = 0; i < bp; ++i) {
                                                        const uint8_t q1 = r1_q[off1 + i], q2 = r2rc_q[i];
                                                        merged.push_back((q2 > q1)
                                                            ? static_cast<uint8_t>((r2rc_b[i] & 3u) | ((q2 & 3u) << 2))
                                                            : static_cast<uint8_t>((r1_b[off1 + i] & 3u) | ((q1 & 3u) << 2)));
                                                    }
                                                    if (keep_extra) {
                                                        const uint8_t eb = extra_in_r1 ? r1_b[off1 + bp] : r2rc_b[bp];
                                                        merged.push_back(static_cast<uint8_t>((eb & 3u) | ((q_extra & 3u) << 2)));
                                                    }
                                                    for (size_t i = bp; i < min_ov; ++i) {
                                                        const size_t i1 = off1 + i + (extra_in_r1 ? 1u : 0u);
                                                        const size_t i2 = i + (extra_in_r1 ? 0u : 1u);
                                                        const uint8_t q1 = r1_q[i1], q2 = r2rc_q[i2];
                                                        merged.push_back((q2 > q1)
                                                            ? static_cast<uint8_t>((r2rc_b[i2] & 3u) | ((q2 & 3u) << 2))
                                                            : static_cast<uint8_t>((r1_b[i1] & 3u) | ((q1 & 3u) << 2)));
                                                    }
                                                    for (size_t i = static_cast<size_t>(ov_t); i < l2; ++i) {
                                                        merged.push_back(static_cast<uint8_t>((r2rc_b[i] & 3u) | ((r2rc_q[i] & 3u) << 2)));
                                                    }
                                                    const uint64_t prev_bases = accepted_bases.fetch_add(
                                                        static_cast<uint64_t>(merged.size()), std::memory_order_relaxed
                                                    );
                                                    if (prev_bases + static_cast<uint64_t>(merged.size()) <= budget_bases) {
                                                        chunk_out[static_cast<size_t>(idx)] = std::move(merged);
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        continue;
                    }
                    // Reject only true likelihood ambiguity (e.g. short tandem repeats within 10 bits LLR),
                    // never rejecting a long exact overlap (ov=120, mm=0) due to a short weak one (ov=20, mm=0).
                    if (second_ov >= eff_min_ov && (best_llr - second_llr) < MIN_LLR_MARGIN) continue;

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

                    for (size_t i = 0; i < ov_start; ++i) {
                        out[i] = static_cast<uint8_t>((r1_b[i] & 3u) | ((r1_q[i] & 3u) << 2));
                    }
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
                    for (size_t i = static_cast<size_t>(best_ov); i < l2; ++i) {
                        out[ov_start + i] = static_cast<uint8_t>((r2rc_b[i] & 3u) | ((r2rc_q[i] & 3u) << 2));
                    }
                }

                #pragma omp single
                {
                    // Deterministically append merged reads in pair order
                    for (size_t idx = 0; idx < chunk_n; ++idx) {
                        if (chunk_out[idx].empty()) continue;
                        if (report.total_bases() + static_cast<uint64_t>(chunk_out[idx].size()) > budget_bases) {
                            report.skipped = true;
                            stop_all = true;
                            break;
                        }
                        report.append_packed_read(chunk_out[idx]);
                        report.pairs_merged++;
                    }
                }
                if (stop_all) break;
            }
        }

        report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        return report;
    }
};

} // namespace ngcs_v2

#endif // NGCS_READ_EC_MERGER_HPP
