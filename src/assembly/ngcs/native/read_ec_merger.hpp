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

#if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
#include <xmmintrin.h>
#endif

#include "compact_kmer_v2.hpp"

namespace ngcs_v2 {

struct HighQOrigBase {
    uint32_t slot = 0;
    uint16_t rel_pos = 0;
    uint8_t orig_b2 = 0;
};

struct ECReport {
    size_t bases_corrected = 0;
    size_t reads_corrected = 0;
    size_t distinct_k25 = 0;
    size_t unique_k25 = 0;
    size_t peak_k25 = 0;
    uint32_t solid_threshold = 0;
    bool skipped = false;
    double elapsed_sec = 0.0;
    std::vector<std::pair<uint64_t, std::string>> indel_fixes;
    std::vector<HighQOrigBase> high_q_orig_bases;
};

// Restore original Q>=28 bases rewritten by EC before final pileup polishing.
// Skips slots whose length was modified by EC indel_fixes to prevent coordinate shifts.
template <typename PoolT>
inline size_t restore_high_q_orig_bases(
    PoolT& pool,
    const std::vector<HighQOrigBase>& orig_bases,
    const std::vector<uint64_t>& indel_slots
) {
    if (orig_bases.empty()) return 0u;
    size_t restored = 0u;
    const size_t n_slots = pool.slot_count();
    for (const auto& rec : orig_bases) {
        if (rec.slot >= n_slots) continue;
        if (!indel_slots.empty() &&
            std::binary_search(indel_slots.begin(), indel_slots.end(), static_cast<uint64_t>(rec.slot))) {
            continue;
        }
        const uint64_t beg = pool.base_offsets[rec.slot];
        const uint64_t end = pool.base_offsets[rec.slot + 1u];
        if (beg + static_cast<uint64_t>(rec.rel_pos) >= end) continue;
        pool.set_base_2bit_at(beg + static_cast<uint64_t>(rec.rel_pos), static_cast<uint8_t>(rec.orig_b2 & 3u), 3u);
        restored++;
    }
    return restored;
}

template <typename PoolT>
inline size_t restore_high_q_orig_bases(PoolT& pool, const ECReport& ec_rep) {
    std::vector<uint64_t> indel_slots;
    indel_slots.reserve(ec_rep.indel_fixes.size());
    for (const auto& kv : ec_rep.indel_fixes) indel_slots.push_back(kv.first);
    std::sort(indel_slots.begin(), indel_slots.end());
    indel_slots.erase(std::unique(indel_slots.begin(), indel_slots.end()), indel_slots.end());
    return restore_high_q_orig_bases(pool, ec_rep.high_q_orig_bases, indel_slots);
}

struct MergeReport {
    // 4-bit packed merged sequences (same bit convention as header top comment)
    std::vector<uint8_t> packed_bases;
    // Offsets into packed_bases in base units, length == size() + 1
    std::vector<uint64_t> base_offsets{0};
    // Maps original pair index pi -> merged index midx (UINT32_MAX if unmerged)
    std::vector<uint32_t> pair_to_merged;
    // Length == size(); 1 if periodic tandem repeat conflict or 1-bp indel fallback
    std::vector<uint8_t> periodic_ambig;
    size_t pairs_scanned = 0;
    size_t pairs_merged = 0;
    bool skipped = false;
    double elapsed_sec = 0.0;

    size_t size() const noexcept {
        return base_offsets.size() > 0 ? (base_offsets.size() - 1) : 0;
    }

    inline size_t seq_len(size_t midx) const noexcept {
        return (midx + 1u < base_offsets.size())
            ? static_cast<size_t>(base_offsets[midx + 1u] - base_offsets[midx])
            : 0u;
    }

    inline bool is_periodic_or_indel(size_t midx) const noexcept {
        return midx < periodic_ambig.size() && periodic_ambig[midx] != 0u;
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

    void append_packed_read(const std::vector<uint8_t>& nibbles, uint8_t is_ambig = 0u) {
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
        periodic_ambig.push_back(is_ambig ? 1u : 0u);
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

template <typename PoolT, typename = void>
struct has_packed_4bit_fields : std::false_type {};

template <typename PoolT>
struct has_packed_4bit_fields<
    PoolT,
    std::void_t<decltype(std::declval<const PoolT&>().data),
                decltype(std::declval<const PoolT&>().packed_2bit)>>
    : std::true_type {};

inline void ec_prefetch_read_t0(const void* addr) noexcept {
#if defined(__GNUC__) || defined(__clang__)
    __builtin_prefetch(addr, 0, 3);
#elif defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
    _mm_prefetch(static_cast<const char*>(addr), _MM_HINT_T0);
#else
    (void)addr;
#endif
}

inline void ec_prefetch_write_t1(const void* addr) noexcept {
#if defined(__GNUC__) || defined(__clang__)
    __builtin_prefetch(addr, 1, 1);
#elif defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
    _mm_prefetch(static_cast<const char*>(addr), _MM_HINT_T1);
#else
    (void)addr;
#endif
}

// 64-shard compact packed open-addressing table mapping canonical 25-mer -> uint16_t count:
//   Single uint64_t slot: low 50 bits = canonical 25-mer, high 14 bits = saturating count [1..16383].
//   8B/slot (8 slots per cache line) avoids 2x serial DRAM misses vs SoA dual arrays.
//   Empty slot sentinel: slot == 0ULL (high 14-bit count == 0).
//   Fronted by lock-free per-shard 2-bit word-blocked TTAS Bloom filter.
class ShardedKmer25Counter {
public:
    static constexpr size_t NUM_SHARDS = 64;
    static constexpr size_t SHARD_MASK = NUM_SHARDS - 1;
    static constexpr uint64_t KEY_MASK = (1ULL << 50) - 1ULL;
    static constexpr uint32_t CNT_SHIFT = 50u;
    static constexpr uint16_t MAX_COUNT = 16383u;
    static constexpr size_t BYTES_PER_SLOT = sizeof(uint64_t);

    struct KeyHash {
        uint64_t key = 0ULL;
        uint64_t h = 0ULL;
    };

    // Retained for backward compatibility of sizeof queries by callers
    struct Entry {
        uint64_t packed = 0ULL;
    };

    struct Shard {
        std::vector<uint64_t> slots;
        std::unique_ptr<std::atomic<uint64_t>[]> bloom_words;
        size_t bloom_word_mask = 0;
        bool bloom_enabled = false;
        size_t mask = 0;
        size_t max_cap = 0;
        size_t count = 0;
        bool full = false;
        std::atomic_flag lock = ATOMIC_FLAG_INIT;

        void lock_shard() noexcept {
            int spins = 0;
            while (lock.test_and_set(std::memory_order_acquire)) {
                if (++spins < 64) {
#if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
                    _mm_pause();
#elif defined(__x86_64__) || defined(__i386__)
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

        void init(size_t cap_pow2, size_t max_cap_pow2, size_t bloom_words_pow2) {
            slots.assign(cap_pow2, 0ULL);
            mask = cap_pow2 - 1;
            max_cap = std::max(cap_pow2, max_cap_pow2);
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

        // Single-word 2-bit blocked atomic Bloom TTAS check+set.
        // Relaxed load fast path avoids cache-line RMW ping-pong on already-seen k-mers.
        inline bool bloom_seen_before(uint64_t h) noexcept {
            if (!bloom_enabled) return true;
            const size_t wi = static_cast<size_t>(h >> 16) & bloom_word_mask;
            const uint32_t b0 = static_cast<uint32_t>(h & 63ULL);
            uint32_t b1 = static_cast<uint32_t>((h >> 6) & 63ULL);
            if (b1 == b0) b1 = (b0 + 17u) & 63u;
            const uint64_t bmask = (1ULL << b0) | (1ULL << b1);
            if ((bloom_words[wi].load(std::memory_order_relaxed) & bmask) == bmask) return true;
            const uint64_t prev = bloom_words[wi].fetch_or(bmask, std::memory_order_relaxed);
            return (prev & bmask) == bmask;
        }

        // Called strictly while holding shard lock; grows up to max_cap budget.
        bool grow_unlocked() noexcept {
            if (slots.size() >= max_cap) return false;
            const size_t new_cap = std::min(slots.size() * 2u, max_cap);
            if (new_cap <= slots.size()) return false;
            std::vector<uint64_t> old;
            old.swap(slots);
            try {
                slots.assign(new_cap, 0ULL);
            } catch (...) {
                slots.swap(old);
                return false;
            }
            const size_t new_mask = new_cap - 1u;
            mask = new_mask;
            for (const uint64_t entry : old) {
                if (entry == 0ULL) continue;
                const uint64_t key = entry & KEY_MASK;
                size_t idx = static_cast<size_t>(splitmix64(key)) & new_mask;
                while (slots[idx] != 0ULL) {
                    idx = (idx + 1u) & new_mask;
                }
                slots[idx] = entry;
            }
            return true;
        }

        // When post_bloom=true, the first occurrence was filtered out by Bloom, so inserting
        // into an empty slot records count = delta + 1 (exact for delta == 1 -> 2).
        inline void add_unlocked_with_hash(uint64_t key, uint64_t h, uint16_t delta, bool post_bloom = false) noexcept {
            if (slots.empty() || delta == 0u) return;
            const uint64_t k50 = key & KEY_MASK;
            size_t max_items = (slots.size() * 3u) / 4u;
            size_t idx = static_cast<size_t>(h) & mask;
            for (size_t probe = 0; probe < 128u && probe < slots.size(); ++probe) {
                const uint64_t entry = slots[idx];
                if (entry == 0ULL) {
                    if (count >= max_items) {
                        if (grow_unlocked()) {
                            add_unlocked_with_hash(k50, h, delta, post_bloom);
                            return;
                        }
                        full = true;
                        return;
                    }
                    const uint32_t init_cnt = static_cast<uint32_t>(delta) + (post_bloom ? 1u : 0u);
                    const uint16_t c14 = init_cnt > MAX_COUNT ? MAX_COUNT : static_cast<uint16_t>(init_cnt);
                    slots[idx] = k50 | (static_cast<uint64_t>(c14) << CNT_SHIFT);
                    ++count;
                    return;
                }
                if ((entry & KEY_MASK) == k50) {
                    const uint32_t cur = static_cast<uint32_t>(entry >> CNT_SHIFT);
                    const uint32_t sum = cur + static_cast<uint32_t>(delta);
                    const uint16_t c14 = sum > MAX_COUNT ? MAX_COUNT : static_cast<uint16_t>(sum);
                    slots[idx] = k50 | (static_cast<uint64_t>(c14) << CNT_SHIFT);
                    return;
                }
                idx = (idx + 1u) & mask;
            }
            if (grow_unlocked()) {
                add_unlocked_with_hash(k50, h, delta, post_bloom);
                return;
            }
            full = true;
        }

        inline void add_unlocked(uint64_t key, uint16_t delta, bool post_bloom = false) noexcept {
            const uint64_t k50 = key & KEY_MASK;
            add_unlocked_with_hash(k50, splitmix64(k50), delta, post_bloom);
        }

        inline void prefetch_write(uint64_t h) const noexcept {
            if (!slots.empty()) {
                ec_prefetch_write_t1(&slots[static_cast<size_t>(h) & mask]);
            }
        }

        inline void prefetch_read(uint64_t h) const noexcept {
            if (!slots.empty()) {
                ec_prefetch_read_t0(&slots[static_cast<size_t>(h) & mask]);
            }
        }

        inline uint16_t get_with_hash(uint64_t key, uint64_t h) const noexcept {
            if (slots.empty()) return 0u;
            const uint64_t k50 = key & KEY_MASK;
            size_t idx = static_cast<size_t>(h) & mask;
            for (size_t probe = 0; probe <= mask; ++probe) {
                const uint64_t entry = slots[idx];
                if (entry == 0ULL) return 0u;
                if ((entry & KEY_MASK) == k50) return static_cast<uint16_t>(entry >> CNT_SHIFT);
                idx = (idx + 1u) & mask;
            }
            return 0u;
        }

        inline uint16_t get(uint64_t key) const noexcept {
            const uint64_t k50 = key & KEY_MASK;
            return get_with_hash(k50, splitmix64(k50));
        }
    };

    static_assert(sizeof(Entry) == 8, "Packed k-mer counter entry must be 8 bytes");

    std::array<Shard, NUM_SHARDS> shards;
    std::array<std::atomic<uint64_t>, NUM_SHARDS> bloom_filtered_1x{};
    size_t total_slots = 0;
    size_t total_bloom_bytes = 0;
    bool bloom_active = false;

    bool init_with_budget(
        size_t est_distinct_kmers,
        size_t max_table_bytes,
        bool enable_bloom = true,
        size_t est_total_kmers = 0,
        int threads = 1
    ) {
        if (max_table_bytes < NUM_SHARDS * 16ULL * BYTES_PER_SLOT) {
            return false;
        }

        // Reserve up to ~20% of budget (capped at 256 MiB) for the per-shard 2-bit Bloom pre-filter.
        size_t bloom_words_per_shard = 0;
        size_t reserved_bloom_bytes = 0;
        if (enable_bloom && max_table_bytes >= NUM_SHARDS * (16ULL * BYTES_PER_SLOT + 64ULL)) {
            const size_t max_bloom_bytes = std::min<size_t>(max_table_bytes / 5, 256ULL * 1024 * 1024);
            const size_t max_words_per_shard = floor_pow2((max_bloom_bytes / sizeof(uint64_t)) / NUM_SHARDS);
            const size_t ref_kmers = (est_total_kmers > 0) ? est_total_kmers : std::max<size_t>(4096, est_distinct_kmers * 4);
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

        // Avoid blindly pre-allocating 640 MB for small genomes: start at <= 1/4 of max_per_shard
        // (capped at 131072 slots/shard = 64 MB initial) and let shards double on demand up to max_per_shard.
        const size_t est_slots = static_cast<size_t>(std::ceil(static_cast<double>(est_distinct_kmers) * 1.6));
        const size_t desired_per_shard = ceil_pow2(std::max<size_t>(16, (est_slots + NUM_SHARDS - 1) / NUM_SHARDS));
        const size_t init_cap = std::min<size_t>(desired_per_shard, std::max<size_t>(16u, std::min<size_t>(max_per_shard, 131072u)));

        const int n_threads = std::max(1, threads);
        #pragma omp parallel for num_threads(n_threads) schedule(static)
        for (int64_t s = 0; s < static_cast<int64_t>(NUM_SHARDS); ++s) {
            shards[static_cast<size_t>(s)].init(init_cap, max_per_shard, bloom_words_per_shard);
            bloom_filtered_1x[static_cast<size_t>(s)].store(0ULL, std::memory_order_relaxed);
        }
        total_slots = init_cap * NUM_SHARDS;
        total_bloom_bytes = reserved_bloom_bytes;
        bloom_active = (bloom_words_per_shard > 0);
        return true;
    }

    inline bool bloom_seen_before(size_t shard_idx, uint64_t key_hash) noexcept {
        return shards[shard_idx].bloom_seen_before(key_hash);
    }

    inline void add(uint64_t key, uint16_t delta) noexcept {
        const uint64_t k50 = key & KEY_MASK;
        const uint64_t h = splitmix64(k50);
        const size_t s = static_cast<size_t>((h >> 58) & SHARD_MASK);
        Shard& sh = shards[s];
        sh.lock_shard();
        sh.add_unlocked_with_hash(k50, h, delta, false);
        sh.unlock_shard();
    }

    inline void add_batch_hashed(size_t shard_idx, const KeyHash* items, size_t n, bool post_bloom = false) noexcept {
        if (n == 0) return;
        Shard& sh = shards[shard_idx];
        sh.lock_shard();
        for (size_t i = 0; i < n; ++i) {
            if (i + 4u < n) {
                sh.prefetch_write(items[i + 4u].h);
            }
            sh.add_unlocked_with_hash(items[i].key, items[i].h, 1u, post_bloom);
        }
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

    inline void prefetch_slot(uint64_t h) const noexcept {
        const size_t s = static_cast<size_t>((h >> 58) & SHARD_MASK);
        shards[s].prefetch_read(h);
    }

    inline uint16_t get_with_hash(uint64_t key, uint64_t h) const noexcept {
        const size_t s = static_cast<size_t>((h >> 58) & SHARD_MASK);
        return shards[s].get_with_hash(key, h);
    }

    inline uint16_t get(uint64_t key) const noexcept {
        const uint64_t k50 = key & KEY_MASK;
        const uint64_t h = splitmix64(k50);
        const size_t s = static_cast<size_t>((h >> 58) & SHARD_MASK);
        return shards[s].get_with_hash(k50, h);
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

    uint64_t total_bloom_filtered_1x() const noexcept {
        uint64_t total = 0;
        for (size_t s = 0; s < NUM_SHARDS; ++s) {
            total += bloom_filtered_1x[s].load(std::memory_order_relaxed);
        }
        return total;
    }

    // Estimate coverage peak from exact histogram [2..511] plus separate log-sub-binned
    // overflow histogram [512..16383] in parallel across all 64 shards.
    uint32_t estimate_solid_threshold(
        const std::string& mode,
        int threads = 1,
        uint64_t* out_unique_entries = nullptr,
        uint64_t* out_non_single = nullptr,
        size_t* out_peak_cov = nullptr
    ) const {
        if (out_peak_cov) *out_peak_cov = 0u;
        const bool is_meta = (mode == "meta" || mode == "metagenome" || mode == "metaviral");
        const uint32_t min_thr = is_meta ? 2u : 4u;

        // Exact counts for c in [2..511]
        std::array<uint64_t, 512> hist{};
        // Log-sub-bins for c in [512..16383]: 5 octaves (2^9..2^13) x 4 linear sub-bins = 20 bins
        constexpr size_t LOG_OCTAVE_BASE = 9u;
        constexpr size_t LOG_SUB_BINS = 20u;
        std::array<uint64_t, LOG_SUB_BINS> log_cnt{};
        std::array<uint64_t, LOG_SUB_BINS> log_sum{};
        uint64_t total_unique = 0;
        uint64_t total_non_single = 0;
        uint64_t overflow_cnt = 0;

        const int n_threads = std::max(1, threads);
        struct ThreadHist {
            std::array<uint64_t, 512> hist{};
            std::array<uint64_t, LOG_SUB_BINS> log_cnt{};
            std::array<uint64_t, LOG_SUB_BINS> log_sum{};
            uint64_t unique = 0;
            uint64_t non_single = 0;
            uint64_t overflow = 0;
        };
        std::vector<ThreadHist> local_hists(static_cast<size_t>(n_threads));

        #pragma omp parallel num_threads(n_threads)
        {
            auto& lh = local_hists[static_cast<size_t>(omp_get_thread_num())];
            #pragma omp for schedule(static)
            for (int64_t s = 0; s < static_cast<int64_t>(NUM_SHARDS); ++s) {
                const auto& slots = shards[static_cast<size_t>(s)].slots;
                for (const uint64_t entry : slots) {
                    if (entry == 0ULL) continue;
                    const uint16_t c = static_cast<uint16_t>(entry >> CNT_SHIFT);
                    if (c == 0u) continue;
                    lh.unique++;
                    if (c < 2u) continue;
                    lh.non_single++;
                    if (c < 512u) {
                        lh.hist[static_cast<size_t>(c)]++;
                    } else {
                        lh.overflow++;
                        const int msb = msb_index_u32(static_cast<uint32_t>(c)); // in [9..13]
                        const size_t oct = static_cast<size_t>(std::clamp(msb - static_cast<int>(LOG_OCTAVE_BASE), 0, 4));
                        const size_t sub = static_cast<size_t>((static_cast<uint32_t>(c) >> (msb - 2)) & 3u);
                        const size_t bi = oct * 4u + sub;
                        lh.log_cnt[bi]++;
                        lh.log_sum[bi] += static_cast<uint64_t>(c);
                    }
                }
            }
        }

        for (const auto& lh : local_hists) {
            total_unique += lh.unique;
            total_non_single += lh.non_single;
            overflow_cnt += lh.overflow;
            for (size_t c = 2; c < 512; ++c) hist[c] += lh.hist[c];
            for (size_t bi = 0; bi < LOG_SUB_BINS; ++bi) {
                log_cnt[bi] += lh.log_cnt[bi];
                log_sum[bi] += lh.log_sum[bi];
            }
        }
        if (out_unique_entries) *out_unique_entries = total_unique;
        if (out_non_single) *out_non_single = total_non_single;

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

        // Find density peak in overflow log-sub-binned region [512..16383]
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
            peak_cov = ov_peak_cov;
            peak_from_overflow = true;
        }

        if (peak_cov < 5u) return min_thr;

        // Locate local minimum (valley) between error tail and main coverage peak.
        // In metagenome/metaviral mode, stop at the FIRST local minimum above c=2 so low-abundance
        // companion/substrain peaks are never jumped over to inflate solid_thr.
        size_t valley = min_thr;
        uint64_t valley_cnt = std::numeric_limits<uint64_t>::max();
        const size_t search_hi = std::min<size_t>(peak_cov, 40);
        if (is_meta) {
            bool found_local = false;
            if (search_hi > 3u && hist[2] < hist[3]) {
                valley = 2u;
                found_local = true;
            } else {
                for (size_t c = 3; c + 1u < search_hi; ++c) {
                    if (hist[c] <= hist[c - 1] && hist[c] < hist[c + 1]) {
                        valley = c;
                        found_local = true;
                        break;
                    }
                }
            }
            if (!found_local) {
                for (size_t c = 2; c < std::min<size_t>(search_hi, 6u); ++c) {
                    if (hist[c] < valley_cnt) {
                        valley_cnt = hist[c];
                        valley = c;
                    }
                }
            }
        } else {
            for (size_t c = 2; c < search_hi; ++c) {
                if (hist[c] < valley_cnt) {
                    valley_cnt = hist[c];
                    valley = c;
                }
            }
        }

        if (out_peak_cov) *out_peak_cov = peak_cov;
        uint32_t thr = static_cast<uint32_t>(std::max<size_t>(min_thr, valley));
        if (!is_meta && peak_cov >= 40) {
            const size_t capped_peak = peak_from_overflow ? std::min<size_t>(lin_peak_cov > 0 ? lin_peak_cov : 80u, 120u) : peak_cov;
            const uint32_t depth_floor = static_cast<uint32_t>(std::min<size_t>(16, std::max<size_t>(4, capped_peak / 10)));
            thr = std::max(thr, depth_floor);
        } else if (is_meta) {
            // Keep metagenome/metaviral threshold conservative (<=3) to protect 6x companions & 15x minor strains
            thr = std::min<uint32_t>(thr, 3u);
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

        const int n_threads = std::max(1, threads);
        detail_ec::ShardedKmer25Counter counter;
        if (!counter.init_with_budget(
                est_distinct,
                max_table_bytes,
                /*enable_bloom=*/true,
                static_cast<size_t>(std::min<uint64_t>(total_bases, (max_table_bytes / 5) * 8ULL)),
                n_threads)) {
            report.skipped = true;
            report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
            return report;
        }
        const bool use_bloom = counter.bloom_active;
        const KmerCodec<uint64_t> codec(K);

        // Pass 1: Parallel canonical 25-mer counting.
        // Quality gate skips Q<15 (qt <= 1) k-mers; TTAS Bloom intercepts first-seen singletons;
        // heap-allocated local buckets cache (canon, h) with FLUSH_CAP=512 and 4-ahead write prefetch.
        #pragma omp parallel num_threads(n_threads)
        {
            constexpr size_t FLUSH_CAP = 512;
            using KeyHash = detail_ec::ShardedKmer25Counter::KeyHash;
            std::vector<std::vector<KeyHash>> bufs(detail_ec::ShardedKmer25Counter::NUM_SHARDS);
            std::array<uint64_t, detail_ec::ShardedKmer25Counter::NUM_SHARDS> local_1x{};
            for (auto& b : bufs) b.reserve(FLUSH_CAP);

            auto flush_shard = [&](size_t s) {
                auto& bv = bufs[s];
                if (!bv.empty()) {
                    counter.add_batch_hashed(s, bv.data(), bv.size(), use_bloom);
                    bv.clear();
                }
            };

            auto emit_kmer = [&](uint64_t canon) {
                const uint64_t h = splitmix64(canon);
                const size_t s = static_cast<size_t>((h >> 58) & detail_ec::ShardedKmer25Counter::SHARD_MASK);
                if (use_bloom && !counter.bloom_seen_before(s, h)) {
                    local_1x[s]++;
                    return;
                }
                auto& bv = bufs[s];
                bv.push_back(KeyHash{canon, h});
                if (bv.size() == FLUSH_CAP) {
                    flush_shard(s);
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

                auto step_nib = [&](uint8_t b, uint8_t qt) {
                    if (qt <= 1u || b > 3u) {
                        run_len = 0;
                        fwd = 0ULL;
                        rc = 0ULL;
                        return;
                    }
                    if (run_len < K - 1) {
                        fwd = codec.shift_left(fwd, b);
                        ++run_len;
                        return;
                    }
                    if (run_len == K - 1) {
                        fwd = codec.shift_left(fwd, b);
                        rc = codec.rev_comp(fwd);
                        run_len = K;
                    } else {
                        codec.shift_left_pair(fwd, rc, b);
                    }
                    emit_kmer((fwd < rc) ? fwd : rc);
                };

                if constexpr (detail_ec::has_packed_4bit_fields<PoolT>::value) {
                    if (!pool.packed_2bit) {
                        uint64_t p = beg;
                        if ((p & 1ULL) != 0ULL && p < end) {
                            const uint8_t nib = static_cast<uint8_t>(pool.data[static_cast<size_t>(p >> 1)] & 0x0Fu);
                            step_nib(static_cast<uint8_t>(nib & 3u), static_cast<uint8_t>((nib >> 2) & 3u));
                            ++p;
                        }
                        const uint64_t aligned_end = end & ~1ULL;
                        const uint8_t* ptr = pool.data.data() + static_cast<size_t>(p >> 1);
                        for (; p < aligned_end; p += 2ULL, ++ptr) {
                            const uint8_t byte = *ptr;
                            const uint8_t n_hi = static_cast<uint8_t>(byte >> 4);
                            step_nib(static_cast<uint8_t>(n_hi & 3u), static_cast<uint8_t>((n_hi >> 2) & 3u));
                            const uint8_t n_lo = static_cast<uint8_t>(byte & 0x0Fu);
                            step_nib(static_cast<uint8_t>(n_lo & 3u), static_cast<uint8_t>((n_lo >> 2) & 3u));
                        }
                        if (p < end) {
                            const uint8_t n_hi = static_cast<uint8_t>(pool.data[static_cast<size_t>(p >> 1)] >> 4);
                            step_nib(static_cast<uint8_t>(n_hi & 3u), static_cast<uint8_t>((n_hi >> 2) & 3u));
                        }
                        continue;
                    }
                }
                for (uint64_t p = beg; p < end; ++p) {
                    step_nib(pool.base_2bit_at(p), pool.qual_tier_at(p));
                }
            }

            for (size_t s = 0; s < detail_ec::ShardedKmer25Counter::NUM_SHARDS; ++s) {
                flush_shard(s);
                if (local_1x[s] > 0ULL) {
                    counter.bloom_filtered_1x[s].fetch_add(local_1x[s], std::memory_order_relaxed);
                }
            }
        }

        // Parallel histogram + solid threshold estimation across all 64 shards
        uint64_t unique_entries = 0ULL;
        uint64_t non_single_entries = 0ULL;
        size_t peak_cov = 0u;
        const uint32_t solid_thr = counter.estimate_solid_threshold(
            mode, n_threads, &unique_entries, &non_single_entries, &peak_cov
        );
        const uint32_t sys_min_alt = std::max<uint32_t>(
            solid_thr + 2u,
            std::min<uint32_t>(10u, std::max<uint32_t>(solid_thr * 2u, static_cast<uint32_t>(peak_cov / 2u)))
        );
        report.solid_threshold = solid_thr;
        report.peak_k25 = peak_cov;
        report.unique_k25 = static_cast<size_t>(unique_entries);
        if (use_bloom) {
            const uint64_t b1x = counter.total_bloom_filtered_1x();
            const uint64_t est_only_1x = (b1x > unique_entries) ? (b1x - unique_entries) : 0ULL;
            report.distinct_k25 = static_cast<size_t>(std::max<uint64_t>(unique_entries, non_single_entries + est_only_1x));
        } else {
            report.distinct_k25 = static_cast<size_t>(unique_entries);
        }

        // If table saturated heavily, degrade gracefully to avoid biased correction on truncated counts
        if (counter.any_full() && !q1_only_mode) {
            if (unique_entries < 1024ULL) {
                report.skipped = true;
                report.elapsed_sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
                return report;
            }
        }
        const bool strict_q1_only = q1_only_mode || counter.any_full();
        const bool is_meta = (mode == "metagenome" || mode == "meta" || mode == "metaviral");
        const bool allow_isolate_sys_err = (!is_meta && !strict_q1_only);

        // Pass 2: Parallel conservative error correction (mutates disjoint read slots).
        // Applies pigeonhole stride-25 skip theorem on clean N-free Q>=28 reads and
        // 8-ahead software prefetching on full-scan lookups.
        size_t total_bases_fixed = 0;
        size_t total_reads_fixed = 0;
        std::vector<std::vector<std::pair<uint64_t, std::string>>> thread_indel_fixes(static_cast<size_t>(n_threads));
        std::vector<std::vector<HighQOrigBase>> thread_hq_orig(static_cast<size_t>(n_threads));

        #pragma omp parallel num_threads(n_threads) reduction(+:total_bases_fixed, total_reads_fixed)
        {
            const int tid = omp_get_thread_num();
            auto& my_indel_fixes = thread_indel_fixes[static_cast<size_t>(tid)];
            auto& my_hq_orig = thread_hq_orig[static_cast<size_t>(tid)];
            std::vector<uint8_t> bases;
            std::vector<uint8_t> quals;
            std::vector<uint32_t> kcov;
            std::vector<uint64_t> kfwd;
            std::vector<uint64_t> krc;
            std::vector<uint64_t> kcanon;
            std::vector<uint64_t> khash;
            std::vector<uint8_t> kvalid;
            std::vector<uint64_t> probe_c;
            std::vector<uint64_t> probe_h;

            #pragma omp for schedule(static, 2048)
            for (int64_t slot = 0; slot < static_cast<int64_t>(n_slots); ++slot) {
                const uint64_t beg = pool.base_offsets[static_cast<size_t>(slot)];
                const uint64_t end = pool.base_offsets[static_cast<size_t>(slot) + 1];
                const size_t rlen = static_cast<size_t>(end - beg);
                if (rlen < static_cast<size_t>(K)) continue;

                bases.resize(rlen);
                quals.resize(rlen);
                bool has_candidate_qual = false;
                bool has_n = false;

                if constexpr (detail_ec::has_packed_4bit_fields<PoolT>::value) {
                    if (!pool.packed_2bit) {
                        uint64_t p = beg;
                        size_t i = 0;
                        if ((p & 1ULL) != 0ULL && p < end) {
                            const uint8_t nib = static_cast<uint8_t>(pool.data[static_cast<size_t>(p >> 1)] & 0x0Fu);
                            const uint8_t rq = static_cast<uint8_t>((nib >> 2) & 3u);
                            quals[i] = rq;
                            bases[i] = (rq == 0u) ? 0u : static_cast<uint8_t>(nib & 3u);
                            if (rq == 0u) has_n = true;
                            else if (rq == 1u || (!strict_q1_only && rq == 2u)) has_candidate_qual = true;
                            ++p;
                            ++i;
                        }
                        const uint64_t aligned_end = end & ~1ULL;
                        const uint8_t* ptr = pool.data.data() + static_cast<size_t>(p >> 1);
                        for (; p < aligned_end; p += 2ULL, ++ptr, i += 2u) {
                            const uint8_t byte = *ptr;
                            const uint8_t n_hi = static_cast<uint8_t>(byte >> 4);
                            const uint8_t q0 = static_cast<uint8_t>((n_hi >> 2) & 3u);
                            quals[i] = q0;
                            bases[i] = (q0 == 0u) ? 0u : static_cast<uint8_t>(n_hi & 3u);
                            if (q0 == 0u) has_n = true;
                            else if (q0 == 1u || (!strict_q1_only && q0 == 2u)) has_candidate_qual = true;

                            const uint8_t n_lo = static_cast<uint8_t>(byte & 0x0Fu);
                            const uint8_t q1 = static_cast<uint8_t>((n_lo >> 2) & 3u);
                            quals[i + 1u] = q1;
                            bases[i + 1u] = (q1 == 0u) ? 0u : static_cast<uint8_t>(n_lo & 3u);
                            if (q1 == 0u) has_n = true;
                            else if (q1 == 1u || (!strict_q1_only && q1 == 2u)) has_candidate_qual = true;
                        }
                        if (p < end) {
                            const uint8_t nib = static_cast<uint8_t>(pool.data[static_cast<size_t>(p >> 1)] >> 4);
                            const uint8_t rq = static_cast<uint8_t>((nib >> 2) & 3u);
                            quals[i] = rq;
                            bases[i] = (rq == 0u) ? 0u : static_cast<uint8_t>(nib & 3u);
                            if (rq == 0u) has_n = true;
                            else if (rq == 1u || (!strict_q1_only && rq == 2u)) has_candidate_qual = true;
                        }
                    } else {
                        for (size_t i = 0; i < rlen; ++i) {
                            const uint64_t pos = beg + static_cast<uint64_t>(i);
                            const uint8_t rb = pool.base_2bit_at(pos);
                            const uint8_t rq = pool.qual_tier_at(pos);
                            quals[i] = (rb > 3u) ? 0u : rq;
                            bases[i] = (rb > 3u) ? 0u : rb;
                            if (quals[i] == 0u) has_n = true;
                            else if (quals[i] == 1u || (!strict_q1_only && quals[i] == 2u)) has_candidate_qual = true;
                        }
                    }
                } else {
                    for (size_t i = 0; i < rlen; ++i) {
                        const uint64_t pos = beg + static_cast<uint64_t>(i);
                        const uint8_t rb = pool.base_2bit_at(pos);
                        const uint8_t rq = pool.qual_tier_at(pos);
                        quals[i] = (rb > 3u) ? 0u : rq;
                        bases[i] = (rb > 3u) ? 0u : rb;
                        if (quals[i] == 0u) has_n = true;
                        else if (quals[i] == 1u || (!strict_q1_only && quals[i] == 2u)) has_candidate_qual = true;
                    }
                }
                if (!has_candidate_qual && !allow_isolate_sys_err) continue;

                const size_t n_kmers = rlen - static_cast<size_t>(K) + 1;

                // Pigeonhole stride-25 skip theorem + explicit terminal k-mer probes (ki=0, ki=n_kmers-1)
                // so errors inside the 5'/3' K-bp read ends are never skipped while clean reads still fast-skip.
                if (!has_candidate_qual && !has_n) {
                    if (n_kmers <= static_cast<size_t>(K) + 1u) continue;
                    probe_c.clear();
                    probe_h.clear();
                    auto push_probe = [&](size_t ki) {
                        uint64_t pf = 0ULL;
                        for (int t = 0; t < K; ++t) {
                            pf = (pf << 2) | static_cast<uint64_t>(bases[ki + static_cast<size_t>(t)]);
                        }
                        const uint64_t pr = codec.rev_comp(pf);
                        const uint64_t pc = (pf < pr) ? pf : pr;
                        probe_c.push_back(pc);
                        probe_h.push_back(splitmix64(pc));
                    };
                    push_probe(0u);
                    for (size_t ki = static_cast<size_t>(K - 1); ki < n_kmers; ki += static_cast<size_t>(K)) {
                        push_probe(ki);
                    }
                    if (n_kmers > 1u) push_probe(n_kmers - 1u);
                    const size_t np = probe_c.size();
                    for (size_t pi = 0; pi < np; ++pi) {
                        counter.prefetch_slot(probe_h[pi]);
                    }
                    bool any_non_solid = false;
                    for (size_t pi = 0; pi < np; ++pi) {
                        if (counter.get_with_hash(probe_c[pi], probe_h[pi]) < solid_thr) {
                            any_non_solid = true;
                            break;
                        }
                    }
                    if (!any_non_solid) continue;
                }

                kcov.assign(n_kmers, 0u);
                kfwd.resize(n_kmers);
                krc.resize(n_kmers);
                kcanon.resize(n_kmers);
                khash.resize(n_kmers);
                kvalid.assign(n_kmers, 0u);

                // Phase 2a: compute (fwd, rc, canon, hash) across read before batched prefetch lookup
                uint64_t fwd = 0ULL;
                uint64_t rc = 0ULL;
                int run_len = 0;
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
                    const size_t ki = i + 1 - static_cast<size_t>(K);
                    kfwd[ki] = fwd;
                    krc[ki] = rc;
                    kcanon[ki] = canon;
                    khash[ki] = splitmix64(canon);
                    kvalid[ki] = 1u;
                }

                // Phase 2b: 8-ahead software-prefetched coverage lookup
                constexpr size_t PF_AHEAD = 8u;
                bool has_non_solid = false;
                for (size_t ki = 0; ki < n_kmers && ki < PF_AHEAD; ++ki) {
                    if (kvalid[ki]) counter.prefetch_slot(khash[ki]);
                }
                for (size_t ki = 0; ki < n_kmers; ++ki) {
                    if (ki + PF_AHEAD < n_kmers && kvalid[ki + PF_AHEAD]) {
                        counter.prefetch_slot(khash[ki + PF_AHEAD]);
                    }
                    if (!kvalid[ki]) continue;
                    const uint32_t c = counter.get_with_hash(kcanon[ki], khash[ki]);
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
                const size_t max_fixes_per_read = is_meta
                    ? std::max<size_t>(2u, rlen / 25u)
                    : std::max<size_t>(4u, rlen / 12u);

                for (size_t pos = 0; pos < rlen && read_fixes < max_fixes_per_read; ++pos) {
                    const uint8_t qt = quals[pos];
                    if (qt == 0u || qt == 4u) continue;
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
                    uint64_t orig_sum_cov = 0;
                    std::array<uint32_t, K> orig_covs{};
                    for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                        if (!kvalid[ki]) continue;
                        if (orig_valid < static_cast<uint32_t>(K)) orig_covs[orig_valid] = kcov[ki];
                        ++orig_valid;
                        orig_sum_cov += kcov[ki];
                        if (kcov[ki] < solid_thr) ++orig_non_solid;
                    }
                    if (orig_valid == 0 || orig_non_solid == 0) continue;

                    std::sort(orig_covs.begin(), orig_covs.begin() + std::min<uint32_t>(orig_valid, static_cast<uint32_t>(K)));
                    const uint32_t orig_med_cov = orig_covs[std::min<uint32_t>(orig_valid, static_cast<uint32_t>(K)) / 2u];
                    const uint32_t orig_avg_cov = static_cast<uint32_t>(orig_sum_cov / orig_valid);

                    // Require the site to show a clear coverage drop across spanning k-mers
                    if (qt == 2u && orig_non_solid < std::max<uint32_t>(2u, orig_valid / 2)) continue;
                    if (qt == 1u && is_meta && orig_non_solid < std::max<uint32_t>(2u, orig_valid / 2)) continue;
                    if (qt >= 3u && (orig_valid < 6u || orig_non_solid != orig_valid || orig_avg_cov > 2u)) continue;
                    // Metagenome strain-collapse guard: protect alleles whose median k-mer support is already
                    // statistically above sequencing error noise (e.g. 15x A2 reads hit by a neighbor low-Q error).
                    if (is_meta && orig_med_cov >= std::max<uint32_t>(2u, solid_thr)) continue;

                    const uint32_t base_orig = std::max<uint32_t>(1u, orig_med_cov);
                    const uint32_t min_alt_cov = (qt >= 3u)
                        ? std::max<uint32_t>(sys_min_alt, 8u * std::max<uint32_t>(1u, orig_avg_cov))
                        : std::max<uint32_t>(solid_thr + 2u, 4u * base_orig);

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
                            ? (alt_avg_cov >= min_alt_cov && alt_min_cov >= sys_min_alt)
                            : ((alt_avg_cov >= min_alt_cov) && (alt_min_cov >= solid_thr || (alt_solid + 1 >= alt_valid && alt_valid >= 6)));

                        if (ratio_ok && left_ok && right_ok && cov_ok) {
                            ++num_winners;
                            winner = static_cast<int>(alt_b);
                            winner_cov = alt_avg_cov;
                        }
                    }

                    // Strict unique winner rule to avoid collapsing heterozygous/sub-strain ambiguity
                    if (num_winners == 1 && winner >= 0 && winner_cov >= min_alt_cov) {
                        if (is_meta) {
                            // Binomial error-tail rejection: if orig_med_cov exceeds E[err] + 3*sqrt(E[err]) under Q-tier error rate,
                            // treat as genuine low-abundance substrain allele rather than sequencing error.
                            const double p_err = (qt == 1u) ? 0.04 : 0.008;
                            const double tot_c = static_cast<double>(orig_med_cov + winner_cov);
                            const double e_err = tot_c * p_err;
                            if (orig_med_cov >= 2u && static_cast<double>(orig_med_cov) > e_err + 3.0 * std::sqrt(std::max(0.25, e_err))) {
                                continue;
                            }
                        }
                        const uint8_t new_b = static_cast<uint8_t>(winner);
                        const uint64_t xor_u = static_cast<uint64_t>(orig_b ^ new_b);
                        if (qt >= 3u && orig_med_cov >= 2u && pos <= 65535u) {
                            my_hq_orig.push_back(HighQOrigBase{static_cast<uint32_t>(slot), static_cast<uint16_t>(pos), orig_b});
                        }
                        bases[pos] = new_b;
                        quals[pos] = 4u; // non-reentrant marker prevents adjacent 2-bp pass from rewriting fixed site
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
                        std::array<uint32_t, K + 2> orig_covs{};
                        for (size_t ki = k_lo; ki <= k_hi; ++ki) {
                            if (!kvalid[ki]) continue;
                            if (orig_valid < orig_covs.size()) orig_covs[orig_valid] = kcov[ki];
                            ++orig_valid;
                            if (kcov[ki] < solid_thr) ++orig_non_solid;
                        }
                        if (orig_valid < 6u || orig_non_solid != orig_valid) continue;
                        std::sort(orig_covs.begin(), orig_covs.begin() + std::min<size_t>(orig_valid, orig_covs.size()));
                        const uint32_t orig_med_cov = orig_covs[std::min<size_t>(orig_valid, orig_covs.size()) / 2u];
                        if (is_meta && orig_med_cov >= std::max<uint32_t>(2u, solid_thr)) continue;
                        const uint32_t min_alt_cov = std::max<uint32_t>(
                            solid_thr + 2u,
                            4u * std::max<uint32_t>(1u, orig_med_cov)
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
                            quals[pos] = 4u;
                            quals[pos + 1] = 4u;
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

                // Bidirectional Anchor-Walk EC: repairs clustered/phased tail and head errors
                // (e.g. Illumina 3' GGC phasing errors spaced <25 bp apart) anchored from the longest solid run.
                if (read_fixes < max_fixes_per_read && n_kmers >= 2u) {
                    bool still_non_solid = false;
                    for (size_t ki = 0u; ki < n_kmers; ++ki) {
                        if (kvalid[ki] && kcov[ki] < solid_thr) {
                            still_non_solid = true;
                            break;
                        }
                    }
                    if (still_non_solid) {
                        size_t best_s = 0u, best_e = 0u, best_len = 0u;
                        size_t cur_s = 0u, cur_len = 0u;
                        for (size_t ki = 0u; ki < n_kmers; ++ki) {
                            if (kvalid[ki] && kcov[ki] >= solid_thr) {
                                if (cur_len == 0u) cur_s = ki;
                                cur_len++;
                                if (cur_len > best_len) {
                                    best_len = cur_len;
                                    best_s = cur_s;
                                    best_e = ki;
                                }
                            } else {
                                cur_len = 0u;
                            }
                        }
                        const bool anchor_ok = (best_len >= 2u) || (
                            !is_meta && best_len == 1u &&
                            kcov[best_s] >= std::max<uint32_t>(solid_thr + 2u, 5u)
                        );
                        if (anchor_ok) {
                            auto kmer_cov_window = [&](size_t start_pos, int dir) -> uint32_t {
                                uint64_t wf = 0ULL;
                                const size_t k_start = (dir > 0) ? (start_pos - static_cast<size_t>(K - 1)) : start_pos;
                                for (int t = 0; t < K; ++t) {
                                    wf = (wf << 2) | static_cast<uint64_t>(bases[k_start + static_cast<size_t>(t)]);
                                }
                                const uint64_t wr = codec.rev_comp(wf);
                                return counter.get((wf < wr) ? wf : wr);
                            };

                            auto refresh_after_edit = [&](size_t pos, uint8_t old_b, uint8_t new_b) {
                                const uint64_t xu = static_cast<uint64_t>(old_b ^ new_b);
                                const size_t klo = (pos + 1u >= static_cast<size_t>(K)) ? (pos + 1u - static_cast<size_t>(K)) : 0u;
                                const size_t khi = std::min(pos, n_kmers - 1u);
                                for (size_t kj = klo; kj <= khi; ++kj) {
                                    if (!kvalid[kj]) continue;
                                    const size_t rel = pos - kj;
                                    kfwd[kj] ^= (xu << (2u * (static_cast<size_t>(K - 1) - rel)));
                                    krc[kj] ^= (xu << (2u * rel));
                                    kcov[kj] = counter.get((kfwd[kj] < krc[kj]) ? kfwd[kj] : krc[kj]);
                                }
                            };

                            auto lookahead_ok = [&](auto&& self, size_t cur_pos, int dir, size_t rem_steps, int edits_left) -> bool {
                                if (rem_steps == 0u) return true;
                                if (dir > 0 && cur_pos + 1u >= rlen) return true;
                                if (dir < 0 && cur_pos == 0u) return true;
                                const size_t npos = (dir > 0) ? (cur_pos + 1u) : (cur_pos - 1u);
                                if (quals[npos] == 0u) return false;
                                const uint32_t nc = kmer_cov_window(npos, dir);
                                if (nc >= solid_thr) {
                                    return self(self, npos, dir, rem_steps - 1u, edits_left);
                                }
                                if (edits_left <= 0) return false;
                                const uint8_t qn = quals[npos];
                                if (qn == 0u || qn == 4u) return false;
                                if (strict_q1_only && qn != 1u) return false;
                                if (is_meta && qn >= 3u) return false;
                                const uint8_t save_b = bases[npos];
                                uint32_t best_c = 0u, second_c = 0u;
                                uint8_t best_b = 0u;
                                int n_solid_alt = 0;
                                for (uint8_t ab = 0u; ab < 4u; ++ab) {
                                    if (ab == save_b) continue;
                                    bases[npos] = ab;
                                    const uint32_t ac = kmer_cov_window(npos, dir);
                                    if (ac > best_c) { second_c = best_c; best_c = ac; best_b = ab; }
                                    else if (ac > second_c) { second_c = ac; }
                                    if (ac >= solid_thr) n_solid_alt++;
                                }
                                bases[npos] = save_b;
                                if (n_solid_alt != 1 || best_c < solid_thr || second_c * 4u > best_c) {
                                    return false;
                                }
                                bases[npos] = best_b;
                                bool ok = self(self, npos, dir, rem_steps - 1u, edits_left - 1);
                                bases[npos] = save_b;
                                return ok;
                            };

                            auto walk_dir = [&](int dir) {
                                size_t pos = (dir > 0) ? (best_e + static_cast<size_t>(K)) : best_s;
                                while (read_fixes < max_fixes_per_read) {
                                    if (dir > 0) {
                                        if (pos >= rlen) break;
                                    } else {
                                        if (pos == 0u) break;
                                        pos--;
                                    }
                                    const uint8_t qt = quals[pos];
                                    if (qt == 0u) break;
                                    const size_t ki = (dir > 0) ? (pos - static_cast<size_t>(K - 1)) : pos;
                                    if (!kvalid[ki]) break;
                                    const uint32_t cur_c = kmer_cov_window(pos, dir);
                                    if (cur_c >= solid_thr) {
                                        if (dir > 0) pos++;
                                        continue;
                                    }
                                    // Trigger repair on non-solid k-mer (cur_c < solid_thr)
                                    if (qt == 4u) break;
                                    if (strict_q1_only && qt != 1u) break;
                                    if (is_meta && qt >= 3u) break;
                                    if (qt >= 3u) {
                                        const uint32_t max_sys_orig = std::max<uint32_t>(3u, static_cast<uint32_t>(peak_cov / 30u));
                                        if (cur_c > max_sys_orig) break;
                                    }

                                    const uint32_t req_cov = (qt >= 3u)
                                        ? std::max<uint32_t>(
                                              (peak_cov >= 14u) ? sys_min_alt : (solid_thr + 2u),
                                              4u * std::max<uint32_t>(1u, cur_c))
                                        : std::max<uint32_t>(solid_thr + 1u, 3u * std::max<uint32_t>(1u, cur_c));

                                    const uint8_t orig_b = bases[pos];
                                    std::array<uint32_t, 4> cand_c{};
                                    cand_c[orig_b & 3u] = cur_c;
                                    for (uint8_t ab = 0u; ab < 4u; ++ab) {
                                        if (ab == orig_b) continue;
                                        bases[pos] = ab;
                                        cand_c[ab] = kmer_cov_window(pos, dir);
                                    }
                                    bases[pos] = orig_b;

                                    const size_t rem = std::min<size_t>(
                                        (dir > 0) ? (rlen - 1u - pos) : pos,
                                        4u
                                    );
                                    int chosen = -1;
                                    uint32_t chosen_cov = 0u;

                                    if (rem <= 1u) {
                                        uint8_t best_ab = orig_b;
                                        uint32_t best_c = cand_c[orig_b & 3u];
                                        uint32_t second_c = 0u;
                                        for (uint8_t ab = 0u; ab < 4u; ++ab) {
                                            if (ab == orig_b) continue;
                                            if (cand_c[ab] > best_c) {
                                                second_c = best_c;
                                                best_c = cand_c[ab];
                                                best_ab = ab;
                                            } else if (cand_c[ab] > second_c) {
                                                second_c = cand_c[ab];
                                            }
                                        }
                                        if (best_ab != orig_b &&
                                            best_c >= std::max<uint32_t>(req_cov, solid_thr + 2u) &&
                                            second_c < solid_thr &&
                                            second_c * 5u <= best_c &&
                                            (qt < 3u || is_sys_err_context_safe(pos, best_ab))) {
                                            chosen = static_cast<int>(best_ab);
                                            chosen_cov = best_c;
                                        }
                                    } else {
                                        int n_pass = 0;
                                        uint32_t best_pass_c = 0u;
                                        int best_pass_b = -1;
                                        for (uint8_t ab = 0u; ab < 4u; ++ab) {
                                            if (ab == orig_b) continue;
                                            if (cand_c[ab] < req_cov) continue;
                                            if (qt >= 3u && !is_sys_err_context_safe(pos, ab)) continue;
                                            bases[pos] = ab;
                                            bool pass = lookahead_ok(lookahead_ok, pos, dir, rem, 1);
                                            bases[pos] = orig_b;
                                            if (pass) {
                                                n_pass++;
                                                best_pass_b = static_cast<int>(ab);
                                                best_pass_c = cand_c[ab];
                                            }
                                        }
                                        if (n_pass == 1 && best_pass_b >= 0) {
                                            bool rival_ok = true;
                                            for (uint8_t ab = 0u; ab < 4u; ++ab) {
                                                if (static_cast<int>(ab) == best_pass_b) continue;
                                                if (cand_c[ab] >= solid_thr || cand_c[ab] * 4u >= best_pass_c) {
                                                    rival_ok = false;
                                                    break;
                                                }
                                            }
                                            if (rival_ok) {
                                                chosen = best_pass_b;
                                                chosen_cov = best_pass_c;
                                            }
                                        }
                                    }

                                    if (chosen < 0) break;
                                    if (is_meta) {
                                        const double p_err = (qt == 1u) ? 0.04 : 0.008;
                                        const double tot_c = static_cast<double>(cur_c + chosen_cov);
                                        const double e_err = tot_c * p_err;
                                        if (cur_c >= 2u && static_cast<double>(cur_c) > e_err + 3.0 * std::sqrt(std::max(0.25, e_err))) {
                                            break;
                                        }
                                    }
                                    const uint8_t new_b = static_cast<uint8_t>(chosen);
                                    if (qt >= 3u && cur_c >= 2u && pos <= 65535u) {
                                        my_hq_orig.push_back(HighQOrigBase{static_cast<uint32_t>(slot), static_cast<uint16_t>(pos), orig_b});
                                    }
                                    bases[pos] = new_b;
                                    quals[pos] = 4u;
                                    detail_ec::write_corrected_base(pool, beg + static_cast<uint64_t>(pos), new_b);
                                    read_fixes++;
                                    total_bases_fixed++;
                                    refresh_after_edit(pos, orig_b, new_b);
                                    if (dir > 0) pos++;
                                }
                            };

                            walk_dir(+1);
                            walk_dir(-1);
                        }
                    }
                }

                // Local low-Q 1-2 bp Indel correction (strictly anchored by >=3 solid 25-mers on both sides)
                if (!has_n && rlen >= static_cast<size_t>(K + 6) && has_candidate_qual) {
                    const uint32_t min_indel_cov = std::max<uint32_t>(solid_thr * 2u, 6u);
                    // Find a single contiguous run of non-solid k-mers flanked by >=3 solid k-mers on both sides
                    size_t run_st = 0u, run_en = 0u, n_bad_runs = 0u;
                    bool in_bad = false;
                    for (size_t ki = 0u; ki < n_kmers; ++ki) {
                        const bool solid = (kvalid[ki] != 0u && kcov[ki] >= solid_thr);
                        if (!solid) {
                            if (!in_bad) {
                                in_bad = true;
                                run_st = ki;
                            }
                            run_en = ki;
                        } else if (in_bad) {
                            in_bad = false;
                            n_bad_runs++;
                            if (n_bad_runs > 1u) break;
                        }
                    }
                    if (in_bad) n_bad_runs++;
                    const size_t bad_len = (n_bad_runs == 1u) ? (run_en - run_st + 1u) : 0u;
                    if (n_bad_runs == 1u && bad_len >= 20u && bad_len <= 30u &&
                        run_st >= 3u && run_en + 3u < n_kmers) {
                        // Candidate edit locus lies near [run_en, run_st + K - 1]
                        const size_t loc_lo = (run_en >= 2u) ? (run_en - 2u) : 0u;
                        const size_t loc_hi = std::min<size_t>(rlen, run_st + static_cast<size_t>(K) + 2u);
                        bool has_lq_in_locus = false;
                        for (size_t p = loc_lo; p < loc_hi; ++p) {
                            if (quals[p] == 1u || (!strict_q1_only && quals[p] == 2u)) {
                                has_lq_in_locus = true;
                                break;
                            }
                        }
                        if (has_lq_in_locus) {
                            auto eval_candidate = [&](const std::vector<uint8_t>& cand, uint32_t& med_cov_out) -> bool {
                                const size_t clen = cand.size();
                                if (clen < static_cast<size_t>(K)) return false;
                                const size_t ck_lo = (run_st >= 2u) ? (run_st - 2u) : 0u;
                                const size_t ck_hi = std::min<size_t>(clen - static_cast<size_t>(K), run_en + 4u);
                                if (ck_hi < ck_lo) return false;
                                std::vector<uint32_t> covs;
                                covs.reserve(ck_hi - ck_lo + 1u);
                                uint64_t cf = 0ULL;
                                for (size_t ki = ck_lo; ki <= ck_hi; ++ki) {
                                    if (ki == ck_lo) {
                                        cf = 0ULL;
                                        for (int j = 0; j < K; ++j) cf = (cf << 2) | static_cast<uint64_t>(cand[ki + static_cast<size_t>(j)]);
                                    } else {
                                        cf = codec.shift_left(cf, cand[ki + static_cast<size_t>(K - 1)]);
                                    }
                                    const uint64_t cr = codec.rev_comp(cf);
                                    const uint32_t c = counter.get((cf < cr) ? cf : cr);
                                    if (c < solid_thr) return false;
                                    covs.push_back(c);
                                }
                                if (covs.size() < 20u) return false;
                                std::sort(covs.begin(), covs.end());
                                med_cov_out = covs[covs.size() / 2u];
                                return med_cov_out >= min_indel_cov;
                            };

                            std::vector<uint8_t> cand;
                            std::string best_seq;
                            uint32_t best_cov = 0u;
                            int n_indel_win = 0;
                            auto record_win = [&](const std::vector<uint8_t>& cvec, uint32_t mcov) {
                                std::string s;
                                s.resize(cvec.size());
                                for (size_t i = 0; i < cvec.size(); ++i) s[i] = bit2_to_char(cvec[i]);
                                if (n_indel_win == 0) {
                                    best_seq = std::move(s);
                                    best_cov = mcov;
                                    n_indel_win = 1;
                                } else if (s != best_seq) {
                                    n_indel_win++;
                                } else if (mcov > best_cov) {
                                    best_cov = mcov;
                                }
                            };

                            // Test 1-bp and 2-bp deletions at low-Q positions within locus
                            for (int dlen = 1; dlen <= 2 && n_indel_win <= 1; ++dlen) {
                                for (size_t p = loc_lo; p + static_cast<size_t>(dlen) <= loc_hi && n_indel_win <= 1; ++p) {
                                    bool lq = false;
                                    for (int j = 0; j < dlen; ++j) {
                                        if (quals[p + static_cast<size_t>(j)] == 1u || (!strict_q1_only && quals[p + static_cast<size_t>(j)] == 2u)) {
                                            lq = true;
                                            break;
                                        }
                                    }
                                    if (!lq) continue;
                                    cand.clear();
                                    cand.insert(cand.end(), bases.begin(), bases.begin() + static_cast<ptrdiff_t>(p));
                                    cand.insert(cand.end(), bases.begin() + static_cast<ptrdiff_t>(p + static_cast<size_t>(dlen)), bases.end());
                                    uint32_t mc = 0u;
                                    if (eval_candidate(cand, mc)) record_win(cand, mc);
                                }
                            }
                            // Test 1-bp and 2-bp insertions at low-Q positions within locus
                            if (n_indel_win == 0) {
                                for (size_t p = loc_lo; p <= loc_hi && n_indel_win <= 1; ++p) {
                                    bool lq = (p < rlen && (quals[p] == 1u || (!strict_q1_only && quals[p] == 2u))) ||
                                              (p > 0u && (quals[p - 1u] == 1u || (!strict_q1_only && quals[p - 1u] == 2u)));
                                    if (!lq) continue;
                                    for (uint8_t b0 = 0u; b0 < 4u && n_indel_win <= 1; ++b0) {
                                        cand.clear();
                                        cand.insert(cand.end(), bases.begin(), bases.begin() + static_cast<ptrdiff_t>(p));
                                        cand.push_back(b0);
                                        cand.insert(cand.end(), bases.begin() + static_cast<ptrdiff_t>(p), bases.end());
                                        uint32_t mc = 0u;
                                        if (eval_candidate(cand, mc)) record_win(cand, mc);
                                    }
                                }
                            }
                            if (n_indel_win == 0) {
                                for (size_t p = loc_lo; p <= loc_hi && n_indel_win <= 1; ++p) {
                                    bool lq = (p < rlen && (quals[p] == 1u || (!strict_q1_only && quals[p] == 2u))) ||
                                              (p > 0u && (quals[p - 1u] == 1u || (!strict_q1_only && quals[p - 1u] == 2u)));
                                    if (!lq) continue;
                                    for (uint8_t b0 = 0u; b0 < 4u && n_indel_win <= 1; ++b0) {
                                        for (uint8_t b1 = 0u; b1 < 4u && n_indel_win <= 1; ++b1) {
                                            cand.clear();
                                            cand.insert(cand.end(), bases.begin(), bases.begin() + static_cast<ptrdiff_t>(p));
                                            cand.push_back(b0);
                                            cand.push_back(b1);
                                            cand.insert(cand.end(), bases.begin() + static_cast<ptrdiff_t>(p), bases.end());
                                            uint32_t mc = 0u;
                                            if (eval_candidate(cand, mc)) record_win(cand, mc);
                                        }
                                    }
                                }
                            }
                            if (n_indel_win == 1 && !best_seq.empty()) {
                                my_indel_fixes.emplace_back(static_cast<uint64_t>(slot), std::move(best_seq));
                                read_fixes++;
                                total_bases_fixed++;
                            }
                        }
                    }
                }

                if (read_fixes > 0) {
                    ++total_reads_fixed;
                }
            }
        }

        for (auto& vec : thread_indel_fixes) {
            if (!vec.empty()) {
                report.indel_fixes.insert(
                    report.indel_fixes.end(),
                    std::make_move_iterator(vec.begin()),
                    std::make_move_iterator(vec.end())
                );
            }
        }
        std::sort(report.indel_fixes.begin(), report.indel_fixes.end(),
            [](const auto& a, const auto& b) { return a.first < b.first; });

        for (auto& vec : thread_hq_orig) {
            if (!vec.empty()) {
                report.high_q_orig_bases.insert(
                    report.high_q_orig_bases.end(),
                    vec.begin(),
                    vec.end()
                );
            }
        }
        std::sort(report.high_q_orig_bases.begin(), report.high_q_orig_bases.end(),
            [](const HighQOrigBase& a, const HighQOrigBase& b) {
                if (a.slot != b.slot) return a.slot < b.slot;
                return a.rel_pos < b.rel_pos;
            });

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
        report.pair_to_merged.assign(n_pairs, UINT32_MAX);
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
        std::vector<uint8_t> chunk_ambig(std::min(n_pairs, CHUNK_PAIRS), 0u);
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
                        if (chunk_ambig.size() < chunk_n) chunk_ambig.resize(chunk_n);
                        for (size_t i = 0; i < chunk_n; ++i) {
                            chunk_out[i].clear();
                            chunk_ambig[i] = 0u;
                        }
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
                    // Track the two longest clean (mm==0 or <=1%) overlaps to catch periodic tandem repeats
                    int top1_clean_ov = -1;
                    int top2_clean_ov = -1;

                    auto eval_ov = [&](int ov) noexcept {
                        const int max_mm_allowed = std::min(
                            2,
                            static_cast<int>(std::floor(max_mismatch_rate * static_cast<double>(ov)))
                        );
                        const size_t off1 = l1 - static_cast<size_t>(ov);

                        int mm = 0;
                        int hh_mm = 0;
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
                                if (q1 >= 3u && q2 >= 3u) ++hh_mm;
                                llr += MM_LLR[qmin & 3u];
                                // Reject >=2 dual high-Q (Q>=28) conflicts to avoid merging distinct tandem copies
                                if (mm > max_mm_allowed || hh_mm >= 2) {
                                    rejected = true;
                                    break;
                                }
                            } else {
                                llr += MATCH_LLR[qmin & 3u];
                            }
                        }
                        if (rejected || valid_cmp < eff_min_ov) return;
                        if (static_cast<double>(mm) > max_mismatch_rate * static_cast<double>(valid_cmp) + 1e-12) return;

                        if (mm == 0 || static_cast<double>(mm) <= 0.01 * static_cast<double>(valid_cmp) + 1e-12) {
                            if (ov > top1_clean_ov) {
                                top2_clean_ov = top1_clean_ov;
                                top1_clean_ov = ov;
                            } else if (ov != top1_clean_ov && ov > top2_clean_ov) {
                                top2_clean_ov = ov;
                            }
                        }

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
                                                        const size_t i1 = off1 + i;
                                                        const size_t cycle2 = (l2 - 1u) - i;
                                                        const uint8_t q1 = r1_q[i1], q2 = r2rc_q[i];
                                                        // 仅在质量衰减区 (Q<28) 按 5' 测序循环号择优；双 Q>=28 相悖保持 R1 相位一致防串联重复错位杂交
                                                        merged.push_back((q2 > q1 || (q2 == q1 && q1 < 3u && cycle2 < i1))
                                                            ? static_cast<uint8_t>((r2rc_b[i] & 3u) | ((q2 & 3u) << 2))
                                                            : static_cast<uint8_t>((r1_b[i1] & 3u) | ((q1 & 3u) << 2)));
                                                    }
                                                    if (keep_extra) {
                                                        const uint8_t eb = extra_in_r1 ? r1_b[off1 + bp] : r2rc_b[bp];
                                                        merged.push_back(static_cast<uint8_t>((eb & 3u) | ((q_extra & 3u) << 2)));
                                                    }
                                                    for (size_t i = bp; i < min_ov; ++i) {
                                                        const size_t i1 = off1 + i + (extra_in_r1 ? 1u : 0u);
                                                        const size_t i2 = i + (extra_in_r1 ? 0u : 1u);
                                                        const size_t cycle2 = (l2 - 1u) - i2;
                                                        const uint8_t q1 = r1_q[i1], q2 = r2rc_q[i2];
                                                        merged.push_back((q2 > q1 || (q2 == q1 && q1 < 3u && cycle2 < i1))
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
                                                        // 1-bp indel fallback is excluded from exact_span fast-path
                                                        chunk_ambig[static_cast<size_t>(idx)] = 1u;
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

                    // Periodic tandem repeat guard: flag merges that also admit a shifted clean overlap
                    // with length >= 2*eff_min_ov or >= best_ov/2 (distinct from short terminal micro-repeats).
                    uint8_t is_periodic = 0u;
                    const int alt_clean_ov = (top1_clean_ov == best_ov) ? top2_clean_ov : top1_clean_ov;
                    if (alt_clean_ov >= eff_min_ov &&
                        std::abs(best_ov - alt_clean_ov) >= 6 &&
                        (alt_clean_ov >= 2 * eff_min_ov || alt_clean_ov * 2 >= best_ov)) {
                        is_periodic = 1u;
                    }

                    const size_t merged_len = l1 + l2 - static_cast<size_t>(best_ov);
                    const uint64_t prev_bases = accepted_bases.fetch_add(
                        static_cast<uint64_t>(merged_len), std::memory_order_relaxed
                    );
                    if (prev_bases + static_cast<uint64_t>(merged_len) > budget_bases) {
                        continue;
                    }

                    auto& out = chunk_out[static_cast<size_t>(idx)];
                    chunk_ambig[static_cast<size_t>(idx)] = is_periodic;
                    out.resize(merged_len);
                    const size_t ov_start = l1 - static_cast<size_t>(best_ov);

                    for (size_t i = 0; i < ov_start; ++i) {
                        out[i] = static_cast<uint8_t>((r1_b[i] & 3u) | ((r1_q[i] & 3u) << 2));
                    }
                    for (int i = 0; i < best_ov; ++i) {
                        const size_t i1 = ov_start + static_cast<size_t>(i);
                        const size_t i2 = static_cast<size_t>(i);
                        const size_t cycle2 = (l2 - 1u) - i2;
                        const uint8_t q1 = r1_q[i1];
                        const uint8_t q2 = r2rc_q[i2];
                        // 仅在质量衰减区 (Q<28) 按 5' 测序循环号择优；双 Q>=28 相悖保持 R1 相位一致防串联重复错位杂交
                        if (q2 > q1 || (q2 == q1 && q1 < 3u && cycle2 < i1)) {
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
                    // Deterministically append merged reads in pair order and record pair_to_merged map
                    for (size_t idx = 0; idx < chunk_n; ++idx) {
                        if (chunk_out[idx].empty()) continue;
                        if (report.total_bases() + static_cast<uint64_t>(chunk_out[idx].size()) > budget_bases) {
                            report.skipped = true;
                            stop_all = true;
                            break;
                        }
                        const uint32_t midx = static_cast<uint32_t>(report.pairs_merged);
                        report.append_packed_read(chunk_out[idx], chunk_ambig[idx]);
                        report.pair_to_merged[base_p + idx] = midx;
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
