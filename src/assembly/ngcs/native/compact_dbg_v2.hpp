// -*- coding: utf-8 -*-
// NGCS v2 Compact De Bruijn Graph, Spectral SNR Estimator,
// Strict Bidirected Unitig Extraction, Iterative Simplification,
// and In-Graph FR Paired-End Local Repeat Resolver
#ifndef NGCS_COMPACT_DBG_V2_HPP
#define NGCS_COMPACT_DBG_V2_HPP

#include <algorithm>
#include <atomic>
#include <bit>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <functional>
#include <limits>
#include <memory>
#include <numeric>
#include <string>
#include <string_view>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>

#include <omp.h>

#include "compact_kmer_v2.hpp"

#if defined(__has_include)
#if __has_include(<zlib.h>)
#include <zlib.h>
#define NGCS_V2_HAS_ZLIB 1
#endif
#endif

#ifndef NGCS_V2_HAS_ZLIB
typedef void* gzFile;
extern "C" {
gzFile gzopen(const char* path, const char* mode);
int gzread(gzFile file, void* buf, unsigned int len);
int gzclose(gzFile file);
}
#endif

namespace ngcs_v2 {

// Lightweight spinlock to minimize contention on shard flush
class SpinLock {
    std::atomic_flag flag_ = ATOMIC_FLAG_INIT;
public:
    inline void lock() noexcept {
        int spins = 0;
        while (flag_.test_and_set(std::memory_order_acquire)) {
            if (++spins < 64) {
#if defined(__x86_64__) || defined(_M_X64)
                __builtin_ia32_pause();
#endif
            } else {
                std::this_thread::yield();
                spins = 0;
            }
        }
    }
    inline void unlock() noexcept {
        flag_.clear(std::memory_order_release);
    }
};

struct SpinLockGuard {
    SpinLock& lk;
    explicit SpinLockGuard(SpinLock& l) noexcept : lk(l) { lk.lock(); }
    ~SpinLockGuard() noexcept { lk.unlock(); }
    SpinLockGuard(const SpinLockGuard&) = delete;
    SpinLockGuard& operator=(const SpinLockGuard&) = delete;
};

// Pointerless Flat Robin Hood Hash Map (RAII, zero leak)
template <typename KeyType, typename ValType, typename Hasher = KmerHasher<KeyType>>
class FlatRobinHoodMap {
public:
    struct Slot {
        KeyType key;
        ValType val;
        uint16_t dist; // 0 = empty, 1 = probe distance 0, ...
    };

private:
    std::vector<Slot> table_;
    size_t mask_ = 0;
    size_t num_elements_ = 0;
    float max_load_factor_ = 0.80f;
    Hasher hasher_{};

    static size_t next_pow2(size_t n) noexcept {
        size_t cap = 16;
        while (cap < n) cap <<= 1;
        return cap;
    }

    void rehash(size_t new_cap) {
        std::vector<Slot> old;
        old.swap(table_);
        table_.assign(new_cap, Slot{});
        mask_ = new_cap - 1;
        num_elements_ = 0;
        for (auto& s : old) {
            if (s.dist != 0) {
                insert_move_new(std::move(s.key), std::move(s.val));
            }
        }
    }

    // Fast path used strictly during rehash when all keys are guaranteed unique
    void insert_move_new(KeyType&& key, ValType&& val) {
        uint64_t h = hasher_(key);
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        KeyType cur_k = std::move(key);
        ValType cur_v = std::move(val);

        while (true) {
            Slot& slot = table_[idx];
            if (slot.dist == 0) {
                slot.key = std::move(cur_k);
                slot.val = std::move(cur_v);
                slot.dist = dist;
                num_elements_++;
                return;
            }
            if (dist > slot.dist) {
                std::swap(cur_k, slot.key);
                std::swap(cur_v, slot.val);
                std::swap(dist, slot.dist);
            }
            dist++;
            idx = (idx + 1) & mask_;
            if (dist > 60000) {
                rehash(table_.size() * 2);
                insert_move_new(std::move(cur_k), std::move(cur_v));
                return;
            }
        }
    }

    // op: 0 = assign, 1 = add_saturating, 2 = raise_to_at_least, 3 = insert init_val or add_sat(delta) capped
    template <typename KArg, typename VArg>
    bool insert_impl(KArg&& key, VArg&& val, int op, const ValType& delta = ValType{}, const ValType& cap = ValType{}) {
        if (static_cast<float>(num_elements_ + 1) / static_cast<float>(table_.size()) > max_load_factor_) {
            rehash(table_.size() * 2);
        }
        uint64_t h = hasher_(key);
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        KeyType cur_k(std::forward<KArg>(key));
        ValType cur_v(std::forward<VArg>(val));

        while (true) {
            Slot& slot = table_[idx];
            if (slot.dist == 0) {
                slot.key = std::move(cur_k);
                slot.val = std::move(cur_v);
                slot.dist = dist;
                num_elements_++;
                return true;
            }
            if (slot.key == cur_k) {
                if (op == 0) {
                    slot.val = std::move(cur_v);
                } else if constexpr (std::is_arithmetic_v<ValType>) {
                    if (op == 1) {
                        if constexpr (std::is_same_v<ValType, uint32_t>) {
                            uint64_t sum = static_cast<uint64_t>(slot.val) + static_cast<uint64_t>(cur_v);
                            uint64_t limit = (cap > 0u) ? static_cast<uint64_t>(cap) : static_cast<uint64_t>(UINT32_MAX);
                            slot.val = sum > limit ? static_cast<uint32_t>(limit) : static_cast<uint32_t>(sum);
                        } else {
                            slot.val = static_cast<ValType>(slot.val + cur_v);
                        }
                    } else if (op == 2) {
                        if (slot.val < cur_v) slot.val = cur_v;
                    } else if (op == 3) {
                        if constexpr (std::is_same_v<ValType, uint32_t>) {
                            uint64_t sum = static_cast<uint64_t>(slot.val) + static_cast<uint64_t>(delta);
                            uint64_t limit = (cap > 0u) ? static_cast<uint64_t>(cap) : static_cast<uint64_t>(UINT32_MAX);
                            slot.val = sum > limit ? static_cast<uint32_t>(limit) : static_cast<uint32_t>(sum);
                        } else {
                            slot.val = static_cast<ValType>(slot.val + delta);
                        }
                    }
                }
                return false;
            }
            if (dist > slot.dist) {
                std::swap(cur_k, slot.key);
                std::swap(cur_v, slot.val);
                std::swap(dist, slot.dist);
            }
            dist++;
            idx = (idx + 1) & mask_;
            if (dist > 60000) {
                rehash(table_.size() * 2);
                return insert_impl(std::move(cur_k), std::move(cur_v), op, delta, cap);
            }
        }
    }

public:
    explicit FlatRobinHoodMap(size_t initial_cap = 64, float max_load = 0.80f)
        : max_load_factor_(max_load) {
        size_t cap = next_pow2(initial_cap);
        table_.assign(cap, Slot{});
        mask_ = cap - 1;
    }

    inline size_t size() const noexcept { return num_elements_; }
    inline size_t capacity() const noexcept { return table_.size(); }
    inline bool empty() const noexcept { return num_elements_ == 0; }

    void reserve(size_t n) {
        size_t need = next_pow2(static_cast<size_t>(static_cast<double>(n) / max_load_factor_) + 1);
        if (need > table_.size()) rehash(need);
    }

    void clear() {
        std::fill(table_.begin(), table_.end(), Slot{});
        num_elements_ = 0;
    }

    inline bool set(const KeyType& key, const ValType& val) {
        return insert_impl(key, val, 0);
    }

    inline bool set(const KeyType& key, ValType&& val) {
        return insert_impl(key, std::move(val), 0);
    }

    inline bool add_sat(const KeyType& key, const ValType& delta) {
        return insert_impl(key, delta, 1);
    }

    inline bool add_sat_capped(const KeyType& key, const ValType& delta, const ValType& cap) {
        return insert_impl(key, delta, 1, delta, cap);
    }

    inline bool add_sat_init_capped(const KeyType& key, const ValType& init_val, const ValType& delta, const ValType& cap) {
        return insert_impl(key, init_val, 3, delta, cap);
    }

    inline bool raise_min(const KeyType& key, const ValType& floor_val) {
        return insert_impl(key, floor_val, 2);
    }

    inline ValType* find_by_hash(const KeyType& key, uint64_t h) noexcept {
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        while (true) {
            Slot& slot = table_[idx];
            if (slot.dist == 0 || dist > slot.dist) return nullptr;
            if (slot.key == key) return &slot.val;
            dist++;
            idx = (idx + 1) & mask_;
        }
    }

    inline const ValType* find_by_hash(const KeyType& key, uint64_t h) const noexcept {
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        while (true) {
            const Slot& slot = table_[idx];
            if (slot.dist == 0 || dist > slot.dist) return nullptr;
            if (slot.key == key) return &slot.val;
            dist++;
            idx = (idx + 1) & mask_;
        }
    }

    inline ValType* find(const KeyType& key) noexcept {
        return find_by_hash(key, hasher_(key));
    }

    inline const ValType* find(const KeyType& key) const noexcept {
        return find_by_hash(key, hasher_(key));
    }

    template <typename Callback>
    inline void for_each(Callback&& cb) const {
        for (const auto& s : table_) {
            if (s.dist != 0) cb(s.key, s.val);
        }
    }

    template <typename Callback>
    inline void for_each_mut(Callback&& cb) {
        for (auto& s : table_) {
            if (s.dist != 0) cb(s.key, s.val);
        }
    }
};

// Streaming single-file FASTQ / FASTQ.GZ reader
// Handles: plain text & gzip (magic bytes), CRLF & LF, missing trailing newline,
// empty lines after EOF, reads containing N (never dropped).
class FastqFileReader {
    bool is_gz_ = false;
    gzFile gz_ = nullptr;
    FILE* fp_ = nullptr;
    std::vector<char> buf_;
    size_t buf_pos_ = 0;
    size_t buf_len_ = 0;
    bool eof_ = false;

    static bool detect_gzip(const std::string& path) {
        FILE* f = std::fopen(path.c_str(), "rb");
        if (!f) return false;
        unsigned char magic[2] = {0, 0};
        size_t n = std::fread(magic, 1, 2, f);
        std::fclose(f);
        return (n == 2 && magic[0] == 0x1F && magic[1] == 0x8B);
    }

    bool refill() {
        if (eof_) return false;
        buf_pos_ = 0;
        if (is_gz_) {
            int n = gzread(gz_, buf_.data(), static_cast<unsigned int>(buf_.size()));
            if (n <= 0) {
                buf_len_ = 0;
                eof_ = true;
                return false;
            }
            buf_len_ = static_cast<size_t>(n);
        } else {
            size_t n = std::fread(buf_.data(), 1, buf_.size(), fp_);
            if (n == 0) {
                buf_len_ = 0;
                eof_ = true;
                return false;
            }
            buf_len_ = n;
        }
        return true;
    }

    bool read_line(std::string& out) {
        out.clear();
        bool got_any = false;
        while (true) {
            if (buf_pos_ >= buf_len_) {
                if (!refill()) break;
            }
            const char* base = buf_.data() + buf_pos_;
            size_t avail = buf_len_ - buf_pos_;
            const void* nl = std::memchr(base, '\n', avail);
            if (nl) {
                size_t len = static_cast<size_t>(static_cast<const char*>(nl) - base);
                out.append(base, len);
                buf_pos_ += len + 1;
                got_any = true;
                break;
            } else {
                out.append(base, avail);
                buf_pos_ = buf_len_;
                got_any = true;
            }
        }
        if (!out.empty() && out.back() == '\r') out.pop_back();
        return got_any;
    }

    std::string tmp_hdr_;
    std::string tmp_plus_;
    std::string tmp_qual_;

public:
    explicit FastqFileReader(const std::string& path, size_t buf_bytes = 4 * 1024 * 1024)
        : buf_(buf_bytes) {
        if (path.empty() || path == "-") return;
        is_gz_ = detect_gzip(path);
        if (is_gz_) {
            gz_ = gzopen(path.c_str(), "rb");
        } else {
            fp_ = std::fopen(path.c_str(), "rb");
        }
    }

    ~FastqFileReader() { close(); }

    FastqFileReader(const FastqFileReader&) = delete;
    FastqFileReader& operator=(const FastqFileReader&) = delete;

    bool is_open() const noexcept { return (gz_ != nullptr) || (fp_ != nullptr); }

    void close() {
        if (gz_) {
            gzclose(gz_);
            gz_ = nullptr;
        }
        if (fp_) {
            std::fclose(fp_);
            fp_ = nullptr;
        }
    }

    // Read next sequence line; returns false on EOF.
    // Tolerates missing trailing newline and blank trailing lines.
    bool next_seq(std::string& seq_out) {
        while (true) {
            if (!read_line(tmp_hdr_)) return false;
            if (tmp_hdr_.empty()) continue; // skip blank trailing lines
            if (!read_line(seq_out)) return false;
            if (!read_line(tmp_plus_)) {
                // Truncated record without plus/qual: return sequence if header looked valid
                return (tmp_hdr_[0] == '@' || tmp_hdr_[0] == '>');
            }
            // Note: last record may miss trailing newline; read_line handles it.
            read_line(tmp_qual_);
            return true;
        }
    }
};

struct ReadLengthStats {
    size_t total_reads = 0;
    size_t total_pairs = 0;
    double mean_len = 0.0;
    int p90_len = 0;
    int max_len = 0;
};

inline ReadLengthStats estimate_read_length_stats(
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs = 0,
    size_t sample_limit = 20000
) {
    ReadLengthStats st;
    std::vector<int> lengths;
    lengths.reserve(sample_limit);
    double sum_len = 0.0;
    size_t sampled = 0;

    FastqFileReader r1(fq1);
    bool has_r2 = (!fq2.empty() && fq2 != "-");
    FastqFileReader r2(has_r2 ? fq2 : "");
    if (!r1.is_open()) return st;

    std::string s1, s2;
    size_t pairs = 0;
    while (true) {
        if (max_pairs > 0 && pairs >= max_pairs) break;
        bool ok1 = r1.next_seq(s1);
        bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
        if (!ok1 && !ok2) break;
        pairs++;
        if (ok1) {
            st.total_reads++;
            int l = static_cast<int>(s1.size());
            if (l > st.max_len) st.max_len = l;
            if (sampled < sample_limit) {
                lengths.push_back(l);
                sum_len += static_cast<double>(l);
                sampled++;
            }
        }
        if (ok2) {
            st.total_reads++;
            int l = static_cast<int>(s2.size());
            if (l > st.max_len) st.max_len = l;
            if (sampled < sample_limit) {
                lengths.push_back(l);
                sum_len += static_cast<double>(l);
                sampled++;
            }
        }
        if (sampled >= sample_limit) break;
    }
    st.total_pairs = pairs;
    if (!lengths.empty()) {
        st.mean_len = sum_len / static_cast<double>(lengths.size());
        std::sort(lengths.begin(), lengths.end());
        size_t idx = static_cast<size_t>(0.90 * static_cast<double>(lengths.size() - 1));
        st.p90_len = lengths[idx];
    }
    return st;
}

// 4-bit lossless base LUT: A/C/G/T/N/a/c/g/t/n -> 0..9 (other chars fallback to 'N'=4)
inline constexpr std::array<uint8_t, 256> make_char_to_4bit_lut() noexcept {
    std::array<uint8_t, 256> lut{};
    for (size_t i = 0; i < 256; ++i) lut[i] = 4u;
    lut[static_cast<unsigned char>('A')] = 0u;
    lut[static_cast<unsigned char>('C')] = 1u;
    lut[static_cast<unsigned char>('G')] = 2u;
    lut[static_cast<unsigned char>('T')] = 3u;
    lut[static_cast<unsigned char>('N')] = 4u;
    lut[static_cast<unsigned char>('a')] = 5u;
    lut[static_cast<unsigned char>('c')] = 6u;
    lut[static_cast<unsigned char>('g')] = 7u;
    lut[static_cast<unsigned char>('t')] = 8u;
    lut[static_cast<unsigned char>('n')] = 9u;
    return lut;
}

inline constexpr std::array<uint8_t, 256> CHAR_TO_4BIT_LUT = make_char_to_4bit_lut();
inline constexpr char BIT4_TO_CHAR_LUT[16] = {
    'A', 'C', 'G', 'T', 'N', 'a', 'c', 'g', 't', 'n', 'N', 'N', 'N', 'N', 'N', 'N'
};
inline constexpr uint8_t BIT4_TO_2BIT_LUT[16] = {
    0u, 1u, 2u, 3u, 0xFFu, 0u, 1u, 2u, 3u, 0xFFu, 0xFFu, 0xFFu, 0xFFu, 0xFFu, 0xFFu, 0xFFu
};

// Flat 4-bit packed read pool to eliminate millions of std::string heap allocations
// and repeated gzip decompression across multi-k tiers.
// Stores 2 bp per byte (lossless A/C/G/T/N/a/c/g/t/n), default cap 4.0 Gbp (~2.0 GB).
struct ReadPairPool {
    static constexpr size_t DEFAULT_MAX_TOTAL_BASES = 4000000000ULL;

    std::vector<uint8_t> data;
    std::vector<uint64_t> base_offsets; // length = num_slots + 1; if has_r2, slots are (2*i, 2*i+1)
    size_t total_bases = 0;
    size_t total_pairs = 0;
    bool has_r2 = false;
    bool loaded = false;

    inline size_t pair_count() const noexcept { return total_pairs; }

    inline size_t slot_count() const noexcept {
        return base_offsets.empty() ? 0u : (base_offsets.size() - 1u);
    }

    inline size_t r1_slot(size_t pair_idx) const noexcept {
        return has_r2 ? (pair_idx << 1) : pair_idx;
    }

    inline size_t r2_slot(size_t pair_idx) const noexcept {
        return (pair_idx << 1) + 1u;
    }

    inline size_t seq_len(size_t slot) const noexcept {
        return static_cast<size_t>(base_offsets[slot + 1u] - base_offsets[slot]);
    }

    inline size_t r1_len(size_t pair_idx) const noexcept {
        return seq_len(r1_slot(pair_idx));
    }

    inline size_t r2_len(size_t pair_idx) const noexcept {
        return has_r2 ? seq_len(r2_slot(pair_idx)) : 0u;
    }

    inline uint8_t nibble_at(uint64_t base_pos) const noexcept {
        uint8_t byte = data[static_cast<size_t>(base_pos >> 1)];
        return (base_pos & 1ULL) ? static_cast<uint8_t>(byte & 0x0Fu) : static_cast<uint8_t>(byte >> 4);
    }

    inline uint8_t base_2bit_at(uint64_t base_pos) const noexcept {
        return BIT4_TO_2BIT_LUT[nibble_at(base_pos)];
    }

    inline void append_seq(std::string_view s) {
        if (base_offsets.empty()) base_offsets.push_back(0ULL);
        uint64_t pos = total_bases;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t nib = CHAR_TO_4BIT_LUT[static_cast<unsigned char>(s[i])];
            if ((pos & 1ULL) == 0ULL) {
                data.push_back(static_cast<uint8_t>(nib << 4));
            } else {
                data.back() |= nib;
            }
            pos++;
        }
        total_bases = static_cast<size_t>(pos);
        base_offsets.push_back(pos);
    }

    void decode_slot_into(size_t slot, std::string& out) const {
        uint64_t b0 = base_offsets[slot];
        uint64_t b1 = base_offsets[slot + 1u];
        size_t len = static_cast<size_t>(b1 - b0);
        out.resize(len);
        for (size_t i = 0; i < len; ++i) {
            out[i] = BIT4_TO_CHAR_LUT[nibble_at(b0 + i)];
        }
    }

    std::string decode_slot(size_t slot) const {
        std::string s;
        decode_slot_into(slot, s);
        return s;
    }

    inline void decode_r1_into(size_t pair_idx, std::string& out) const {
        decode_slot_into(r1_slot(pair_idx), out);
    }

    inline void decode_r2_into(size_t pair_idx, std::string& out) const {
        if (!has_r2) {
            out.clear();
            return;
        }
        decode_slot_into(r2_slot(pair_idx), out);
    }

    inline std::string get_r1(size_t pair_idx) const {
        return decode_slot(r1_slot(pair_idx));
    }

    inline std::string get_r2(size_t pair_idx) const {
        return has_r2 ? decode_slot(r2_slot(pair_idx)) : std::string{};
    }

    template <typename Callback>
    void for_each_pair(Callback&& cb) const {
        if (!loaded) return;
        std::string s1, s2;
        for (size_t i = 0; i < total_pairs; ++i) {
            decode_r1_into(i, s1);
            if (has_r2) {
                decode_r2_into(i, s2);
            } else {
                s2.clear();
            }
            cb(i, std::string_view(s1), std::string_view(s2));
        }
    }

    void clear_storage() {
        data.clear();
        data.shrink_to_fit();
        base_offsets.clear();
        base_offsets.shrink_to_fit();
        total_bases = 0;
        total_pairs = 0;
        loaded = false;
    }

    static ReadPairPool try_load(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs = 0,
        size_t max_total_bases = DEFAULT_MAX_TOTAL_BASES
    ) {
        ReadPairPool pool;
        pool.has_r2 = (!fq2.empty() && fq2 != "-");
        FastqFileReader f1(fq1);
        FastqFileReader f2(pool.has_r2 ? fq2 : "");
        if (!f1.is_open()) return pool;

        pool.base_offsets.reserve(262144);
        pool.base_offsets.push_back(0ULL);
        pool.data.reserve(std::min<size_t>(max_total_bases / 2 + 16, 16ULL * 1024 * 1024));

        std::string s1, s2;
        while (true) {
            if (max_pairs > 0 && pool.total_pairs >= max_pairs) break;
            bool ok1 = f1.next_seq(s1);
            bool ok2 = (pool.has_r2 && f2.is_open()) ? f2.next_seq(s2) : false;
            if (!ok1 && !ok2) break;
            size_t add_bases = (ok1 ? s1.size() : 0) + (ok2 ? s2.size() : 0);
            if (pool.total_bases + add_bases > max_total_bases) {
                // Exceeds memory cap: abort caching and fall back to streaming
                pool.clear_storage();
                return pool;
            }
            pool.append_seq(ok1 ? std::string_view(s1) : std::string_view{});
            if (pool.has_r2) {
                pool.append_seq(ok2 ? std::string_view(s2) : std::string_view{});
            }
            pool.total_pairs++;
        }
        pool.loaded = true;
        return pool;
    }

    ReadLengthStats compute_length_stats(size_t sample_limit = 20000) const {
        ReadLengthStats st;
        st.total_pairs = total_pairs;
        const size_t nslots = slot_count();
        std::vector<int> lens;
        lens.reserve(std::min(sample_limit, nslots));
        double sum_len = 0.0;
        for (size_t i = 0; i < nslots; ++i) {
            size_t l = seq_len(i);
            if (l == 0) continue;
            st.total_reads++;
            int il = static_cast<int>(l);
            if (il > st.max_len) st.max_len = il;
            if (lens.size() < sample_limit) {
                lens.push_back(il);
                sum_len += static_cast<double>(il);
            }
        }
        if (!lens.empty()) {
            st.mean_len = sum_len / static_cast<double>(lens.size());
            std::sort(lens.begin(), lens.end());
            st.p90_len = lens[static_cast<size_t>(0.90 * static_cast<double>(lens.size() - 1))];
        }
        return st;
    }
};

// Segmented exact + log-binned coverage histogram
// Bins [0..511]: exact 1-coverage per bin
// Bins [512..815]: 19 octaves [2^9, 2^28) x 16 sub-bins per octave
// Bin  [816]: overflow >= 2^28
struct CoverageHistogram {
    static constexpr uint32_t EXACT_LIMIT = 512u;
    static constexpr size_t FIRST_LOG_EXP = 9u;
    static constexpr size_t MAX_LOG_EXP = 28u; // exclusive upper bound (2^28)
    static constexpr size_t SUB_BINS_PER_OCTAVE = 16u;
    static constexpr size_t SUB_SHIFT_BITS = 4u; // log2(16)
    static constexpr size_t NUM_OCTAVES = MAX_LOG_EXP - FIRST_LOG_EXP; // 19
    static constexpr size_t OVERFLOW_BIN = EXACT_LIMIT + NUM_OCTAVES * SUB_BINS_PER_OCTAVE; // 816
    static constexpr size_t total_bins = OVERFLOW_BIN + 1u; // 817

    std::array<uint64_t, total_bins> bins{};

    static inline constexpr size_t bucket_of(uint32_t c) noexcept {
        if (c < EXACT_LIMIT) return static_cast<size_t>(c);
        uint32_t exp = static_cast<uint32_t>(std::bit_width(c) - 1);
        if (exp >= MAX_LOG_EXP) return OVERFLOW_BIN;
        uint32_t sub = (c >> (exp - SUB_SHIFT_BITS)) & (SUB_BINS_PER_OCTAVE - 1u);
        return static_cast<size_t>(EXACT_LIMIT) + static_cast<size_t>(exp - FIRST_LOG_EXP) * SUB_BINS_PER_OCTAVE + static_cast<size_t>(sub);
    }

    static inline constexpr uint32_t bucket_rep(size_t b) noexcept {
        if (b < EXACT_LIMIT) return static_cast<uint32_t>(b);
        if (b >= OVERFLOW_BIN) return (1u << MAX_LOG_EXP);
        size_t idx = b - EXACT_LIMIT;
        uint32_t exp = static_cast<uint32_t>(FIRST_LOG_EXP + idx / SUB_BINS_PER_OCTAVE);
        uint32_t sub = static_cast<uint32_t>(idx % SUB_BINS_PER_OCTAVE);
        uint32_t shift = exp - SUB_SHIFT_BITS;
        uint32_t lo = (1u << exp) + (sub << shift);
        uint32_t half = 1u << (shift - 1u);
        return lo + half;
    }

    static inline constexpr uint32_t bucket_width(size_t b) noexcept {
        if (b < EXACT_LIMIT) return 1u;
        if (b >= OVERFLOW_BIN) return (1u << MAX_LOG_EXP);
        size_t idx = b - EXACT_LIMIT;
        uint32_t exp = static_cast<uint32_t>(FIRST_LOG_EXP + idx / SUB_BINS_PER_OCTAVE);
        return 1u << (exp - SUB_SHIFT_BITS);
    }

    inline void add(uint32_t c, uint64_t delta = 1ULL) noexcept {
        if (c == 0u) return;
        bins[bucket_of(c)] += delta;
    }

    inline void merge_from(const CoverageHistogram& other) noexcept {
        for (size_t i = 1; i < total_bins; ++i) bins[i] += other.bins[i];
    }
};

// Innovation 1: Adaptive Spectral SNR Valley Estimator (supports 1x - 100,000x+)
struct SnrEstimate {
    uint32_t min_cov = 2;
    int err_peak = 0;
    int main_peak = 0;
    int valley = 0;
    bool has_clear_valley = false;
    uint64_t total_canonical_kmers = 0;
};

inline SnrEstimate estimate_spectral_snr_valley(
    const CoverageHistogram& hist,
    const std::string& mode,
    double expected_peak = 0.0
) {
    constexpr size_t N = CoverageHistogram::total_bins;
    SnrEstimate est;
    uint64_t total = 0;
    for (size_t b = 1; b < N; ++b) total += hist.bins[b];
    est.total_canonical_kmers = total;
    if (total == 0) {
        est.min_cov = 2;
        return est;
    }

    // Smooth coverage DENSITY (count / bucket_width) across bins with [0.25, 0.5, 0.25]
    // so wide log-bins (>= 512) never amplify small repeat peaks over the main peak.
    std::array<double, N> dens{};
    for (size_t b = 1; b < N; ++b) {
        dens[b] = static_cast<double>(hist.bins[b]) / static_cast<double>(CoverageHistogram::bucket_width(b));
    }
    std::array<double, N> sm{};
    sm[1] = 0.75 * dens[1] + 0.25 * dens[2];
    for (size_t b = 2; b + 1 < N; ++b) {
        sm[b] = 0.25 * dens[b - 1] + 0.50 * dens[b] + 0.25 * dens[b + 1];
    }
    sm[N - 1] = 0.25 * dens[N - 2] + 0.75 * dens[N - 1];

    // Scale-invariant log-coordinate density so wide log-bins (>= 512) compare fairly with width-1 bins
    std::array<double, N> ld{};
    for (size_t b = 1; b < N; ++b) {
        ld[b] = sm[b] * static_cast<double>(CoverageHistogram::bucket_rep(b));
    }

    // Restrict error peak strictly to [1..3] so low-depth single-copy peaks (e.g. s5 k=119 ~8x)
    // are never misclassified as sequencing error peaks when Bloom filters out 1x k-mers.
    size_t err_bin = 1;
    if (sm[1] >= sm[2]) {
        err_bin = 1;
    } else {
        for (size_t b = 2; b <= 3; ++b) {
            double rep = static_cast<double>(CoverageHistogram::bucket_rep(b));
            if (expected_peak > 0.0 && rep >= 0.5 * expected_peak) break;
            if (sm[b] >= sm[b - 1] && sm[b] >= sm[b + 1]) {
                err_bin = b;
                break;
            }
        }
    }
    est.err_peak = static_cast<int>(CoverageHistogram::bucket_rep(err_bin));

    // Locate first descent into a local minimum (valley) after err_bin
    size_t valley_bin = 0;
    bool found_valley_turn = false;
    double valley_val = std::numeric_limits<double>::infinity();
    for (size_t b = err_bin + 1; b + 1 < N; ++b) {
        double v = sm[b];
        if (v < valley_val) {
            valley_val = v;
            valley_bin = b;
        }
        if (v <= sm[b - 1] && v < sm[b + 1]) {
            valley_bin = b;
            valley_val = v;
            found_valley_turn = true;
            break;
        }
    }

    // Locate main signal peak as the highest density local maximum strictly right of err_bin
    // whose neighborhood (+/-25% coverage, at least +/-2 bins) carries >= 2% of non-error mass
    // (prevents high-copy small plasmid spikes from hijacking the main chromosomal peak).
    size_t search_start = (found_valley_turn && valley_bin > err_bin) ? (valley_bin + 1) : (err_bin + 1);
    double non_err_total = 0.0;
    for (size_t b = search_start; b < N; ++b) {
        non_err_total += static_cast<double>(hist.bins[b]);
    }
    auto find_best_peak_in_range = [&](size_t r_start, size_t r_end, size_t& sig_bin, double& sig_val, size_t& any_bin, double& any_val) {
        sig_bin = 0; sig_val = 0.0;
        any_bin = 0; any_val = 0.0;
        double range_mass = 0.0;
        for (size_t b = r_start; b <= r_end && b < N; ++b) range_mass += static_cast<double>(hist.bins[b]);
        double denom = (non_err_total > 0.0) ? non_err_total : range_mass;
        for (size_t b = r_start; b <= r_end && b < N; ++b) {
            if (b <= err_bin) continue;
            double v = sm[b];
            bool is_local_max = (b + 1 < N)
                ? (v >= sm[b - 1] && v >= sm[b + 1] && (v > sm[b - 1] || v > sm[b + 1]))
                : (v > sm[b - 1]);
            if (!is_local_max) continue;
            if (v > any_val) {
                any_val = v;
                any_bin = b;
            }
            if (denom > 0.0) {
                uint32_t rep = CoverageHistogram::bucket_rep(b);
                uint32_t lo_c = static_cast<uint32_t>(std::max(1.0, std::floor(static_cast<double>(rep) * 0.75)));
                uint32_t hi_c = static_cast<uint32_t>(std::ceil(static_cast<double>(rep) * 1.25));
                size_t lo_b = CoverageHistogram::bucket_of(lo_c);
                size_t hi_b = CoverageHistogram::bucket_of(hi_c);
                lo_b = std::min(lo_b, (b >= 2) ? (b - 2) : 0);
                hi_b = std::max(hi_b, std::min(N - 1, b + 2));
                lo_b = std::max(lo_b, r_start);
                hi_b = std::min(hi_b, N - 1);
                double mass = 0.0;
                for (size_t j = lo_b; j <= hi_b; ++j) {
                    mass += static_cast<double>(hist.bins[j]);
                }
                if (mass / denom >= 0.02 && mass > sig_val) {
                    sig_val = mass;
                    sig_bin = b;
                }
            }
        }
    };

    size_t best_sig_bin = 0, best_any_bin = 0;
    double best_sig_val = 0.0, best_any_val = 0.0;
    find_best_peak_in_range(search_start, N - 1, best_sig_bin, best_sig_val, best_any_bin, best_any_val);

    size_t main_bin = (best_sig_bin > 0) ? best_sig_bin : best_any_bin;
    double main_val = (main_bin > 0) ? sm[main_bin] : 0.0;
    est.main_peak = (main_bin > 0) ? static_cast<int>(CoverageHistogram::bucket_rep(main_bin)) : 0;

    bool is_meta = (mode == "metagenome" || mode == "meta");
    // Cross-tier expected single-copy peak guard: prevent locking onto 2x/4x repeat peaks at sparse high k
    if (expected_peak >= 4.0 && !is_meta && static_cast<double>(est.main_peak) > 1.8 * expected_peak) {
        size_t hi_exp_bin = CoverageHistogram::bucket_of(
            static_cast<uint32_t>(std::max(3.0, std::ceil(1.5 * expected_peak)))
        );
        size_t r_sig_b = 0, r_any_b = 0;
        double r_sig_v = 0.0, r_any_v = 0.0;
        find_best_peak_in_range(2u, std::min(N - 1, hi_exp_bin), r_sig_b, r_sig_v, r_any_b, r_any_v);
        if (r_sig_b > 0) {
            main_bin = r_sig_b;
            main_val = sm[main_bin];
            est.main_peak = static_cast<int>(CoverageHistogram::bucket_rep(main_bin));
        }
    }

    // Refine true global minimum between err_bin and main_bin
    size_t best_v_bin = 0;
    const bool wide_main = (main_bin > 0 && CoverageHistogram::bucket_width(main_bin) > 1u);
    if (main_bin > err_bin + 1 && main_val > 0.0) {
        best_v_bin = err_bin + 1;
        double best_vv = sm[best_v_bin];
        for (size_t b = err_bin + 1; b < main_bin; ++b) {
            double v = sm[b];
            if (v < best_vv) {
                best_vv = v;
                best_v_bin = b;
            }
        }
        double v_for_ratio = wide_main ? ld[best_v_bin] : sm[best_v_bin];
        double m_for_ratio = wide_main ? ld[main_bin] : main_val;
        double e_for_ratio = wide_main ? ld[err_bin] : sm[err_bin];
        double peak_ref = std::min(e_for_ratio, m_for_ratio);
        if (v_for_ratio <= 0.75 * m_for_ratio && (v_for_ratio <= 0.85 * peak_ref || m_for_ratio >= 20.0)) {
            if (m_for_ratio >= 0.002 * static_cast<double>(total) || hist.bins[main_bin] >= 10) {
                est.valley = static_cast<int>(CoverageHistogram::bucket_rep(best_v_bin));
                est.has_clear_valley = true;
            }
        }
    }

    if (!is_meta) {
        if (est.has_clear_valley) {
            uint32_t upper = (est.main_peak >= 200)
                ? std::max<uint32_t>(10u, static_cast<uint32_t>(est.main_peak) / 50u)
                : 10u;
            if (expected_peak >= 4.0) {
                uint32_t exp_cap = std::max<uint32_t>(2u, static_cast<uint32_t>(std::floor(0.45 * expected_peak)));
                upper = std::min(upper, exp_cap);
            }
            est.min_cov = static_cast<uint32_t>(std::clamp(est.valley, 2, static_cast<int>(upper)));
        } else {
            est.min_cov = 2;
        }
    } else {
        // Metagenome: raise to 3..4 when valley is genuinely deep (prevents high-depth valley>4 inversion back to 2)
        if (est.has_clear_valley && est.main_peak >= 25 && best_v_bin > 0 && main_bin > 0) {
            double v_for_ratio = wide_main ? ld[best_v_bin] : sm[best_v_bin];
            double m_for_ratio = wide_main ? ld[main_bin] : main_val;
            if (v_for_ratio < 0.05 * m_for_ratio) {
                est.min_cov = std::clamp<uint32_t>(static_cast<uint32_t>(est.valley), 2u, 4u);
            } else {
                est.min_cov = 2u;
            }
        } else {
            est.min_cov = 2u;
        }
    }
    return est;
}

// Backward-compatible overload for legacy 256-bin histograms
inline SnrEstimate estimate_spectral_snr_valley(
    const std::array<uint64_t, 256>& hist,
    const std::string& mode
) {
    CoverageHistogram ch;
    for (size_t c = 1; c < 256; ++c) {
        if (hist[c] > 0) ch.add(static_cast<uint32_t>(c), hist[c]);
    }
    return estimate_spectral_snr_valley(ch, mode);
}

// Predict effective k-mer depth for the next tier based on read-length overlap decay
inline double predict_next_tier_depth(
    int prev_k,
    int next_k,
    int prev_main_peak,
    double mean_read_len
) noexcept {
    if (prev_k <= 0 || prev_main_peak <= 0 || mean_read_len <= static_cast<double>(next_k)) {
        return static_cast<double>(prev_main_peak);
    }
    double num = std::max(1.0, mean_read_len - static_cast<double>(next_k) + 1.0);
    double den = std::max(1.0, mean_read_len - static_cast<double>(prev_k) + 1.0);
    return static_cast<double>(prev_main_peak) * num / den;
}

// Depth-aware early stop gate for very high k tiers (> 99) only
inline bool should_skip_high_k_tier(
    int prev_k,
    int next_k,
    int prev_main_peak,
    double mean_read_len
) noexcept {
    if (next_k <= 99) return false;
    if (prev_k <= 0 || prev_main_peak <= 0 || mean_read_len <= static_cast<double>(next_k)) return false;
    return predict_next_tier_depth(prev_k, next_k, prev_main_peak, mean_read_len) < 8.0;
}

// Generic Unitig representation (used across all k-tiers and graph stages)
struct Unitig {
    uint32_t id = 0;
    std::string seq;
    double cov = 0.0;
    bool is_circular = false;
    bool active = true;
};

// 64-sharded single-strand canonical k-mer counter with:
// - Sharded lock-free atomic blocked Bloom Filter 1x pre-filter (zero false negatives under concurrency)
// - uint32_t counts with bit 31 reserved as in-place visited flag for unitig extraction
template <typename IntType>
class CanonicalKmerTable {
public:
    static constexpr int NUM_PARTS = 64;
    static constexpr uint32_t VISITED_BIT = 0x80000000u;
    static constexpr uint32_t COUNT_MASK = 0x7FFFFFFFu;

    int k;
    int threads;
    KmerCodec<IntType> codec;
    std::array<FlatRobinHoodMap<IntType, uint32_t>, NUM_PARTS> parts;
    std::array<SpinLock, NUM_PARTS> locks;
    std::array<std::atomic<uint64_t>, NUM_PARTS> approx_1x_filtered{};

    bool bloom_enabled = true;
    size_t bloom_words_per_part = 0;
    size_t bloom_word_mask = 0;
    std::array<std::unique_ptr<std::atomic<uint64_t>[]>, NUM_PARTS> bloom_parts;

    static size_t next_pow2_size(size_t n) noexcept {
        size_t cap = 1;
        while (cap < n) cap <<= 1;
        return cap;
    }

    CanonicalKmerTable(
        int k_val,
        int n_threads,
        size_t init_per_part = 16384,
        size_t bloom_bytes_total = 0,
        bool enable_bloom = true
    )
        : k(k_val), threads(std::max(1, n_threads)), codec(k_val), bloom_enabled(enable_bloom) {
        for (int i = 0; i < NUM_PARTS; ++i) {
            parts[static_cast<size_t>(i)].reserve(init_per_part);
            approx_1x_filtered[static_cast<size_t>(i)].store(0ULL, std::memory_order_relaxed);
        }
        if (bloom_enabled) {
            size_t total_bytes = bloom_bytes_total;
            if (total_bytes == 0) {
                total_bytes = std::clamp<size_t>(
                    init_per_part * static_cast<size_t>(NUM_PARTS) * 8ULL,
                    16ULL * 1024 * 1024,
                    512ULL * 1024 * 1024
                );
            } else {
                total_bytes = std::clamp<size_t>(total_bytes, 2ULL * 1024 * 1024, 512ULL * 1024 * 1024);
            }
            size_t bytes_per_part = std::max<size_t>(32ULL * 1024, total_bytes / static_cast<size_t>(NUM_PARTS));
            size_t words = next_pow2_size(bytes_per_part / sizeof(uint64_t));
            if (words > (1ULL << 20)) words = (1ULL << 20); // cap 8 MB per shard (512 MB total)
            bloom_words_per_part = words;
            bloom_word_mask = words - 1;
            for (int i = 0; i < NUM_PARTS; ++i) {
                bloom_parts[static_cast<size_t>(i)] = std::make_unique<std::atomic<uint64_t>[]>(words);
                for (size_t w = 0; w < words; ++w) {
                    bloom_parts[static_cast<size_t>(i)][w].store(0ULL, std::memory_order_relaxed);
                }
            }
        }
    }

    static inline int part_of_hash(uint64_t h) noexcept {
        return static_cast<int>((h >> 58) & (NUM_PARTS - 1));
    }

    inline int part_of(const IntType& canon_km) const noexcept {
        return part_of_hash(KmerHasher<IntType>{}(canon_km));
    }

    inline uint64_t bloom_word_mask_of(uint64_t h, size_t& widx_out) const noexcept {
        uint64_t bh = splitmix64(h ^ 0xA0761D6478BD642FULL);
        widx_out = static_cast<size_t>(bh >> 6) & bloom_word_mask;
        uint32_t b1 = static_cast<uint32_t>(bh & 63u);
        uint32_t b2 = static_cast<uint32_t>(((bh >> 20) ^ (bh >> 40)) & 63u);
        if (b2 == b1) b2 = (b2 + 17u) & 63u;
        uint32_t b3 = static_cast<uint32_t>(((bh >> 11) ^ (bh >> 51)) & 63u);
        while (b3 == b1 || b3 == b2) b3 = (b3 + 29u) & 63u;
        return (1ULL << b1) | (1ULL << b2) | (1ULL << b3);
    }

    // Single-word 3-bit blocked atomic Bloom Filter test-and-set.
    // Linearized by a single fetch_or instruction: lower false-positive rate under large metagenomes.
    inline bool bloom_seen_before(int p, uint64_t h) noexcept {
        if (!bloom_enabled) return true;
        size_t widx = 0;
        uint64_t mask = bloom_word_mask_of(h, widx);
        uint64_t old = bloom_parts[static_cast<size_t>(p)][widx].fetch_or(mask, std::memory_order_relaxed);
        return (old & mask) == mask;
    }

    inline bool bloom_test_only(int p, uint64_t h) const noexcept {
        if (!bloom_enabled) return false;
        size_t widx = 0;
        uint64_t mask = bloom_word_mask_of(h, widx);
        uint64_t cur = bloom_parts[static_cast<size_t>(p)][widx].load(std::memory_order_relaxed);
        return (cur & mask) == mask;
    }

    inline uint32_t get_count(const IntType& canon_km) const noexcept {
        uint64_t h = KmerHasher<IntType>{}(canon_km);
        int p = part_of_hash(h);
        const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(canon_km, h);
        return ptr ? (*ptr & COUNT_MASK) : 0u;
    }

    inline void flush_bucket(int p, const std::vector<IntType>& bucket) {
        if (bucket.empty()) return;
        SpinLockGuard g(locks[static_cast<size_t>(p)]);
        auto& mp = parts[static_cast<size_t>(p)];
        if (bloom_enabled) {
            for (const auto& km : bucket) {
                mp.add_sat_init_capped(km, 2u, 1u, COUNT_MASK);
            }
        } else {
            for (const auto& km : bucket) {
                mp.add_sat_capped(km, 1u, COUNT_MASK);
            }
        }
    }

    // Parallel batch ingestion; splits on N / non-ACGT bases without dropping reads
    void ingest_batch(const std::vector<std::string>& reads) {
        int n = static_cast<int>(reads.size());
        if (n == 0) return;
        constexpr size_t BUCKET_FLUSH = 64;

        #pragma omp parallel num_threads(threads)
        {
            std::array<std::vector<IntType>, NUM_PARTS> local;
            std::array<uint64_t, NUM_PARTS> local_1x{};
            for (int p = 0; p < NUM_PARTS; ++p) local[static_cast<size_t>(p)].reserve(BUCKET_FLUSH);

            #pragma omp for schedule(dynamic, 256)
            for (int r = 0; r < n; ++r) {
                const std::string& s = reads[static_cast<size_t>(r)];
                const size_t L = s.size();
                if (L < static_cast<size_t>(k)) continue;

                IntType curr = codec.zero();
                int valid = 0;
                for (size_t i = 0; i < L; ++i) {
                    uint8_t b = char_to_2bit(s[i]);
                    if (b == 0xFF) {
                        curr = codec.zero();
                        valid = 0;
                        continue;
                    }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= k) {
                        IntType ck = codec.canonical(curr);
                        uint64_t h = KmerHasher<IntType>{}(ck);
                        int p = part_of_hash(h);
                        if (!bloom_seen_before(p, h)) {
                            local_1x[static_cast<size_t>(p)]++;
                            continue;
                        }
                        auto& bkt = local[static_cast<size_t>(p)];
                        bkt.push_back(ck);
                        if (bkt.size() >= BUCKET_FLUSH) {
                            flush_bucket(p, bkt);
                            bkt.clear();
                        }
                    }
                }
            }
            for (int p = 0; p < NUM_PARTS; ++p) {
                if (local_1x[static_cast<size_t>(p)] > 0) {
                    approx_1x_filtered[static_cast<size_t>(p)].fetch_add(local_1x[static_cast<size_t>(p)], std::memory_order_relaxed);
                }
                if (!local[static_cast<size_t>(p)].empty()) {
                    flush_bucket(p, local[static_cast<size_t>(p)]);
                }
            }
        }
    }

    // Stream R1 (+ optional R2) into canonical table
    size_t ingest_fastq_files(const std::string& fq1, const std::string& fq2, size_t max_pairs = 0) {
        FastqFileReader r1(fq1);
        bool has_r2 = (!fq2.empty() && fq2 != "-");
        FastqFileReader r2(has_r2 ? fq2 : "");
        if (!r1.is_open()) return 0;

        constexpr size_t BATCH_SIZE = 16384;
        std::vector<std::string> batch;
        batch.reserve(BATCH_SIZE);
        std::string s1, s2;
        size_t pairs = 0;

        while (true) {
            if (max_pairs > 0 && pairs >= max_pairs) break;
            bool ok1 = r1.next_seq(s1);
            bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
            if (!ok1 && !ok2) break;
            pairs++;
            if (ok1 && s1.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s1));
            if (ok2 && s2.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s2));
            if (batch.size() >= BATCH_SIZE) {
                ingest_batch(batch);
                batch.clear();
            }
        }
        if (!batch.empty()) {
            ingest_batch(batch);
            batch.clear();
        }
        return pairs;
    }

    // Zero-I/O, zero-copy ingestion directly from 4-bit packed ReadPairPool
    size_t ingest_pool(const ReadPairPool& pool) {
        const size_t nslots = pool.slot_count();
        if (!pool.loaded || nslots == 0) return 0;
        constexpr size_t BUCKET_FLUSH = 64;

        #pragma omp parallel num_threads(threads)
        {
            std::array<std::vector<IntType>, NUM_PARTS> local;
            std::array<uint64_t, NUM_PARTS> local_1x{};
            for (int p = 0; p < NUM_PARTS; ++p) local[static_cast<size_t>(p)].reserve(BUCKET_FLUSH);

            #pragma omp for schedule(static, 2048)
            for (size_t slot = 0; slot < nslots; ++slot) {
                uint64_t b0 = pool.base_offsets[slot];
                uint64_t b1 = pool.base_offsets[slot + 1u];
                if (b1 - b0 < static_cast<uint64_t>(k)) continue;
                IntType curr = codec.zero();
                int valid = 0;
                for (uint64_t i = b0; i < b1; ++i) {
                    uint8_t b = pool.base_2bit_at(i);
                    if (b == 0xFF) {
                        curr = codec.zero();
                        valid = 0;
                        continue;
                    }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= k) {
                        IntType ck = codec.canonical(curr);
                        uint64_t h = KmerHasher<IntType>{}(ck);
                        int p = part_of_hash(h);
                        if (!bloom_seen_before(p, h)) {
                            local_1x[static_cast<size_t>(p)]++;
                            continue;
                        }
                        auto& bkt = local[static_cast<size_t>(p)];
                        bkt.push_back(ck);
                        if (bkt.size() >= BUCKET_FLUSH) {
                            flush_bucket(p, bkt);
                            bkt.clear();
                        }
                    }
                }
            }
            for (int p = 0; p < NUM_PARTS; ++p) {
                if (local_1x[static_cast<size_t>(p)] > 0) {
                    approx_1x_filtered[static_cast<size_t>(p)].fetch_add(local_1x[static_cast<size_t>(p)], std::memory_order_relaxed);
                }
                if (!local[static_cast<size_t>(p)].empty()) {
                    flush_bucket(p, local[static_cast<size_t>(p)]);
                }
            }
        }
        return pool.total_pairs;
    }

    // Inject prior unitigs strictly as continuity floor for missing/sub-threshold k-mers (< min_cov).
    // Never overwrites k-mers whose measured read count is already >= min_cov.
    // Bypasses Bloom Filter to guarantee all qualifying prior continuity k-mers are protected.
    size_t inject_prior_unitigs(
        const std::vector<Unitig>& priors,
        int prev_k,
        uint32_t min_cov,
        double prior_min_cov,
        double mean_read_len = 0.0,
        int cur_main_peak = 0
    ) {
        size_t raised = 0;
        const double cov_floor_in = std::max(2.0, prior_min_cov);
        const size_t min_len = static_cast<size_t>(std::max(prev_k + 10, k));
        const double eff_upper = std::max(static_cast<double>(min_cov), 10.0);
        for (const auto& u : priors) {
            if (!u.active) continue;
            if (u.cov < cov_floor_in) continue;
            if (u.seq.size() < min_len && !u.is_circular) continue;
            // Do not propagate short low-coverage sequencing error islands into higher k-tiers
            if (!u.is_circular && u.seq.size() < 250u && u.cov < 4.0) continue;
            // Under high main peak, block short relative error islands (< 400 bp and < 3% of main peak)
            if (!u.is_circular && cur_main_peak >= 100 && u.seq.size() < 400u &&
                u.cov < 0.03 * static_cast<double>(cur_main_peak)) {
                continue;
            }

            double eff_d = u.cov;
            if (mean_read_len > static_cast<double>(k)) {
                double num = std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0);
                double den = std::max(1.0, mean_read_len - static_cast<double>(prev_k) + 1.0);
                eff_d = u.cov * num / den;
            }
            uint32_t eff_cov = static_cast<uint32_t>(std::clamp(
                std::round(eff_d),
                static_cast<double>(min_cov),
                eff_upper
            ));
            eff_cov = std::min(eff_cov, COUNT_MASK);

            std::string work;
            std::string_view sv;
            if (u.is_circular && static_cast<int>(u.seq.size()) >= k) {
                work = u.seq;
                work.append(u.seq.data(), static_cast<size_t>(k - 1));
                sv = work;
            } else {
                sv = u.seq;
            }
            if (sv.size() < static_cast<size_t>(k)) continue;

            IntType curr = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < sv.size(); ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) {
                    curr = codec.zero();
                    valid = 0;
                    continue;
                }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= k) {
                    IntType ck = codec.canonical(curr);
                    uint64_t h = KmerHasher<IntType>{}(ck);
                    int p = part_of_hash(h);
                    auto& mp = parts[static_cast<size_t>(p)];
                    uint32_t* existing = mp.find_by_hash(ck, h);
                    uint32_t cur_c = existing ? (*existing & COUNT_MASK) : 0u;
                    if (cur_c < min_cov) {
                        mp.raise_min(ck, eff_cov);
                        raised++;
                    }
                }
            }
        }
        return raised;
    }

    // Simplified read-guided Mercy k-mer gap rescue for sparse high-k (k >= 55) low main-peak tiers only.
    // Strictly disabled when k < 55, main_peak > 40, no clear valley, or min_cov < 3.
    // Requires >= 3 consecutive solid k-mers on both flanks and only promotes gap k-mers with count >= 2.
    size_t rescue_mercy_kmers(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        uint32_t min_cov,
        const SnrEstimate& snr,
        const ReadPairPool* pool = nullptr
    ) {
        if (!(k >= 55 && snr.has_clear_valley && snr.main_peak <= 40 && min_cov >= 3u)) return 0;
        const uint32_t target_cov = std::min(min_cov, COUNT_MASK);
        const size_t max_gap_len = static_cast<size_t>(k);

        auto scan_read_into = [&](
            std::string_view sv,
            std::array<std::vector<IntType>, NUM_PARTS>& local_rescue
        ) {
            if (sv.size() < static_cast<size_t>(k)) return;
            struct KPosInfo {
                IntType ck;
                int part;
                uint32_t count;
            };
            std::vector<KPosInfo> seg;
            seg.reserve(sv.size());

            auto flush_seg = [&]() {
                const size_t m = seg.size();
                if (m < 7) {
                    seg.clear();
                    return;
                }
                size_t run_solid = 0;
                bool have_left_anchor = false;
                size_t gap_start = 0;
                bool in_gap = false;
                bool gap_valid = false;
                for (size_t i = 0; i < m; ++i) {
                    if (seg[i].count >= target_cov) {
                        run_solid++;
                        if (in_gap && run_solid >= 3) {
                            size_t gap_end = i - run_solid + 1;
                            size_t gap_len = gap_end - gap_start;
                            if (gap_valid && gap_len >= 1 && gap_len <= max_gap_len) {
                                for (size_t g = gap_start; g < gap_end; ++g) {
                                    local_rescue[static_cast<size_t>(seg[g].part)].push_back(seg[g].ck);
                                }
                            }
                            in_gap = false;
                            gap_valid = false;
                            have_left_anchor = true;
                        } else if (!in_gap && run_solid >= 3) {
                            have_left_anchor = true;
                        }
                    } else {
                        if (in_gap) {
                            if (run_solid > 0) {
                                in_gap = false;
                                gap_valid = false;
                                have_left_anchor = false;
                            } else if (seg[i].count < 2u || (i - gap_start + 1) > max_gap_len) {
                                gap_valid = false;
                            }
                        } else if (have_left_anchor) {
                            in_gap = true;
                            gap_start = i;
                            gap_valid = (seg[i].count >= 2u);
                        }
                        run_solid = 0;
                    }
                }
                seg.clear();
            };

            IntType curr = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < sv.size(); ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) {
                    flush_seg();
                    curr = codec.zero();
                    valid = 0;
                    continue;
                }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= k) {
                    IntType ck = codec.canonical(curr);
                    uint64_t h = KmerHasher<IntType>{}(ck);
                    int p = part_of_hash(h);
                    const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(ck, h);
                    uint32_t c = ptr ? (*ptr & COUNT_MASK) : 0u;
                    seg.push_back({ck, p, c});
                }
            }
            flush_seg();
        };

        std::array<std::vector<IntType>, NUM_PARTS> global_rescue;
        if (pool && pool->loaded) {
            const size_t nslots = pool->slot_count();
            #pragma omp parallel num_threads(threads)
            {
                std::array<std::vector<IntType>, NUM_PARTS> local_rescue;
                std::string buf;
                #pragma omp for schedule(static, 2048)
                for (size_t slot = 0; slot < nslots; ++slot) {
                    if (pool->seq_len(slot) < static_cast<size_t>(k)) continue;
                    pool->decode_slot_into(slot, buf);
                    scan_read_into(buf, local_rescue);
                }
                #pragma omp critical(mercy_merge)
                {
                    for (int p = 0; p < NUM_PARTS; ++p) {
                        auto& src = local_rescue[static_cast<size_t>(p)];
                        auto& dst = global_rescue[static_cast<size_t>(p)];
                        dst.insert(dst.end(), src.begin(), src.end());
                    }
                }
            }
        } else {
            FastqFileReader r1(fq1);
            bool has_r2 = (!fq2.empty() && fq2 != "-");
            FastqFileReader r2(has_r2 ? fq2 : "");
            if (!r1.is_open()) return 0;

            constexpr size_t BATCH_SIZE = 16384;
            std::vector<std::string> batch;
            batch.reserve(BATCH_SIZE);
            std::string s1, s2;
            size_t pairs = 0;

            auto process_batch = [&]() {
                int n = static_cast<int>(batch.size());
                if (n == 0) return;
                #pragma omp parallel num_threads(threads)
                {
                    std::array<std::vector<IntType>, NUM_PARTS> local_rescue;
                    #pragma omp for schedule(dynamic, 256)
                    for (int i = 0; i < n; ++i) {
                        scan_read_into(batch[static_cast<size_t>(i)], local_rescue);
                    }
                    #pragma omp critical(mercy_merge)
                    {
                        for (int p = 0; p < NUM_PARTS; ++p) {
                            auto& src = local_rescue[static_cast<size_t>(p)];
                            auto& dst = global_rescue[static_cast<size_t>(p)];
                            dst.insert(dst.end(), src.begin(), src.end());
                        }
                    }
                }
            };

            while (true) {
                if (max_pairs > 0 && pairs >= max_pairs) break;
                bool ok1 = r1.next_seq(s1);
                bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
                if (!ok1 && !ok2) break;
                pairs++;
                if (ok1 && s1.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s1));
                if (ok2 && s2.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s2));
                if (batch.size() >= BATCH_SIZE) {
                    process_batch();
                    batch.clear();
                }
            }
            if (!batch.empty()) {
                process_batch();
                batch.clear();
            }
        }

        size_t rescued_unique = 0;
        #pragma omp parallel num_threads(threads) reduction(+:rescued_unique)
        {
            #pragma omp for schedule(dynamic, 1)
            for (int p = 0; p < NUM_PARTS; ++p) {
                auto& mp = parts[static_cast<size_t>(p)];
                for (const auto& ck : global_rescue[static_cast<size_t>(p)]) {
                    uint32_t* ptr = mp.find(ck);
                    if (ptr && (*ptr & COUNT_MASK) >= 2u && (*ptr & COUNT_MASK) < target_cov) {
                        *ptr = (*ptr & VISITED_BIT) | target_cov;
                        rescued_unique++;
                    }
                }
            }
        }
        return rescued_unique;
    }

    // Build segmented exact + log-binned coverage histogram
    CoverageHistogram build_histogram() const {
        CoverageHistogram global_hist;
        #pragma omp parallel num_threads(threads)
        {
            CoverageHistogram local_hist;
            #pragma omp for schedule(static)
            for (int p = 0; p < NUM_PARTS; ++p) {
                parts[static_cast<size_t>(p)].for_each([&](const IntType&, uint32_t raw_val) {
                    uint32_t c = raw_val & COUNT_MASK;
                    if (c == 0u) return;
                    local_hist.add(c);
                });
            }
            #pragma omp critical
            {
                global_hist.merge_from(local_hist);
            }
        }
        if (bloom_enabled && global_hist.bins[1] == 0) {
            uint64_t est1x = 0;
            for (int p = 0; p < NUM_PARTS; ++p) {
                est1x += approx_1x_filtered[static_cast<size_t>(p)].load(std::memory_order_relaxed);
            }
            global_hist.bins[1] = est1x;
        }
        return global_hist;
    }

    // Dead-end-guided 1x Mercy k-mer gap rescue (k >= 31, works even when Bloom filters 1x).
    // Only bridges pairs of solid dead-end k-mers connected by a read with consensus gap (<= min(k, 40) bp).
    // Guards against chaining ultra-high-depth sequencing error clouds (low-cov dead ends under high main_peak).
    size_t rescue_deadend_1x_mercy_kmers(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        uint32_t min_cov,
        const std::string& mode,
        const ReadPairPool* pool = nullptr,
        int main_peak = 0
    ) {
        if (k < 31 || min_cov < 2u) return 0;
        const bool is_meta = (mode == "metagenome" || mode == "meta");
        const size_t max_gap_len = static_cast<size_t>(std::min(k, 40));
        const uint32_t target_cov = std::min(min_cov, COUNT_MASK);

        auto is_solid_ck = [&](const IntType& ck) -> bool {
            uint64_t h = KmerHasher<IntType>{}(ck);
            int p = part_of_hash(h);
            const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(ck, h);
            return ptr != nullptr && (*ptr & COUNT_MASK) >= target_cov;
        };
        auto is_solid_orient = [&](const IntType& km) -> bool {
            return is_solid_ck(codec.canonical(km));
        };

        // 1. Collect solid dead-end k-mers (bit0: fwd right-dead, bit1: fwd left-dead, bit2: rc right-dead, bit3: rc left-dead)
        FlatRobinHoodMap<IntType, uint8_t> dead_ends(4096, 0.72f);
        auto check_right_dead = [&](const IntType& km) -> bool {
            for (uint8_t b = 0; b < 4; ++b) {
                if (is_solid_orient(codec.shift_left(km, b))) return false;
            }
            return true;
        };
        auto check_left_dead = [&](const IntType& km) -> bool {
            for (uint8_t b = 0; b < 4; ++b) {
                if (is_solid_orient(codec.shift_right(km, b))) return false;
            }
            return true;
        };
        // Parallel dead-end collection across all NUM_PARTS shards
        std::vector<std::vector<std::pair<IntType, uint8_t>>> t_dead(static_cast<size_t>(std::max(1, threads)));
        #pragma omp parallel num_threads(std::max(1, threads))
        {
            int tid = omp_get_thread_num();
            auto& local_dead = t_dead[static_cast<size_t>(tid)];
            #pragma omp for schedule(dynamic, 1)
            for (int p = 0; p < NUM_PARTS; ++p) {
                parts[static_cast<size_t>(p)].for_each([&](const IntType& ck, uint32_t raw_val) {
                    if ((raw_val & COUNT_MASK) < target_cov) return;
                    uint8_t mask = 0u;
                    if (check_right_dead(ck)) mask |= 1u;
                    if (check_left_dead(ck)) mask |= 2u;
                    IntType rc = codec.rev_comp(ck);
                    if (rc != ck) {
                        if (check_right_dead(rc)) mask |= 4u;
                        if (check_left_dead(rc)) mask |= 8u;
                    }
                    if (mask != 0u) local_dead.emplace_back(ck, mask);
                });
            }
        }
        size_t tot_dead = 0;
        for (const auto& v : t_dead) tot_dead += v.size();
        if (tot_dead == 0) return 0;
        dead_ends.reserve(tot_dead + 64u);
        for (auto& v : t_dead) {
            for (const auto& kv : v) dead_ends.set(kv.first, kv.second);
            v.clear();
            v.shrink_to_fit();
        }

        struct DeadPairKey {
            IntType l_km;
            IntType r_km;
            bool operator==(const DeadPairKey& o) const noexcept {
                return l_km == o.l_km && r_km == o.r_km;
            }
        };
        struct DeadPairHash {
            size_t operator()(const DeadPairKey& x) const noexcept {
                uint64_t h1 = KmerHasher<IntType>{}(x.l_km);
                uint64_t h2 = KmerHasher<IntType>{}(x.r_km);
                return static_cast<size_t>(splitmix64(h1 ^ splitmix64(h2 + 0x9E3779B97F4A7C15ULL)));
            }
        };
        constexpr size_t MAX_CANDS_PER_THREAD = 100000u;
        struct GapVotes {
            std::string seq;
            uint32_t votes = 0;
            bool conflict = false;
        };
        using CandMap = std::unordered_map<DeadPairKey, GapVotes, DeadPairHash>;

        auto has_right_dead = [&](const IntType& km) -> bool {
            IntType ck = codec.canonical(km);
            const uint8_t* m = dead_ends.find(ck);
            if (!m) return false;
            return (km == ck) ? ((*m & 1u) != 0u) : ((*m & 4u) != 0u);
        };
        auto has_left_dead = [&](const IntType& km) -> bool {
            IntType ck = codec.canonical(km);
            const uint8_t* m = dead_ends.find(ck);
            if (!m) return false;
            return (km == ck) ? ((*m & 2u) != 0u) : ((*m & 8u) != 0u);
        };
        auto vote_cand = [&](CandMap& cmap, const IntType& l_km, const IntType& r_km, const std::string& gap_seq) {
            IntType r_rc = codec.rev_comp(r_km);
            IntType l_rc = codec.rev_comp(l_km);
            DeadPairKey key{l_km, r_km};
            std::string gseq = gap_seq;
            bool use_rc = false;
            if (r_rc < l_km || (r_rc == l_km && l_rc < r_km)) {
                use_rc = true;
                key = DeadPairKey{r_rc, l_rc};
            }
            if (use_rc) gseq = rev_comp_str(gap_seq);
            auto it = cmap.find(key);
            if (it == cmap.end()) {
                if (cmap.size() >= MAX_CANDS_PER_THREAD) return;
                cmap.emplace(key, GapVotes{std::move(gseq), 1u, false});
            } else {
                if (it->second.seq == gseq) {
                    it->second.votes++;
                } else {
                    it->second.conflict = true;
                }
            }
        };

        auto scan_read = [&](std::string_view sv, CandMap& local_map) {
            const size_t L = sv.size();
            if (L < static_cast<size_t>(k) + 3u) return;
            struct PosKm { IntType km; uint32_t solid; size_t pos; };
            std::vector<PosKm> seg;
            seg.reserve(L);

            auto flush = [&]() {
                const size_t m = seg.size();
                if (m < 5) { seg.clear(); return; }
                size_t run = 0;
                bool in_gap = false;
                size_t gap_start = 0;
                IntType l_anchor = codec.zero();
                for (size_t i = 0; i < m; ++i) {
                    if (seg[i].solid) {
                        run++;
                        if (in_gap && run >= 2) {
                            size_t gap_end = i - run + 1;
                            size_t gap_len = gap_end - gap_start;
                            if (gap_len >= 1 && gap_len <= max_gap_len && has_left_dead(seg[gap_end].km)) {
                                // gap_seq covers bases starting at seg[gap_start].pos through seg[gap_end].pos + k - 1
                                size_t sub_pos = seg[gap_start].pos;
                                size_t sub_len = (seg[gap_end].pos - seg[gap_start].pos) + static_cast<size_t>(k);
                                if (sub_pos + sub_len <= L) {
                                    vote_cand(local_map, l_anchor, seg[gap_end].km, std::string(sv.substr(sub_pos, sub_len)));
                                }
                            }
                            in_gap = false;
                        }
                    } else {
                        if (!in_gap && run >= 2 && has_right_dead(seg[i - 1].km)) {
                            in_gap = true;
                            gap_start = i;
                            l_anchor = seg[i - 1].km;
                        } else if (in_gap && (i - gap_start + 1 > max_gap_len || run > 0)) {
                            in_gap = false;
                        }
                        run = 0;
                    }
                }
                seg.clear();
            };

            IntType curr = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < L; ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) { flush(); curr = codec.zero(); valid = 0; continue; }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= k) {
                    seg.push_back({curr, is_solid_orient(curr) ? 1u : 0u, i + 1 - static_cast<size_t>(k)});
                }
            }
            flush();
        };

        std::vector<CandMap> t_maps(static_cast<size_t>(threads));
        if (pool && pool->loaded) {
            const size_t nslots = pool->slot_count();
            #pragma omp parallel num_threads(threads)
            {
                int tid = omp_get_thread_num();
                auto& lm = t_maps[static_cast<size_t>(tid)];
                std::string buf;
                #pragma omp for schedule(static, 2048)
                for (size_t slot = 0; slot < nslots; ++slot) {
                    if (pool->seq_len(slot) < static_cast<size_t>(k) + 3u) continue;
                    pool->decode_slot_into(slot, buf);
                    scan_read(buf, lm);
                }
            }
        } else {
            FastqFileReader r1(fq1);
            bool has_r2 = (!fq2.empty() && fq2 != "-");
            FastqFileReader r2(has_r2 ? fq2 : "");
            if (!r1.is_open()) return 0;
            constexpr size_t BS = 16384;
            std::vector<std::string> batch;
            batch.reserve(BS);
            std::string s1, s2;
            size_t pairs = 0;
            auto flush_b = [&]() {
                int nb = static_cast<int>(batch.size());
                if (nb == 0) return;
                #pragma omp parallel num_threads(threads)
                {
                    int tid = omp_get_thread_num();
                    auto& lm = t_maps[static_cast<size_t>(tid)];
                    #pragma omp for schedule(dynamic, 256)
                    for (int i = 0; i < nb; ++i) scan_read(batch[static_cast<size_t>(i)], lm);
                }
            };
            while (true) {
                if (max_pairs > 0 && pairs >= max_pairs) break;
                bool ok1 = r1.next_seq(s1);
                bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
                if (!ok1 && !ok2) break;
                pairs++;
                if (ok1 && s1.size() >= static_cast<size_t>(k) + 3u) batch.push_back(std::move(s1));
                if (ok2 && s2.size() >= static_cast<size_t>(k) + 3u) batch.push_back(std::move(s2));
                if (batch.size() >= BS) { flush_b(); batch.clear(); }
            }
            if (!batch.empty()) { flush_b(); batch.clear(); }
        }

        CandMap global_cands;
        for (auto& lm : t_maps) {
            for (auto& kv : lm) {
                auto it = global_cands.find(kv.first);
                if (it == global_cands.end()) {
                    global_cands.emplace(kv.first, std::move(kv.second));
                } else {
                    if (kv.second.conflict || it->second.seq != kv.second.seq) {
                        it->second.conflict = true;
                    } else {
                        it->second.votes += kv.second.votes;
                    }
                }
            }
            lm.clear();
        }

        size_t rescued_kmers = 0;
        for (const auto& kv : global_cands) {
            if (kv.second.conflict || kv.second.seq.size() < static_cast<size_t>(k)) continue;
            uint32_t c_l = get_count(codec.canonical(kv.first.l_km));
            uint32_t c_r = get_count(codec.canonical(kv.first.r_km));
            uint32_t cov_end = std::min(c_l, c_r);
            // Under ultra-high main peak (>= 150), block chaining low-coverage error clouds (<= 5% peak)
            if (main_peak >= 150 && static_cast<double>(cov_end) < 0.05 * static_cast<double>(main_peak) && kv.second.votes < 3u) {
                continue;
            }
            // Reject extreme asymmetric error-tip-to-backbone junctions
            uint32_t cov_max = std::max(c_l, c_r);
            if (cov_max >= 50u && cov_end * 20u < cov_max && kv.second.votes < 3u) {
                continue;
            }
            uint32_t req_votes = (cov_end >= 60u) ? 2u : ((is_meta && cov_end > 20u) ? 2u : 1u);
            if (kv.second.votes < req_votes) continue;

            IntType curr = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < kv.second.seq.size(); ++i) {
                uint8_t b = char_to_2bit(kv.second.seq[i]);
                if (b == 0xFF) { curr = codec.zero(); valid = 0; continue; }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= k) {
                    IntType ck = codec.canonical(curr);
                    uint64_t h = KmerHasher<IntType>{}(ck);
                    int p = part_of_hash(h);
                    auto& mp = parts[static_cast<size_t>(p)];
                    uint32_t* ptr = mp.find_by_hash(ck, h);
                    uint32_t cur_c = ptr ? (*ptr & COUNT_MASK) : 0u;
                    if (cur_c < target_cov) {
                        mp.raise_min(ck, target_cov);
                        rescued_kmers++;
                    }
                }
            }
        }
        return rescued_kmers;
    }

    void clear_visited_bits() {
        for (int p = 0; p < NUM_PARTS; ++p) {
            parts[static_cast<size_t>(p)].for_each_mut([](const IntType&, uint32_t& val) {
                val &= COUNT_MASK;
            });
        }
    }

    size_t total_entries() const noexcept {
        size_t s = 0;
        for (int p = 0; p < NUM_PARTS; ++p) s += parts[static_cast<size_t>(p)].size();
        return s;
    }

    // Strict bidirected non-branching compacted unitig extraction.
    // Reuses bit 31 of count values as visited flag (zero extra hash table / solid vector).
    std::vector<Unitig> extract_compacted_unitigs(uint32_t min_cov) {
        std::vector<Unitig> out;
        if (k < 2) return out;
        const size_t max_edges_guard = total_entries() + 2u;
        if (max_edges_guard <= 2u) return out;

        auto lookup_slot = [&](const IntType& oriented_km) -> uint32_t* {
            IntType ck = codec.canonical(oriented_km);
            uint64_t h = KmerHasher<IntType>{}(ck);
            int p = part_of_hash(h);
            return parts[static_cast<size_t>(p)].find_by_hash(ck, h);
        };

        auto lookup_slot_ck = [&](const IntType& ck) -> uint32_t* {
            uint64_t h = KmerHasher<IntType>{}(ck);
            int p = part_of_hash(h);
            return parts[static_cast<size_t>(p)].find_by_hash(ck, h);
        };

        auto is_solid = [&](const IntType& oriented_km) -> bool {
            const uint32_t* ptr = lookup_slot(oriented_km);
            return ptr != nullptr && (*ptr & COUNT_MASK) >= min_cov;
        };

        auto is_palindrome_k1 = [&](const IntType& k1) -> bool {
            return k1 == codec.rev_comp_k1(k1);
        };

        auto next_unique_out = [&](const IntType& curr_edge, IntType& out_edge) -> bool {
            IntType v = codec.suffix_k1(curr_edge);
            if (is_palindrome_k1(v)) return false;
            IntType v_in_base = codec.shift_left(curr_edge, 0);
            int in_deg = 0;
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_in = codec.shift_right(v_in_base, b);
                if (is_solid(cand_in)) in_deg++;
            }
            if (in_deg != 1) return false;
            int out_deg = 0;
            IntType saved = codec.zero();
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_out = codec.shift_left(curr_edge, b);
                if (is_solid(cand_out)) {
                    out_deg++;
                    saved = cand_out;
                }
            }
            if (out_deg != 1) return false;
            if (saved == codec.rev_comp(curr_edge)) return false;
            out_edge = saved;
            return true;
        };

        auto prev_unique_in = [&](const IntType& curr_edge, IntType& in_edge) -> bool {
            IntType u = codec.prefix_k1(curr_edge);
            if (is_palindrome_k1(u)) return false;
            IntType u_out_base = codec.shift_right(curr_edge, 0);
            int out_deg = 0;
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_out = codec.shift_left(u_out_base, b);
                if (is_solid(cand_out)) out_deg++;
            }
            if (out_deg != 1) return false;
            int in_deg = 0;
            IntType saved = codec.zero();
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_in = codec.shift_right(curr_edge, b);
                if (is_solid(cand_in)) {
                    in_deg++;
                    saved = cand_in;
                }
            }
            if (in_deg != 1) return false;
            if (saved == codec.rev_comp(curr_edge)) return false;
            in_edge = saved;
            return true;
        };

        std::vector<IntType> right_edges;
        std::vector<IntType> left_edges;
        std::vector<IntType> full_edges;
        std::vector<IntType> clean_edges;
        std::vector<uint32_t> clean_covs;
        uint32_t next_id = 1;

        for (int p = 0; p < NUM_PARTS; ++p) {
            parts[static_cast<size_t>(p)].for_each_mut([&](const IntType& seed_ck, uint32_t& seed_val) {
                if ((seed_val & VISITED_BIT) != 0u) return;
                if ((seed_val & COUNT_MASK) < min_cov) return;

                right_edges.clear();
                left_edges.clear();
                full_edges.clear();
                clean_edges.clear();
                clean_covs.clear();

                IntType seed = seed_ck;
                IntType seed_rc = codec.rev_comp(seed);
                bool is_cycle = false;

                IntType curr = seed;
                while (true) {
                    IntType nxt = codec.zero();
                    if (!next_unique_out(curr, nxt)) break;
                    if (nxt == seed) {
                        is_cycle = true;
                        break;
                    }
                    IntType nxt_ck = codec.canonical(nxt);
                    if (nxt_ck == seed_ck) break;
                    const uint32_t* nptr = lookup_slot_ck(nxt_ck);
                    if (!nptr || (*nptr & VISITED_BIT) != 0u) break;
                    if (nxt == curr) {
                        is_cycle = true;
                        break;
                    }
                    if (!right_edges.empty() && nxt_ck == codec.canonical(right_edges.back())) break;
                    right_edges.push_back(nxt);
                    curr = nxt;
                    if (right_edges.size() > max_edges_guard) break;
                }

                if (!is_cycle) {
                    curr = seed;
                    while (true) {
                        IntType prv = codec.zero();
                        if (!prev_unique_in(curr, prv)) break;
                        if (prv == seed) {
                            is_cycle = true;
                            break;
                        }
                        IntType prv_ck = codec.canonical(prv);
                        if (prv_ck == seed_ck) break;
                        const uint32_t* pptr = lookup_slot_ck(prv_ck);
                        if (!pptr || (*pptr & VISITED_BIT) != 0u) break;
                        if (prv == curr) {
                            is_cycle = true;
                            break;
                        }
                        if (!left_edges.empty() && prv_ck == codec.canonical(left_edges.back())) break;
                        left_edges.push_back(prv);
                        curr = prv;
                        if (left_edges.size() > max_edges_guard) break;
                    }
                }

                full_edges.reserve(left_edges.size() + 1 + right_edges.size());
                for (int i = static_cast<int>(left_edges.size()) - 1; i >= 0; --i) {
                    full_edges.push_back(left_edges[static_cast<size_t>(i)]);
                }
                full_edges.push_back(seed);
                for (const auto& e : right_edges) full_edges.push_back(e);

                // Truncate strictly on encountering an already-visited edge (never skip-stitch)
                clean_edges.reserve(full_edges.size());
                clean_covs.reserve(full_edges.size());
                for (const auto& e : full_edges) {
                    uint32_t* eptr = lookup_slot(e);
                    if (!eptr) {
                        is_cycle = false;
                        break;
                    }
                    if ((*eptr & VISITED_BIT) != 0u) {
                        if (!clean_edges.empty()) {
                            is_cycle = false;
                            break;
                        }
                        continue;
                    }
                    *eptr |= VISITED_BIT;
                    clean_edges.push_back(e);
                    clean_covs.push_back(*eptr & COUNT_MASK);
                }
                if (clean_edges.empty()) return;

                if (is_cycle) {
                    IntType first_e = clean_edges.front();
                    IntType last_e = clean_edges.back();
                    if (codec.suffix_k1(last_e) != codec.prefix_k1(first_e)) {
                        is_cycle = false;
                    }
                    if (first_e == seed_rc && clean_edges.size() == 1) {
                        is_cycle = false;
                    }
                    if (clean_edges.size() < 500) {
                        is_cycle = false;
                    }
                }

                std::string seq;
                if (is_cycle) {
                    seq.reserve(clean_edges.size());
                    for (const auto& e : clean_edges) {
                        seq.push_back(bit2_to_char(codec.first_base(e)));
                    }
                } else {
                    seq = codec.decode(clean_edges[0]);
                    seq.reserve(static_cast<size_t>(k) + clean_edges.size() - 1);
                    for (size_t i = 1; i < clean_edges.size(); ++i) {
                        seq.push_back(bit2_to_char(codec.last_base(clean_edges[i])));
                    }
                }

                double cov_sum = 0.0;
                size_t cov_n = 0;
                if (!is_cycle && clean_covs.size() >= 3) {
                    for (size_t i = 1; i + 1 < clean_covs.size(); ++i) {
                        cov_sum += static_cast<double>(clean_covs[i]);
                        cov_n++;
                    }
                } else {
                    for (uint32_t cv : clean_covs) {
                        cov_sum += static_cast<double>(cv);
                        cov_n++;
                    }
                }
                double avg_cov = (cov_n > 0) ? (cov_sum / static_cast<double>(cov_n)) : static_cast<double>(min_cov);

                Unitig u;
                u.id = next_id++;
                u.seq = std::move(seq);
                u.cov = avg_cov;
                u.is_circular = is_cycle;
                u.active = true;
                out.push_back(std::move(u));
            });
        }

        return out;
    }
};

// Banded Levenshtein edit distance for Bubble similarity check (reusable scratch buffers)
inline int banded_edit_distance(
    std::string_view a,
    std::string_view b,
    int max_band,
    std::vector<int>& prev,
    std::vector<int>& curr
) {
    int n = static_cast<int>(a.size());
    int m = static_cast<int>(b.size());
    if (std::abs(n - m) > max_band) return max_band + 1;
    if (n == 0) return m;
    if (m == 0) return n;

    const int INF = max_band + 10000;
    const size_t need = static_cast<size_t>(m + 1);
    if (prev.size() < need) prev.resize(need);
    if (curr.size() < need) curr.resize(need);
    std::fill(prev.begin(), prev.begin() + static_cast<ptrdiff_t>(need), INF);
    for (int j = 0; j <= std::min(m, max_band); ++j) prev[static_cast<size_t>(j)] = j;

    for (int i = 1; i <= n; ++i) {
        int j_start = std::max(0, i - max_band);
        int j_end = std::min(m, i + max_band);
        std::fill(curr.begin() + j_start, curr.begin() + j_end + 1, INF);
        if (j_start == 0) curr[0] = i;
        int row_min = INF;
        for (int j = std::max(1, j_start); j <= j_end; ++j) {
            int cost = (a[static_cast<size_t>(i - 1)] == b[static_cast<size_t>(j - 1)]) ? 0 : 1;
            int val = prev[static_cast<size_t>(j - 1)] + cost;
            if (prev[static_cast<size_t>(j)] + 1 < val) val = prev[static_cast<size_t>(j)] + 1;
            if (curr[static_cast<size_t>(j - 1)] + 1 < val) val = curr[static_cast<size_t>(j - 1)] + 1;
            curr[static_cast<size_t>(j)] = val;
            if (val < row_min) row_min = val;
        }
        if (row_min > max_band) return max_band + 1;
        prev.swap(curr);
    }
    return prev[static_cast<size_t>(m)];
}

inline int banded_edit_distance(std::string_view a, std::string_view b, int max_band) {
    std::vector<int> prev, curr;
    return banded_edit_distance(a, b, max_band, prev, curr);
}

// Oriented edge endpoint: node u, dir 0 = forward seq(u), dir 1 = rc(seq(u))
struct OrientNode {
    uint32_t u = 0;
    uint8_t dir = 0; // 0 or 1
    bool operator==(const OrientNode& o) const noexcept { return u == o.u && dir == o.dir; }
    bool operator!=(const OrientNode& o) const noexcept { return !(*this == o); }
    inline OrientNode rc() const noexcept { return {u, static_cast<uint8_t>(1u - dir)}; }
};

struct RepeatNodeReport {
    uint32_t unitig_id = 0;
    size_t length = 0;
    int in_deg = 0;
    int out_deg = 0;
    bool resolved = false;
    std::string reason;
    int supporting_pairs = 0;
};

struct RepeatReport {
    std::string status = "FULLY_RESOLVABLE";
    bool insert_estimated = false;
    double insert_mean = 0.0;
    double insert_std = 0.0;
    size_t n_unique_kmers = 0;
    size_t n_mapped_pairs = 0;
    size_t n_spanning_pairs = 0;
    int n_repeat_nodes = 0;
    int n_resolved_repeats = 0;
    int n_unresolved_repeats = 0;
    std::vector<RepeatNodeReport> nodes;
};

// Bidirected Unitig Graph with iterative simplification and FR repeat resolution
class BidirectedUnitigGraph {
public:
    int k = 31;
    int overlap = 30;
    std::vector<Unitig> nodes;
    // out_adj[u * 2 + dir] = list of target OrientNodes reached from the 3' end of (u, dir)
    // Duality invariant: (u, du) -> (v, dv)  iff  (v, 1-dv) -> (u, 1-du)
    std::vector<std::vector<OrientNode>> out_adj;

    explicit BidirectedUnitigGraph(int k_val) : k(k_val), overlap(k_val - 1) {}

    inline size_t idx_of(OrientNode n) const noexcept {
        return static_cast<size_t>(n.u) * 2u + static_cast<size_t>(n.dir);
    }

    inline std::vector<OrientNode>& outs(OrientNode n) noexcept {
        return out_adj[idx_of(n)];
    }

    inline const std::vector<OrientNode>& outs(OrientNode n) const noexcept {
        return out_adj[idx_of(n)];
    }

    // In-neighbors of (u, dir) are rc of out-neighbors of (u, 1 - dir)
    inline std::vector<OrientNode> ins(OrientNode n) const {
        const auto& r_outs = outs(n.rc());
        std::vector<OrientNode> res;
        res.reserve(r_outs.size());
        for (const auto& t : r_outs) res.push_back(t.rc());
        return res;
    }

    inline int out_deg(OrientNode n) const noexcept { return static_cast<int>(outs(n).size()); }
    inline int in_deg(OrientNode n) const noexcept { return static_cast<int>(outs(n.rc()).size()); }

    inline bool has_edge(OrientNode a, OrientNode b) const noexcept {
        const auto& v = outs(a);
        return std::find(v.begin(), v.end(), b) != v.end();
    }

    inline void add_edge(OrientNode a, OrientNode b) {
        if (!has_edge(a, b)) outs(a).push_back(b);
        OrientNode br = b.rc();
        OrientNode ar = a.rc();
        if (!has_edge(br, ar)) outs(br).push_back(ar);
    }

    inline void remove_edge(OrientNode a, OrientNode b) {
        auto erase_one = [](std::vector<OrientNode>& vec, OrientNode target) {
            auto it = std::find(vec.begin(), vec.end(), target);
            if (it != vec.end()) vec.erase(it);
        };
        erase_one(outs(a), b);
        erase_one(outs(b.rc()), a.rc());
    }

    inline void deactivate_node(uint32_t u) {
        if (!nodes[u].active) return;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode n{u, d};
            auto copy_outs = outs(n);
            for (const auto& t : copy_outs) remove_edge(n, t);
        }
        nodes[u].active = false;
        nodes[u].seq.clear();
    }

    inline std::string orient_seq(OrientNode n) const {
        return (n.dir == 0) ? nodes[n.u].seq : rev_comp_str(nodes[n.u].seq);
    }

    static inline char comp_base_char(char c) noexcept {
        switch (c) {
            case 'A': return 'T';
            case 'a': return 't';
            case 'C': return 'G';
            case 'c': return 'g';
            case 'G': return 'C';
            case 'g': return 'c';
            case 'T': return 'A';
            case 't': return 'a';
            default: return c;
        }
    }

    inline void append_orient_seq(std::string& dst, OrientNode n, size_t skip_prefix) const {
        const std::string& s = nodes[n.u].seq;
        if (s.size() <= skip_prefix) return;
        if (n.dir == 0) {
            dst.append(s.data() + skip_prefix, s.size() - skip_prefix);
        } else {
            size_t len = s.size() - skip_prefix;
            for (size_t i = len; i-- > 0; ) {
                dst.push_back(comp_base_char(s[i]));
            }
        }
    }

    // Build exact (k-1)-mer overlap graph from extracted unitigs using compact uint256_kmer FlatRobinHoodMap
    void build_from_unitigs(std::vector<Unitig> unitigs) {
        nodes = std::move(unitigs);
        for (uint32_t i = 0; i < static_cast<uint32_t>(nodes.size()); ++i) {
            nodes[i].id = i;
        }
        out_adj.assign(nodes.size() * 2u, {});
        if (overlap <= 0 || overlap > 128 || nodes.empty()) return;

        KmerCodec<uint256_kmer> k1_codec(overlap);
        FlatRobinHoodMap<uint256_kmer, std::vector<OrientNode>> starts(nodes.size() * 2u + 16, 0.72f);

        auto get_start_k1 = [&](OrientNode n, uint256_kmer& out_key) -> bool {
            const auto& s = nodes[n.u].seq;
            if (static_cast<int>(s.size()) < overlap) return false;
            if (n.dir == 0) {
                return k1_codec.encode(std::string_view(s.data(), static_cast<size_t>(overlap)), 0, out_key);
            } else {
                uint256_kmer tail_km;
                if (!k1_codec.encode(std::string_view(s.data() + s.size() - overlap, static_cast<size_t>(overlap)), 0, tail_km)) {
                    return false;
                }
                out_key = k1_codec.rev_comp(tail_km);
                return true;
            }
        };

        auto get_end_k1 = [&](OrientNode n, uint256_kmer& out_key) -> bool {
            const auto& s = nodes[n.u].seq;
            if (static_cast<int>(s.size()) < overlap) return false;
            if (n.dir == 0) {
                return k1_codec.encode(std::string_view(s.data() + s.size() - overlap, static_cast<size_t>(overlap)), 0, out_key);
            } else {
                uint256_kmer head_km;
                if (!k1_codec.encode(std::string_view(s.data(), static_cast<size_t>(overlap)), 0, head_km)) {
                    return false;
                }
                out_key = k1_codec.rev_comp(head_km);
                return true;
            }
        };

        uint256_kmer key_km;
        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode n{u, d};
                if (get_start_k1(n, key_km)) {
                    auto* vec = starts.find(key_km);
                    if (!vec) {
                        starts.set(key_km, std::vector<OrientNode>{n});
                    } else {
                        vec->push_back(n);
                    }
                }
            }
        }

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode n{u, d};
                if (!get_end_k1(n, key_km)) continue;
                const auto* vec = starts.find(key_km);
                if (!vec) continue;
                for (const auto& tgt : *vec) {
                    if (tgt == n.rc()) continue; // skip hairpin backtrack
                    add_edge(n, tgt);
                }
            }
        }
    }

    // Compact inactive node slots in O(N + E) to keep graph memory tight
    size_t compact_active_nodes() {
        const size_t n = nodes.size();
        if (n == 0) return 0;
        std::vector<uint32_t> remap(n, UINT32_MAX);
        uint32_t new_n = 0;
        for (size_t u = 0; u < n; ++u) {
            if (nodes[u].active && !nodes[u].seq.empty()) {
                remap[u] = new_n++;
            }
        }
        if (new_n == n) return 0;

        std::vector<Unitig> new_nodes;
        new_nodes.reserve(new_n);
        std::vector<std::vector<OrientNode>> new_adj(static_cast<size_t>(new_n) * 2u);

        for (size_t u = 0; u < n; ++u) {
            uint32_t nu = remap[u];
            if (nu == UINT32_MAX) continue;
            Unitig nd = std::move(nodes[u]);
            nd.id = nu;
            new_nodes.push_back(std::move(nd));
            for (uint8_t d = 0; d < 2; ++d) {
                const auto& old_v = out_adj[u * 2u + d];
                auto& new_v = new_adj[static_cast<size_t>(nu) * 2u + d];
                new_v.reserve(old_v.size());
                for (const auto& t : old_v) {
                    uint32_t nt = remap[t.u];
                    if (nt != UINT32_MAX) {
                        new_v.push_back({nt, t.dir});
                    }
                }
            }
        }
        nodes.swap(new_nodes);
        out_adj.swap(new_adj);
        return n - new_n;
    }

    // O(N + sum L) single-pass linear path tracing contraction with exact bidirected port rewiring.
    // Prevents hairpin edges (u, d) -> (u, 1-d) when merging chains with du == 1.
    size_t contract_linear_paths(bool allow_compact = false) {
        size_t total_merges = 0;

        auto can_merge_forward = [&](OrientNode a, OrientNode b) -> bool {
            if (a.u == b.u) return false;
            if (!nodes[a.u].active || nodes[a.u].is_circular) return false;
            if (!nodes[b.u].active || nodes[b.u].is_circular) return false;
            if (out_deg(a) != 1 || outs(a)[0] != b) return false;
            if (in_deg(b) != 1 || outs(b.rc())[0] != a.rc()) return false;
            return true;
        };

        auto has_mergeable_prev = [&](OrientNode n) -> bool {
            if (in_deg(n) != 1) return false;
            OrientNode p = outs(n.rc())[0].rc();
            return can_merge_forward(p, n);
        };

        auto close_single_self_loops = [&]() -> size_t {
            size_t closed = 0;
            for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                if (!nodes[u].active || nodes[u].is_circular) continue;
                OrientNode fwd{u, 0};
                if (out_deg(fwd) == 1 && in_deg(fwd) == 1 && outs(fwd)[0] == fwd) {
                    if (static_cast<int>(nodes[u].seq.size()) > overlap) {
                        size_t circ_len = nodes[u].seq.size() - static_cast<size_t>(overlap);
                        if (std::memcmp(
                                nodes[u].seq.data(),
                                nodes[u].seq.data() + circ_len,
                                static_cast<size_t>(overlap)
                            ) == 0) {
                            remove_edge(fwd, fwd);
                            nodes[u].seq.resize(circ_len);
                            if (circ_len >= 500) {
                                nodes[u].is_circular = true;
                            }
                            closed++;
                        }
                    }
                }
            }
            return closed;
        };

        std::vector<uint8_t> visited;
        std::vector<OrientNode> chain;

        auto merge_chain = [&](const std::vector<OrientNode>& ch, bool closed_cycle) -> size_t {
            if (ch.size() < 2) return 0;
            OrientNode first = ch.front();
            OrientNode last = ch.back();

            // Precompute exact merged length and weighted coverage in a single pass
            size_t total_len = nodes[first.u].seq.size();
            double w_sum = 0.0;
            double cw_sum = 0.0;
            for (size_t i = 0; i < ch.size(); ++i) {
                const auto& nd = nodes[ch[i].u];
                if (static_cast<int>(nd.seq.size()) < overlap) return 0;
                double w = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nd.seq.size()) - overlap));
                w_sum += w;
                cw_sum += nd.cov * w;
                if (i > 0) total_len += nd.seq.size() - static_cast<size_t>(overlap);
            }

            std::string merged_seq;
            merged_seq.reserve(total_len);
            append_orient_seq(merged_seq, first, 0);
            for (size_t i = 1; i < ch.size(); ++i) {
                append_orient_seq(merged_seq, ch[i], static_cast<size_t>(overlap));
            }
            double merged_cov = (w_sum > 0.0) ? (cw_sum / w_sum) : nodes[first.u].cov;

            // Snapshot boundary neighborhoods before disconnecting
            auto a_ins = ins(first);
            auto b_outs = outs(last);

            // Disconnect all boundary and internal edges
            for (const auto& p : a_ins) remove_edge(p, first);
            for (const auto& q : b_outs) remove_edge(last, q);
            for (size_t i = 0; i + 1 < ch.size(); ++i) {
                remove_edge(ch[i], ch[i + 1]);
            }
            for (const auto& cn : ch) {
                out_adj[idx_of(cn)].clear();
                out_adj[idx_of(cn.rc())].clear();
            }

            uint32_t keep_u = first.u;
            OrientNode new_a{keep_u, 0};
            nodes[keep_u].seq = std::move(merged_seq);
            nodes[keep_u].cov = merged_cov;
            for (size_t i = 1; i < ch.size(); ++i) {
                nodes[ch[i].u].active = false;
                nodes[ch[i].u].seq.clear();
            }

            if (closed_cycle && static_cast<int>(nodes[keep_u].seq.size()) > overlap) {
                size_t circ_len = nodes[keep_u].seq.size() - static_cast<size_t>(overlap);
                nodes[keep_u].seq.resize(circ_len);
                if (circ_len >= 500) {
                    nodes[keep_u].is_circular = true;
                }
            } else {
                OrientNode first_rc = first.rc();
                OrientNode last_rc = last.rc();
                auto map_port = [&](OrientNode p) -> OrientNode {
                    if (p == first || p == last) return new_a;
                    if (p == first_rc || p == last_rc) return new_a.rc();
                    return p;
                };
                for (const auto& p : a_ins) {
                    OrientNode np = map_port(p);
                    if (np == new_a.rc()) continue; // forbid hairpin edge (u,1)->(u,0)
                    if (!nodes[np.u].active) continue;
                    add_edge(np, new_a);
                }
                for (const auto& q : b_outs) {
                    OrientNode nq = map_port(q);
                    if (nq == new_a.rc()) continue; // forbid hairpin edge (u,0)->(u,1)
                    if (!nodes[nq.u].active) continue;
                    add_edge(new_a, nq);
                }
            }
            return ch.size() - 1;
        };

        for (int pass = 0; pass < 64; ++pass) {
            size_t round_merges = close_single_self_loops();
            const size_t n = nodes.size();
            visited.assign(n, 0u);

            // Pass 1: Trace all maximal non-pure-cycle linear chains from true endpoints
            for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                if (!nodes[u].active || nodes[u].is_circular || visited[u]) continue;
                for (uint8_t du = 0; du < 2; ++du) {
                    OrientNode start{u, du};
                    if (!nodes[u].active || nodes[u].is_circular || visited[u]) break;
                    if (out_deg(start) != 1) continue;
                    OrientNode first_nxt = outs(start)[0];
                    if (!can_merge_forward(start, first_nxt)) continue;
                    if (has_mergeable_prev(start)) continue; // interior node, wait for its endpoint

                    chain.clear();
                    chain.push_back(start);
                    visited[start.u] = 1u;
                    OrientNode curr = start;
                    while (out_deg(curr) == 1) {
                        OrientNode nxt = outs(curr)[0];
                        if (visited[nxt.u]) break;
                        if (!can_merge_forward(curr, nxt)) break;
                        visited[nxt.u] = 1u;
                        chain.push_back(nxt);
                        curr = nxt;
                    }
                    if (chain.size() >= 2) {
                        OrientNode f = chain.front();
                        OrientNode l = chain.back();
                        bool closed_cycle = (
                            out_deg(l) == 1 && outs(l)[0] == f &&
                            in_deg(f) == 1 && outs(f.rc())[0] == l.rc()
                        );
                        round_merges += merge_chain(chain, closed_cycle);
                    }
                }
            }

            // Pass 2: Trace remaining unvisited pure isolated cycles (every node has in==1 && out==1)
            for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                if (!nodes[u].active || nodes[u].is_circular || visited[u]) continue;
                OrientNode start{u, 0};
                if (out_deg(start) != 1) continue;
                OrientNode first_nxt = outs(start)[0];
                if (!can_merge_forward(start, first_nxt)) continue;

                chain.clear();
                chain.push_back(start);
                visited[start.u] = 1u;
                OrientNode curr = start;
                bool closed_cycle = false;
                while (out_deg(curr) == 1) {
                    OrientNode nxt = outs(curr)[0];
                    if (nxt == start) {
                        closed_cycle = (in_deg(start) == 1 && outs(start.rc())[0] == curr.rc());
                        break;
                    }
                    if (visited[nxt.u]) break;
                    if (!can_merge_forward(curr, nxt)) break;
                    visited[nxt.u] = 1u;
                    chain.push_back(nxt);
                    curr = nxt;
                }
                if (chain.size() >= 2) {
                    round_merges += merge_chain(chain, closed_cycle);
                }
            }

            total_merges += round_merges;
            if (round_merges == 0) break;
        }

        if (allow_compact && nodes.size() >= 10000) {
            size_t active_cnt = 0;
            for (const auto& nd : nodes) {
                if (nd.active && !nd.seq.empty()) active_cnt++;
            }
            if (active_cnt * 2 < nodes.size()) {
                compact_active_nodes();
            }
        }
        return total_merges;
    }

    // Prune short, extremely low relative-coverage error branches at multi-way junctions.
    // Protects 100x vs 15x substrains (ratio 0.15) and unique bridges connecting high-coverage backbones.
    size_t prune_low_local_coverage_branches(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        double min_max_cov = is_meta ? 35.0 : 30.0;
        double base_rel_ratio = is_meta ? 0.02 : 0.03;
        double high_rel_ratio = is_meta ? 0.03 : 0.04;
        size_t max_branch_len = static_cast<size_t>(std::max(3 * k, 400));

        const size_t n = nodes.size();
        std::vector<uint8_t> mark(n, 0u);
        size_t pruned = 0;

        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode src{u, d};
                if (out_deg(src) < 2) continue;

                double max_cov = 0.0;
                for (const auto& t : outs(src)) {
                    if (t.u == u || !nodes[t.u].active) continue;
                    if (nodes[t.u].cov > max_cov) max_cov = nodes[t.u].cov;
                }
                if (max_cov < min_max_cov) continue;
                double rel_ratio = (max_cov >= 100.0) ? high_rel_ratio : base_rel_ratio;

                for (const auto& t : outs(src)) {
                    if (t.u == u || mark[t.u]) continue;
                    if (!nodes[t.u].active || nodes[t.u].is_circular) continue;
                    if (nodes[t.u].seq.size() > max_branch_len) continue;
                    double c = nodes[t.u].cov;
                    if (c >= rel_ratio * max_cov) continue;

                    // Protect if t is the sole incoming bridge into a high-coverage downstream node
                    bool is_sole_bridge = false;
                    for (const auto& nxt : outs(t)) {
                        if (nxt.u == t.u || nxt.u == u || !nodes[nxt.u].active) continue;
                        if (in_deg(nxt) == 1 && nodes[nxt.u].cov >= 0.30 * max_cov) {
                            is_sole_bridge = true;
                            break;
                        }
                    }
                    if (is_sole_bridge) continue;

                    mark[t.u] = 1u;
                    pruned++;
                }
            }
        }

        if (pruned > 0) {
            for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                if (mark[u]) deactivate_node(u);
            }
        }
        return pruned;
    }

    // Iterative dead-end tip clipping
    size_t clip_tips(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        double tip_ratio = is_meta ? 0.30 : 0.50;
        size_t max_tip_len = static_cast<size_t>(std::max(2 * k + 20, 150));
        size_t clipped = 0;

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            if (nodes[u].seq.size() >= max_tip_len) continue;

            OrientNode fwd{u, 0};
            int dl = in_deg(fwd);
            int dr = out_deg(fwd);
            if (!((dl == 0 && dr > 0) || (dr == 0 && dl > 0))) continue;

            double max_sib_cov = 0.0;
            bool has_sibling = false;
            if (dl == 0 && dr > 0) {
                for (const auto& tgt : outs(fwd)) {
                    for (const auto& sib : ins(tgt)) {
                        if (sib.u == u || !nodes[sib.u].active) continue;
                        has_sibling = true;
                        if (nodes[sib.u].cov > max_sib_cov) max_sib_cov = nodes[sib.u].cov;
                    }
                }
            } else {
                for (const auto& src : ins(fwd)) {
                    for (const auto& sib : outs(src)) {
                        if (sib.u == u || !nodes[sib.u].active) continue;
                        has_sibling = true;
                        if (nodes[sib.u].cov > max_sib_cov) max_sib_cov = nodes[sib.u].cov;
                    }
                }
            }

            if (!has_sibling) continue;
            double c = nodes[u].cov;
            double eff_tip_ratio = (!is_meta && max_sib_cov < 6.0) ? 0.30 : tip_ratio;
            bool is_err_tip = (c <= 1.5) || (c <= 2.1 && max_sib_cov >= 5.0);
            bool is_low_ratio_tip = (max_sib_cov > 0.0 && c < eff_tip_ratio * max_sib_cov);
            if (is_err_tip || is_low_ratio_tip) {
                deactivate_node(u);
                clipped++;
            }
        }
        return clipped;
    }

    // Batch Substrain- & Paralog-safe Bubble Popping (1-node and 2-node parallel bubbles)
    // Groups branches by target, reuses DP scratch buffers, and contracts once at end of round.
    // When post_pe=false (Pre-PE), isolate defers near-equal-depth bubbles to preserve imperfect-repeat SNP anchors.
    size_t pop_bubbles(const std::string& mode, bool post_pe = true) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        size_t max_bubble_len = static_cast<size_t>(std::max(4 * k, 800));
        size_t popped = 0;

        struct BranchPath {
            std::vector<OrientNode> mids;
            OrientNode target{};
            uint64_t target_key = 0;
            std::string full_seq;
            double avg_cov = 0.0;
            bool valid = false;
        };

        auto make_pkey = [](OrientNode n) noexcept -> uint64_t {
            return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
        };

        auto shares_node = [](const BranchPath& p1, const BranchPath& p2) -> bool {
            for (const auto& m1 : p1.mids) {
                for (const auto& m2 : p2.mids) {
                    if (m1.u == m2.u) return true;
                }
            }
            return false;
        };

        const size_t n = nodes.size();
        std::vector<uint8_t> popped_mark(n, 0u);
        std::vector<int> dp_prev;
        std::vector<int> dp_curr;
        std::vector<BranchPath> branches;

        auto collect_branches = [&](OrientNode src) {
            branches.clear();
            for (const auto& a : outs(src)) {
                if (!nodes[a.u].active || nodes[a.u].is_circular || popped_mark[a.u]) continue;
                if (in_deg(a) != 1 || out_deg(a) != 1) continue;
                if (a.u == src.u) continue;
                size_t len_a = nodes[a.u].seq.size();
                if (len_a > max_bubble_len) continue;
                OrientNode t1 = outs(a)[0];
                if (t1.u != a.u && t1.u != src.u) {
                    BranchPath bp;
                    bp.mids = {a};
                    bp.target = t1;
                    bp.target_key = make_pkey(t1);
                    bp.full_seq = orient_seq(a);
                    bp.avg_cov = nodes[a.u].cov;
                    bp.valid = true;
                    branches.push_back(std::move(bp));
                }
                if (nodes[t1.u].active && !nodes[t1.u].is_circular && !popped_mark[t1.u] &&
                    in_deg(t1) == 1 && out_deg(t1) == 1 &&
                    len_a + nodes[t1.u].seq.size() <= max_bubble_len + static_cast<size_t>(overlap) &&
                    t1.u != a.u && t1.u != src.u) {
                    OrientNode t2 = outs(t1)[0];
                    if (t2.u != t1.u && t2.u != a.u && t2.u != src.u &&
                        static_cast<int>(nodes[t1.u].seq.size()) >= overlap) {
                        BranchPath bp;
                        bp.mids = {a, t1};
                        bp.target = t2;
                        bp.target_key = make_pkey(t2);
                        bp.full_seq.reserve(len_a + nodes[t1.u].seq.size() - static_cast<size_t>(overlap));
                        append_orient_seq(bp.full_seq, a, 0);
                        append_orient_seq(bp.full_seq, t1, static_cast<size_t>(overlap));
                        if (bp.full_seq.size() <= max_bubble_len) {
                            double w1 = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(len_a) - overlap));
                            double w2 = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nodes[t1.u].seq.size()) - overlap));
                            bp.avg_cov = (nodes[a.u].cov * w1 + nodes[t1.u].cov * w2) / (w1 + w2);
                            bp.valid = true;
                            branches.push_back(std::move(bp));
                        }
                    }
                }
            }
        };

        for (uint32_t su = 0; su < static_cast<uint32_t>(n); ++su) {
            if (!nodes[su].active || nodes[su].is_circular || popped_mark[su]) continue;
            for (uint8_t sd = 0; sd < 2; ++sd) {
                OrientNode src{su, sd};
                if (out_deg(src) < 2) continue;
                collect_branches(src);
                if (branches.size() < 2) continue;

                // Group by target_key, descending by coverage within each group
                std::sort(branches.begin(), branches.end(), [](const BranchPath& x, const BranchPath& y) {
                    if (x.target_key != y.target_key) return x.target_key < y.target_key;
                    if (x.avg_cov != y.avg_cov) return x.avg_cov > y.avg_cov;
                    return x.full_seq.size() > y.full_seq.size();
                });

                size_t g_begin = 0;
                while (g_begin < branches.size()) {
                    size_t g_end = g_begin + 1;
                    while (g_end < branches.size() && branches[g_end].target_key == branches[g_begin].target_key) {
                        g_end++;
                    }
                    if (g_end - g_begin >= 2) {
                        for (size_t i = g_begin; i < g_end; ++i) {
                            if (!branches[i].valid) continue;
                            bool hi_alive = true;
                            for (const auto& m : branches[i].mids) {
                                if (!nodes[m.u].active || popped_mark[m.u]) { hi_alive = false; break; }
                            }
                            if (!hi_alive) continue;

                            for (size_t j = i + 1; j < g_end; ++j) {
                                if (!branches[j].valid) continue;
                                if (shares_node(branches[i], branches[j])) continue;
                                bool lo_alive = true;
                                for (const auto& m : branches[j].mids) {
                                    if (!nodes[m.u].active || popped_mark[m.u]) { lo_alive = false; break; }
                                }
                                if (!lo_alive) continue;

                                const std::string& s_hi = branches[i].full_seq;
                                const std::string& s_lo = branches[j].full_seq;
                                size_t max_l = std::max(s_hi.size(), s_lo.size());
                                size_t min_l = std::min(s_hi.size(), s_lo.size());
                                if (max_l == 0) continue;
                                int len_diff = static_cast<int>(max_l - min_l);
                                int max_diff = std::max(6, static_cast<int>(0.05 * static_cast<double>(max_l)));
                                if (len_diff > max_diff) continue;

                                int max_ed = std::max(1, static_cast<int>(std::floor(0.08 * static_cast<double>(max_l))));
                                int band = std::min(max_ed, std::max(6, len_diff + 4));
                                int ed = banded_edit_distance(s_hi, s_lo, band, dp_prev, dp_curr);
                                if (ed > max_ed) continue;
                                double identity = 1.0 - static_cast<double>(ed) / static_cast<double>(max_l);
                                if (identity < 0.92) continue;

                                double hi_cov = branches[i].avg_cov;
                                double lo_cov = branches[j].avg_cov;
                                double ratio = (hi_cov > 0.0) ? (lo_cov / hi_cov) : 1.0;

                                bool should_pop = false;
                                if (!is_meta) {
                                    if (!post_pe) {
                                        // Pre-PE: only pop clear sequencing error bubbles to preserve imperfect-repeat SNP anchors
                                        if ((ratio < 0.18 && identity >= 0.96) ||
                                            (lo_cov <= 4.0 && ed <= 2 && identity >= 0.985)) {
                                            should_pop = true;
                                        }
                                    } else {
                                        // Post-PE: tighten identity >= 0.96 while protecting near-equal-depth paralogs
                                        if (identity >= 0.96 && (
                                                ratio < 0.40 ||
                                                (ed <= 2 && identity >= 0.985 && ratio < 0.65) ||
                                                (max_l <= static_cast<size_t>(2 * k + 20) && ed <= 2 && identity >= 0.98 && ratio < 0.65))) {
                                            should_pop = true;
                                        }
                                    }
                                } else {
                                    if (!post_pe) {
                                        // Pre-PE metagenome: clean clear error bubbles while preserving >=10% true substrains
                                        if ((ed <= 2 && identity >= 0.985 && ratio < 0.10) ||
                                            (lo_cov <= 3.0 && ratio < 0.20 && ed <= 2) ||
                                            (ratio < 0.04 && identity >= 0.95)) {
                                            should_pop = true;
                                        }
                                    } else {
                                        // Post-PE metagenome: preserve substrains strictly
                                        if ((ed <= 2 && identity >= 0.98 && ratio < 0.08) ||
                                            (ratio < 0.15 && lo_cov <= std::max(4.0, 0.02 * hi_cov)) ||
                                            (ed <= 1 && lo_cov <= 3.5)) {
                                            should_pop = true;
                                        }
                                    }
                                }

                                if (should_pop) {
                                    if (ratio < 0.85) {
                                        for (const auto& m : branches[i].mids) {
                                            nodes[m.u].cov += lo_cov;
                                        }
                                        branches[i].avg_cov += lo_cov;
                                    }
                                    for (const auto& m : branches[j].mids) {
                                        popped_mark[m.u] = 1u;
                                    }
                                    branches[j].valid = false;
                                    popped++;
                                }
                            }
                        }
                    }
                    g_begin = g_end;
                }
            }
        }

        if (popped > 0) {
            for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                if (popped_mark[u]) deactivate_node(u);
            }
            contract_linear_paths();
        }
        return popped;
    }

    // Remove low-coverage chimeric weak bridge unitigs (scales dynamically with ultra-high depth)
    size_t remove_weak_bridges(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        size_t removed = 0;
        // Include both flanking (k-1) overlaps plus up to 32 bp interior chimeric linker
        size_t max_bridge_len = static_cast<size_t>(2 * k + 32);

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            if (nodes[u].seq.size() >= max_bridge_len) continue;
            OrientNode fwd{u, 0};
            auto l_ns = ins(fwd);
            auto r_ns = outs(fwd);
            if (l_ns.empty() || r_ns.empty()) continue;

            double l_max = 0.0, r_max = 0.0;
            for (const auto& ln : l_ns) {
                if (ln.u != u && nodes[ln.u].active) l_max = std::max(l_max, nodes[ln.u].cov);
            }
            for (const auto& rn : r_ns) {
                if (rn.u != u && nodes[rn.u].active) r_max = std::max(r_max, nodes[rn.u].cov);
            }
            double ref_cov = std::min(l_max, r_max);
            double c = nodes[u].cov;

            bool is_weak = false;
            if (!is_meta) {
                if (ref_cov >= 15.0 && c < 0.05 * ref_cov && (c <= 4.0 || ref_cov >= 100.0)) is_weak = true;
            } else {
                // Only remove weak bridges flanked by competing higher-coverage branches on both sides
                bool has_left_comp = false;
                for (const auto& ln : l_ns) {
                    if (ln.u == u || !nodes[ln.u].active || out_deg(ln) < 2) continue;
                    for (const auto& sib : outs(ln)) {
                        if (sib.u != u && nodes[sib.u].active && nodes[sib.u].cov >= 0.5 * l_max) {
                            has_left_comp = true;
                            break;
                        }
                    }
                    if (has_left_comp) break;
                }
                bool has_right_comp = false;
                for (const auto& rn : r_ns) {
                    if (rn.u == u || !nodes[rn.u].active || in_deg(rn) < 2) continue;
                    for (const auto& sib : ins(rn)) {
                        if (sib.u != u && nodes[sib.u].active && nodes[sib.u].cov >= 0.5 * r_max) {
                            has_right_comp = true;
                            break;
                        }
                    }
                    if (has_right_comp) break;
                }
                if (has_left_comp && has_right_comp) {
                    if (ref_cov >= 150.0 && c < 0.04 * ref_cov) is_weak = true;
                    else if (ref_cov >= 20.0 && c <= 2.5 && c < 0.08 * ref_cov) is_weak = true;
                }
            }
            if (is_weak) {
                deactivate_node(u);
                removed++;
            }
        }
        return removed;
    }

    size_t simplify_until_converged(const std::string& mode, int max_iters = 16, bool post_pe = true) {
        size_t total_ops = 0;
        for (int it = 0; it < max_iters; ++it) {
            size_t ops = 0;
            ops += contract_linear_paths();
            ops += prune_low_local_coverage_branches(mode);
            ops += clip_tips(mode);
            ops += remove_weak_bridges(mode);
            ops += pop_bubbles(mode, post_pe);
            ops += contract_linear_paths();
            total_ops += ops;
            if (ops == 0) break;
        }
        return total_ops;
    }

    size_t clean_short_isolated_noise(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        // Single-base sequencing error island spans up to 2*k - 1 bp
        size_t min_noise_len = static_cast<size_t>(std::max(2 * k + 1, 120));
        double min_noise_cov = is_meta ? 4.0 : 4.5;
        size_t removed = 0;

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (in_deg(fwd) != 0 || out_deg(fwd) != 0) continue;
            if (nodes[u].seq.size() < min_noise_len && nodes[u].cov < min_noise_cov) {
                deactivate_node(u);
                removed++;
            }
        }
        return removed;
    }

    // Ultra-high-depth metagenome intermediate-tier cleanup: removes short isolated error cloud remnants
    // without touching low-abundance species when main_peak < 500.
    size_t clean_high_depth_isolated_noise(int main_peak) {
        if (main_peak < 500) return 0;
        size_t max_len = static_cast<size_t>(std::max(2 * k + 1, 150));
        double max_cov = 0.02 * static_cast<double>(main_peak);
        size_t removed = 0;

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (in_deg(fwd) != 0 || out_deg(fwd) != 0) continue;
            if (nodes[u].seq.size() <= max_len && nodes[u].cov < max_cov) {
                deactivate_node(u);
                removed++;
            }
        }
        return removed;
    }

    // Innovation 2: Iterative In-Graph FR Paired-End Local Repeat Resolver & Read Threader
    // Uses zero-I/O ReadPairPool when available, falls back to streaming otherwise.
    // Runs up to 3 rounds: each round rebuilds a fresh strictly-unique 31-mer index,
    // aggregates evidence in lock-free thread-local hash maps (1-hop PE, Read Threading,
    // and multi-hop cross-anchor stats), and applies Phase A or Phase B with zero stale coordinates.
    RepeatReport resolve_repeats_with_pe(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        int threads,
        const ReadPairPool* pool = nullptr,
        const std::string& mode = "isolate"
    ) {
        RepeatReport rep;
        const bool is_meta = (mode == "metagenome" || mode == "meta");
        const double cov_ratio_lo = is_meta ? 0.25 : 0.20;
        const double cov_ratio_hi = is_meta ? 4.00 : 5.00;
        const bool use_pool = (pool != nullptr && pool->loaded && pool->has_r2 && pool->pair_count() > 0);
        const bool has_r2 = use_pool || (!fq2.empty() && fq2 != "-");
        const int n_threads = std::max(1, threads);

        constexpr int IK = 31;
        constexpr size_t MIN_INDEX_NODE_LEN = 40u;
        constexpr size_t SPAN_BINS = 128u;
        constexpr int SPAN_BIN_WIDTH = 16; // covers [0, 2048) bp
        constexpr int MAX_ROUNDS = 3;
        constexpr size_t MAX_INS_SAMPLES = 50000u;
        constexpr size_t MAX_CROSS_KEYS_PER_THREAD = 250000u;

        KmerCodec<uint64_t> ik_codec(IK);
        struct KmerLoc {
            uint32_t u = 0;
            uint32_t pos = 0;
            uint8_t is_rc = 0; // 0 = forward matches unitig +, 1 = forward matches unitig -
            uint8_t valid = 1; // 1 = unique, 0 = ambiguous (seen >= 2 times)
        };

        struct Vote {
            uint32_t u = 0;
            bool fwd = true;
            int64_t start_est = 0; // read 0 on u+ (if fwd) or rc(u) start formula below
            int64_t end_est = 0;   // start_est + L (u+ coords)
            int cnt = 0;
        };

        struct ReadHit {
            bool mapped = false;
            uint32_t u = 0;
            int64_t start_pos = 0;
            int64_t end_pos = 0;
            bool fwd_strand = true;
            int votes = 0;
        };

        struct TransKey {
            uint32_t ridx = 0;
            uint16_t in_i = 0;
            uint16_t out_j = 0;
            bool operator==(const TransKey& o) const noexcept {
                return ridx == o.ridx && in_i == o.in_i && out_j == o.out_j;
            }
        };
        struct TransKeyHash {
            size_t operator()(const TransKey& k) const noexcept {
                uint64_t x = (static_cast<uint64_t>(k.ridx) << 32) |
                             (static_cast<uint64_t>(k.in_i) << 16) |
                             static_cast<uint64_t>(k.out_j);
                return static_cast<size_t>(splitmix64(x));
            }
        };
        struct SpanAgg {
            uint32_t total = 0;
            std::array<uint32_t, SPAN_BINS> hist{};
            inline void add_span(double est_span) noexcept {
                int b = 0;
                if (est_span > 0.0) {
                    b = static_cast<int>(est_span / static_cast<double>(SPAN_BIN_WIDTH));
                    if (b >= static_cast<int>(SPAN_BINS)) b = static_cast<int>(SPAN_BINS - 1);
                }
                hist[static_cast<size_t>(b)]++;
                total++;
            }
            inline void merge_from(const SpanAgg& o) noexcept {
                total += o.total;
                for (size_t i = 0; i < SPAN_BINS; ++i) hist[i] += o.hist[i];
            }
        };

        struct CrossKey {
            uint64_t k1 = 0;
            uint64_t k2 = 0;
            bool operator==(const CrossKey& o) const noexcept {
                return k1 == o.k1 && k2 == o.k2;
            }
        };
        struct CrossKeyHash {
            size_t operator()(const CrossKey& k) const noexcept {
                return static_cast<size_t>(splitmix64(k.k1 ^ splitmix64(k.k2 + 0x9E3779B97F4A7C15ULL)));
            }
        };
        struct PairStat {
            uint32_t count = 0;
            double sum_d = 0.0;
            double sum_d2 = 0.0;
            inline void add(double d) noexcept {
                count++;
                sum_d += d;
                sum_d2 += d * d;
            }
            inline void merge_from(const PairStat& o) noexcept {
                count += o.count;
                sum_d += o.sum_d;
                sum_d2 += o.sum_d2;
            }
        };

        auto make_port_key = [](OrientNode n) noexcept -> uint64_t {
            return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
        };

        auto start_on_orient = [&](uint32_t u, bool fwd, int64_t start_pos, int64_t end_pos) noexcept -> int64_t {
            int64_t Lu = static_cast<int64_t>(nodes[u].seq.size());
            return fwd ? start_pos : (Lu - end_pos);
        };

        auto check_cov_compat = [&](uint32_t u_in, uint32_t u_out) noexcept -> bool {
            double ci = nodes[u_in].cov;
            double co = nodes[u_out].cov;
            if (ci <= 0.0 || co <= 0.0) return true;
            double ratio = ci / co;
            return ratio >= cov_ratio_lo && ratio <= cov_ratio_hi;
        };

        auto build_unique_index = [&](FlatRobinHoodMap<uint64_t, KmerLoc>& uniq_idx, std::vector<uint32_t>& uniq_cnt_per_node) -> size_t {
            size_t est_kmers = 0;
            for (const auto& nd : nodes) {
                if (nd.active && nd.seq.size() >= MIN_INDEX_NODE_LEN) {
                    est_kmers += nd.seq.size() - static_cast<size_t>(IK) + 1u;
                }
            }
            uniq_idx = FlatRobinHoodMap<uint64_t, KmerLoc>(std::max<size_t>(1024, est_kmers + 64), 0.72f);
            uniq_cnt_per_node.assign(nodes.size(), 0u);

            for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                if (!nodes[u].active) continue;
                const std::string& s = nodes[u].seq;
                if (s.size() < MIN_INDEX_NODE_LEN) continue;
                uint64_t curr = 0;
                int valid = 0;
                for (size_t i = 0; i < s.size(); ++i) {
                    uint8_t b = char_to_2bit(s[i]);
                    if (b == 0xFF) { curr = 0; valid = 0; continue; }
                    curr = ik_codec.shift_left(curr, b);
                    valid++;
                    if (valid >= IK) {
                        uint64_t rc = ik_codec.rev_comp(curr);
                        uint64_t ck = (curr < rc) ? curr : rc;
                        uint8_t is_rc = (curr < rc) ? 0u : 1u;
                        KmerLoc* ex = uniq_idx.find(ck);
                        if (ex == nullptr) {
                            uniq_idx.set(ck, KmerLoc{u, static_cast<uint32_t>(i + 1 - static_cast<size_t>(IK)), is_rc, 1u});
                        } else {
                            ex->valid = 0u;
                        }
                    }
                }
            }
            size_t n_uniq = 0;
            uniq_idx.for_each([&](uint64_t, const KmerLoc& loc) {
                if (loc.valid) {
                    n_uniq++;
                    if (loc.u < uniq_cnt_per_node.size()) uniq_cnt_per_node[loc.u]++;
                }
            });
            return n_uniq;
        };

        auto map_read_votes = [&](const FlatRobinHoodMap<uint64_t, KmerLoc>& uniq_idx, std::string_view rseq, std::vector<Vote>& votes) -> ReadHit {
            ReadHit best;
            votes.clear();
            const size_t L = rseq.size();
            if (L < static_cast<size_t>(IK)) return best;
            constexpr size_t step = 6u;

            auto push_probe = [&](size_t pos) {
                uint64_t km = 0;
                if (!ik_codec.encode(rseq, pos, km)) return;
                uint64_t rc = ik_codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                uint8_t r_is_rc = (km < rc) ? 0u : 1u;
                const KmerLoc* loc = uniq_idx.find(ck);
                if (!loc || !loc->valid) return;

                bool fwd = (r_is_rc == loc->is_rc);
                int64_t start_est = fwd
                    ? (static_cast<int64_t>(loc->pos) - static_cast<int64_t>(pos))
                    : (static_cast<int64_t>(loc->pos) + static_cast<int64_t>(IK) + static_cast<int64_t>(pos) - static_cast<int64_t>(L));
                int64_t end_est = start_est + static_cast<int64_t>(L);

                for (auto& v : votes) {
                    if (v.u == loc->u && v.fwd == fwd && std::llabs(v.start_est - start_est) <= 10) {
                        v.cnt++;
                        return;
                    }
                }
                votes.push_back({loc->u, fwd, start_est, end_est, 1});
            };

            for (size_t pos = 0; pos + static_cast<size_t>(IK) <= L; pos += step) push_probe(pos);
            if ((L - static_cast<size_t>(IK)) % step != 0) push_probe(L - static_cast<size_t>(IK));

            if (votes.empty()) return best;
            std::sort(votes.begin(), votes.end(), [](const Vote& a, const Vote& b) {
                if (a.cnt != b.cnt) return a.cnt > b.cnt;
                return a.u < b.u;
            });
            if (votes.size() >= 2 && votes[0].u != votes[1].u && votes[1].cnt >= votes[0].cnt) {
                return best; // ambiguous tie
            }
            // Strictly require votes >= 2 to reject single 31-mer random collisions
            if (votes[0].cnt >= 2) {
                best.mapped = true;
                best.u = votes[0].u;
                best.fwd_strand = votes[0].fwd;
                best.start_pos = votes[0].start_est;
                best.end_pos = votes[0].end_est;
                best.votes = votes[0].cnt;
            }
            return best;
        };

        auto check_inward_to_repeat = [&](const ReadHit& h, uint8_t side, uint8_t nbr_dir, int64_t& dist_out) -> bool {
            int64_t L = static_cast<int64_t>(nodes[h.u].seq.size());
            if (side == 0) {
                if (nbr_dir == 0) {
                    if (!h.fwd_strand) return false;
                    dist_out = L - h.start_pos;
                } else {
                    if (h.fwd_strand) return false;
                    dist_out = h.end_pos;
                }
            } else {
                if (nbr_dir == 0) {
                    if (h.fwd_strand) return false;
                    dist_out = h.end_pos;
                } else {
                    if (!h.fwd_strand) return false;
                    dist_out = L - h.start_pos;
                }
            }
            return dist_out >= 0;
        };

        const size_t min_anchor_len = static_cast<size_t>(std::max(k + 20, 140));
        double mu = 400.0;
        double sigma = 100.0;
        bool insert_estimated = false;
        size_t max_ins_per_thread = std::max<size_t>(1000u, (MAX_INS_SAMPLES + static_cast<size_t>(n_threads) - 1u) / static_cast<size_t>(n_threads));

        for (int round = 0; round < MAX_ROUNDS; ++round) {
            std::vector<uint32_t> repeat_ids;
            for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                if (!nodes[u].active || nodes[u].is_circular) continue;
                OrientNode fwd{u, 0};
                if (in_deg(fwd) >= 2 && out_deg(fwd) >= 2) {
                    repeat_ids.push_back(u);
                }
            }
            if (round == 0) {
                rep.n_repeat_nodes = static_cast<int>(repeat_ids.size());
                if (repeat_ids.empty()) {
                    rep.status = "FULLY_RESOLVABLE";
                    return rep;
                }
                if (!has_r2) {
                    rep.status = "IDENTIFIABILITY_LIMIT";
                    rep.n_unresolved_repeats = static_cast<int>(repeat_ids.size());
                    for (uint32_t ru : repeat_ids) {
                        OrientNode fwd{ru, 0};
                        rep.nodes.push_back({ru, nodes[ru].seq.size(), in_deg(fwd), out_deg(fwd), false, "single_end_no_pe_evidence", 0});
                    }
                    return rep;
                }
            } else if (repeat_ids.empty()) {
                break;
            }

            FlatRobinHoodMap<uint64_t, KmerLoc> uniq_idx;
            std::vector<uint32_t> uniq_cnt_per_node;
            size_t n_uniq = build_unique_index(uniq_idx, uniq_cnt_per_node);
            if (round == 0) rep.n_unique_kmers = n_uniq;

            struct RepeatInfo {
                uint32_t ru = 0;
                std::vector<OrientNode> in_ports;
                std::vector<OrientNode> out_ports;
                std::vector<std::vector<int>> ev;
                int total_ev = 0;
            };
            std::vector<RepeatInfo> rinfos;
            rinfos.reserve(repeat_ids.size());
            std::unordered_map<uint32_t, std::vector<std::tuple<size_t, uint8_t, size_t, uint8_t>>> nbr_index;

            for (uint32_t ru : repeat_ids) {
                RepeatInfo ri;
                ri.ru = ru;
                OrientNode fwd{ru, 0};
                ri.in_ports = ins(fwd);
                ri.out_ports = outs(fwd);
                ri.ev.assign(ri.in_ports.size(), std::vector<int>(ri.out_ports.size(), 0));
                size_t ridx = rinfos.size();
                for (size_t i = 0; i < ri.in_ports.size(); ++i) {
                    nbr_index[ri.in_ports[i].u].push_back({ridx, 0u, i, ri.in_ports[i].dir});
                }
                for (size_t j = 0; j < ri.out_ports.size(); ++j) {
                    nbr_index[ri.out_ports[j].u].push_back({ridx, 1u, j, ri.out_ports[j].dir});
                }
                rinfos.push_back(std::move(ri));
            }

            auto is_valid_anchor = [&](uint32_t u) -> bool {
                if (u >= nodes.size() || !nodes[u].active || nodes[u].is_circular) return false;
                if (nodes[u].seq.size() < min_anchor_len) return false;
                if (u >= uniq_cnt_per_node.size() || uniq_cnt_per_node[u] < 3u) return false;
                OrientNode f{u, 0};
                if (in_deg(f) >= 2 && out_deg(f) >= 2) return false;
                if ((in_deg(f) >= 2 || out_deg(f) >= 2) && nodes[u].seq.size() < static_cast<size_t>(k + 60)) return false;
                return true;
            };

            struct ThreadLocalAgg {
                std::vector<int64_t> ins_samples;
                std::unordered_map<TransKey, SpanAgg, TransKeyHash> map_1hop;
                std::unordered_map<TransKey, uint32_t, TransKeyHash> map_thread;
                std::unordered_map<CrossKey, PairStat, CrossKeyHash> map_cross;
                size_t mapped_pairs = 0;
            };
            std::vector<ThreadLocalAgg> t_aggs(static_cast<size_t>(n_threads));
            for (auto& ta : t_aggs) {
                ta.ins_samples.reserve(std::min<size_t>(max_ins_per_thread, 8192u));
            }

            // Record single-read threading across short repeats (r_len < read_len)
            auto record_read_threading = [&](const std::vector<Vote>& votes, size_t read_len, ThreadLocalAgg& ta) {
                if (votes.size() < 2) return;
                for (size_t a = 0; a < votes.size(); ++a) {
                    const auto& va = votes[a];
                    if (va.cnt < 2) continue;
                    auto ita = nbr_index.find(va.u);
                    if (ita == nbr_index.end()) continue;
                    OrientNode a_n{va.u, static_cast<uint8_t>(va.fwd ? 0 : 1)};
                    int64_t La = static_cast<int64_t>(nodes[a_n.u].seq.size());
                    int64_t end_a_on_r = La - start_on_orient(va.u, va.fwd, va.start_est, va.end_est);

                    for (size_t b = 0; b < votes.size(); ++b) {
                        if (a == b) continue;
                        const auto& vb = votes[b];
                        if (vb.cnt < 2 || vb.u == va.u) continue;
                        auto itb = nbr_index.find(vb.u);
                        if (itb == nbr_index.end()) continue;
                        OrientNode b_n{vb.u, static_cast<uint8_t>(vb.fwd ? 0 : 1)};
                        int64_t start_b_on_r = -start_on_orient(vb.u, vb.fwd, vb.start_est, vb.end_est);

                        for (const auto& ea : ita->second) {
                            size_t ridx = std::get<0>(ea);
                            if (ridx > 0xFFFFFFFFu) continue;
                            uint8_t sa = std::get<1>(ea);
                            size_t pa = std::get<2>(ea);
                            const auto& ri = rinfos[ridx];
                            size_t rlen = nodes[ri.ru].seq.size();
                            if (rlen >= read_len) continue;

                            for (const auto& eb : itb->second) {
                                if (std::get<0>(eb) != ridx) continue;
                                uint8_t sb = std::get<1>(eb);
                                if (sa == sb) continue;
                                size_t pb = std::get<2>(eb);
                                size_t in_i = (sa == 0u) ? pa : pb;
                                size_t out_j = (sa == 1u) ? pa : pb;
                                if (in_i > 0xFFFFu || out_j > 0xFFFFu) continue;

                                bool dir_ok = false;
                                if (sa == 0u && sb == 1u) {
                                    dir_ok = (a_n == ri.in_ports[in_i] && b_n == ri.out_ports[out_j]);
                                } else if (sa == 1u && sb == 0u) {
                                    dir_ok = (a_n == ri.out_ports[out_j].rc() && b_n == ri.in_ports[in_i].rc());
                                }
                                if (!dir_ok) continue;

                                int64_t expected_b = end_a_on_r + static_cast<int64_t>(rlen) - 2 * static_cast<int64_t>(overlap);
                                if (std::llabs(start_b_on_r - expected_b) <= 4) {
                                    ta.map_thread[TransKey{static_cast<uint32_t>(ridx), static_cast<uint16_t>(in_i), static_cast<uint16_t>(out_j)}]++;
                                }
                            }
                        }
                    }
                }
            };

            auto process_pair = [&](std::string_view s1, std::string_view s2, std::vector<Vote>& v1, std::vector<Vote>& v2, ThreadLocalAgg& ta) {
                ReadHit h1 = map_read_votes(uniq_idx, s1, v1);
                record_read_threading(v1, s1.size(), ta);
                ReadHit h2 = map_read_votes(uniq_idx, s2, v2);
                record_read_threading(v2, s2.size(), ta);
                if (!h1.mapped || !h2.mapped) return;

                ta.mapped_pairs++;
                if (h1.u == h2.u && h1.fwd_strand != h2.fwd_strand) {
                    size_t ulen = nodes[h1.u].seq.size();
                    if (ulen >= 1000 && ta.ins_samples.size() < max_ins_per_thread && (ulen >= 2000 || ta.ins_samples.size() < 400)) {
                        int64_t ins = h1.fwd_strand ? (h2.end_pos - h1.start_pos) : (h1.end_pos - h2.start_pos);
                        if (ins >= 50 && ins <= 2000) {
                            ta.ins_samples.push_back(ins);
                        }
                    }
                } else if (h1.u != h2.u) {
                    // 1-hop FR spanning aggregation (no lock, no hard cap, signed r_int!)
                    auto it1 = nbr_index.find(h1.u);
                    auto it2 = nbr_index.find(h2.u);
                    if (it1 != nbr_index.end() && it2 != nbr_index.end()) {
                        for (const auto& e1 : it1->second) {
                            size_t ridx = std::get<0>(e1);
                            if (ridx > 0xFFFFFFFFu) continue;
                            uint8_t side1 = std::get<1>(e1);
                            for (const auto& e2 : it2->second) {
                                if (std::get<0>(e2) != ridx) continue;
                                uint8_t side2 = std::get<1>(e2);
                                if (side1 == side2) continue;

                                size_t in_i = (side1 == 0u) ? std::get<2>(e1) : std::get<2>(e2);
                                size_t out_j = (side1 == 1u) ? std::get<2>(e1) : std::get<2>(e2);
                                if (in_i > 0xFFFFu || out_j > 0xFFFFu) continue;
                                uint8_t in_dir = (side1 == 0u) ? std::get<3>(e1) : std::get<3>(e2);
                                uint8_t out_dir = (side1 == 1u) ? std::get<3>(e1) : std::get<3>(e2);
                                const ReadHit& h_in = (side1 == 0u) ? h1 : h2;
                                const ReadHit& h_out = (side1 == 1u) ? h1 : h2;

                                int64_t d_in = 0, d_out = 0;
                                if (!check_inward_to_repeat(h_in, 0u, in_dir, d_in)) continue;
                                if (!check_inward_to_repeat(h_out, 1u, out_dir, d_out)) continue;

                                double r_int = static_cast<double>(
                                    static_cast<ptrdiff_t>(nodes[rinfos[ridx].ru].seq.size()) - 2 * static_cast<ptrdiff_t>(overlap)
                                );
                                double est_span = static_cast<double>(d_in) + r_int + static_cast<double>(d_out);
                                if (est_span >= -static_cast<double>(overlap) && est_span <= 2048.0) {
                                    ta.map_1hop[TransKey{static_cast<uint32_t>(ridx), static_cast<uint16_t>(in_i), static_cast<uint16_t>(out_j)}].add_span(est_span);
                                }
                            }
                        }
                    }

                    // Multi-hop cross-anchor stats aggregation (symmetric, dead-end filtered)
                    if (is_valid_anchor(h1.u) && is_valid_anchor(h2.u)) {
                        OrientNode n1{h1.u, static_cast<uint8_t>(h1.fwd_strand ? 0 : 1)};
                        OrientNode n2{h2.u, static_cast<uint8_t>(h2.fwd_strand ? 1 : 0)};
                        int64_t L1 = static_cast<int64_t>(nodes[h1.u].seq.size());
                        int64_t L2 = static_cast<int64_t>(nodes[h2.u].seq.size());
                        int64_t d1 = h1.fwd_strand ? (L1 - h1.start_pos) : h1.end_pos;
                        int64_t d2 = h2.fwd_strand ? (L2 - h2.start_pos) : h2.end_pos;
                        if (d1 >= 0 && d2 >= 0) {
                            double d_sum = static_cast<double>(d1 + d2);
                            if (d_sum <= 2000.0 && out_deg(n1) > 0 && in_deg(n2) > 0) {
                                CrossKey ck{make_port_key(n1), make_port_key(n2)};
                                auto it_c = ta.map_cross.find(ck);
                                if (it_c != ta.map_cross.end()) {
                                    it_c->second.add(d_sum);
                                } else if (ta.map_cross.size() < MAX_CROSS_KEYS_PER_THREAD) {
                                    ta.map_cross[ck].add(d_sum);
                                }
                                CrossKey ckr{make_port_key(n2.rc()), make_port_key(n1.rc())};
                                auto it_r = ta.map_cross.find(ckr);
                                if (it_r != ta.map_cross.end()) {
                                    it_r->second.add(d_sum);
                                } else if (ta.map_cross.size() < MAX_CROSS_KEYS_PER_THREAD) {
                                    ta.map_cross[ckr].add(d_sum);
                                }
                            }
                        }
                    }
                }
            };

            if (use_pool) {
                const size_t np = pool->pair_count();
                #pragma omp parallel num_threads(n_threads)
                {
                    int tid = omp_get_thread_num();
                    auto& ta = t_aggs[static_cast<size_t>(tid)];
                    std::string buf1, buf2;
                    std::vector<Vote> v1, v2;
                    v1.reserve(16);
                    v2.reserve(16);
                    #pragma omp for schedule(static, 512)
                    for (size_t i = 0; i < np; ++i) {
                        if (pool->r1_len(i) == 0 || pool->r2_len(i) == 0) continue;
                        pool->decode_r1_into(i, buf1);
                        pool->decode_r2_into(i, buf2);
                        process_pair(buf1, buf2, v1, v2, ta);
                    }
                }
            } else {
                FastqFileReader r1(fq1);
                FastqFileReader r2(fq2);
                if (r1.is_open() && r2.is_open()) {
                    constexpr size_t PBATCH = 8192;
                    std::vector<std::pair<std::string, std::string>> pbatch;
                    pbatch.reserve(PBATCH);
                    std::string seq1, seq2;
                    size_t total_pairs = 0;

                    auto flush_pb = [&]() {
                        int np = static_cast<int>(pbatch.size());
                        if (np == 0) return;
                        #pragma omp parallel num_threads(n_threads)
                        {
                            int tid = omp_get_thread_num();
                            auto& ta = t_aggs[static_cast<size_t>(tid)];
                            std::vector<Vote> v1, v2;
                            v1.reserve(16);
                            v2.reserve(16);
                            #pragma omp for schedule(static, 256)
                            for (int i = 0; i < np; ++i) {
                                process_pair(
                                    pbatch[static_cast<size_t>(i)].first,
                                    pbatch[static_cast<size_t>(i)].second,
                                    v1, v2, ta
                                );
                            }
                        }
                    };

                    while (true) {
                        if (max_pairs > 0 && total_pairs >= max_pairs) break;
                        if (!r1.next_seq(seq1) || !r2.next_seq(seq2)) break;
                        total_pairs++;
                        pbatch.emplace_back(std::move(seq1), std::move(seq2));
                        if (pbatch.size() >= PBATCH) {
                            flush_pb();
                            pbatch.clear();
                        }
                    }
                    if (!pbatch.empty()) {
                        flush_pb();
                        pbatch.clear();
                    }
                }
            }

            // Reduce thread-local aggregates
            std::vector<int64_t> insert_samples;
            std::unordered_map<TransKey, SpanAgg, TransKeyHash> agg_1hop;
            std::unordered_map<TransKey, uint32_t, TransKeyHash> agg_thread;
            std::unordered_map<uint64_t, std::unordered_map<uint64_t, PairStat>> links;
            size_t round_mapped_pairs = 0;

            for (auto& ta : t_aggs) {
                round_mapped_pairs += ta.mapped_pairs;
                if (insert_samples.size() < MAX_INS_SAMPLES) {
                    size_t take = std::min(ta.ins_samples.size(), MAX_INS_SAMPLES - insert_samples.size());
                    insert_samples.insert(insert_samples.end(), ta.ins_samples.begin(), ta.ins_samples.begin() + static_cast<ptrdiff_t>(take));
                }
                for (const auto& kv : ta.map_1hop) agg_1hop[kv.first].merge_from(kv.second);
                for (const auto& kv : ta.map_thread) agg_thread[kv.first] += kv.second;
                for (const auto& kv : ta.map_cross) links[kv.first.k1][kv.first.k2].merge_from(kv.second);
                ta = ThreadLocalAgg{}; // release thread-local memory promptly
            }

            if (round == 0) rep.n_mapped_pairs = round_mapped_pairs;

            if (insert_samples.size() >= 20) {
                std::sort(insert_samples.begin(), insert_samples.end());
                double med = static_cast<double>(insert_samples[insert_samples.size() / 2]);
                std::vector<double> devs;
                devs.reserve(insert_samples.size());
                for (int64_t x : insert_samples) devs.push_back(std::fabs(static_cast<double>(x) - med));
                std::sort(devs.begin(), devs.end());
                double mad = devs[devs.size() / 2];
                mu = med;
                sigma = std::max(25.0, 1.4826 * mad);
                insert_estimated = true;
            }
            if (round == 0) {
                rep.insert_estimated = insert_estimated;
                rep.insert_mean = mu;
                rep.insert_std = sigma;
            }

            const double span_lo = std::max(0.0, mu - 3.5 * sigma);
            const double span_hi = mu + 3.5 * sigma;

            // Populate Phase A 1-hop evidence matrix (PE spanning + Read Threading)
            size_t round_span = 0;
            for (const auto& kv : agg_1hop) {
                const auto& tk = kv.first;
                const auto& sa = kv.second;
                int in_range = 0;
                for (size_t b = 0; b < SPAN_BINS; ++b) {
                    if (sa.hist[b] == 0) continue;
                    double center = (static_cast<double>(b) + 0.5) * static_cast<double>(SPAN_BIN_WIDTH);
                    if (center >= span_lo && center <= span_hi) {
                        in_range += static_cast<int>(sa.hist[b]);
                    }
                }
                if (in_range > 0) {
                    rinfos[tk.ridx].ev[tk.in_i][tk.out_j] += in_range;
                    rinfos[tk.ridx].total_ev += in_range;
                    round_span += static_cast<size_t>(in_range);
                }
            }
            for (const auto& kv : agg_thread) {
                const auto& tk = kv.first;
                int tc = static_cast<int>(kv.second);
                if (tc > 0) {
                    rinfos[tk.ridx].ev[tk.in_i][tk.out_j] += tc;
                    rinfos[tk.ridx].total_ev += tc;
                    round_span += static_cast<size_t>(tc);
                }
            }
            if (round == 0) rep.n_spanning_pairs = round_span;

            // Phase A: 1-hop repeat unrolling (full + safe partial for asymmetric ports)
            int phase_a_resolved = 0;
            for (const auto& ri : rinfos) {
                uint32_t ru = ri.ru;
                if (!nodes[ru].active) continue;
                size_t rlen = nodes[ru].seq.size();
                int n_in = static_cast<int>(ri.in_ports.size());
                int n_out = static_cast<int>(ri.out_ports.size());

                if (static_cast<double>(rlen) > std::min(5000.0, mu + 2.5 * sigma) && ri.total_ev < 3) {
                    if (round == 0) {
                        rep.nodes.push_back({ru, rlen, n_in, n_out, false, "exceeds_insert_size", ri.total_ev});
                    }
                    continue;
                }

                std::vector<std::pair<int, int>> winners;
                for (int i = 0; i < n_in; ++i) {
                    int best_j = -1, best_c = 0, second_row = 0;
                    for (int j = 0; j < n_out; ++j) {
                        int c = ri.ev[static_cast<size_t>(i)][static_cast<size_t>(j)];
                        if (c > best_c) {
                            second_row = best_c;
                            best_c = c;
                            best_j = j;
                        } else if (c > second_row) {
                            second_row = c;
                        }
                    }
                    if (best_j < 0 || best_c < 3) continue;
                    if (static_cast<double>(best_c) < 2.5 * static_cast<double>(second_row)) continue;

                    int best_i = -1, col_best = 0, second_col = 0;
                    for (int i2 = 0; i2 < n_in; ++i2) {
                        int c = ri.ev[static_cast<size_t>(i2)][static_cast<size_t>(best_j)];
                        if (c > col_best) {
                            second_col = col_best;
                            col_best = c;
                            best_i = i2;
                        } else if (c > second_col) {
                            second_col = c;
                        }
                    }
                    if (best_i != i) continue;
                    if (static_cast<double>(col_best) < 2.5 * static_cast<double>(second_col)) continue;
                    if (!check_cov_compat(ri.in_ports[static_cast<size_t>(i)].u, ri.out_ports[static_cast<size_t>(best_j)].u)) {
                        continue;
                    }
                    winners.push_back({i, best_j});
                }

                bool full_unroll = (n_in == n_out && n_in >= 2 && winners.size() == static_cast<size_t>(n_in));
                bool partial_unroll = (!full_unroll && !winners.empty() && n_in >= 2 && n_out >= 2 &&
                                       static_cast<int>(winners.size()) < n_in && static_cast<int>(winners.size()) < n_out);

                if (full_unroll) {
                    std::string r_seq = nodes[ru].seq;
                    double r_cov = nodes[ru].cov / static_cast<double>(winners.size());
                    for (const auto& lp : ri.in_ports) remove_edge(lp, OrientNode{ru, 0});
                    for (const auto& rp : ri.out_ports) remove_edge(OrientNode{ru, 0}, rp);
                    nodes[ru].active = false;
                    nodes[ru].seq.clear();

                    for (const auto& wp : winners) {
                        OrientNode lp = ri.in_ports[static_cast<size_t>(wp.first)];
                        OrientNode rp = ri.out_ports[static_cast<size_t>(wp.second)];
                        if (!nodes[lp.u].active || !nodes[rp.u].active) continue;
                        uint32_t cid = static_cast<uint32_t>(nodes.size());
                        Unitig clone;
                        clone.id = cid;
                        clone.seq = r_seq;
                        clone.cov = r_cov;
                        clone.is_circular = false;
                        clone.active = true;
                        nodes.push_back(std::move(clone));
                        out_adj.emplace_back();
                        out_adj.emplace_back();
                        add_edge(lp, OrientNode{cid, 0});
                        add_edge(OrientNode{cid, 0}, rp);
                    }
                    if (round == 0) {
                        rep.nodes.push_back({ru, rlen, n_in, n_out, true, "resolved_by_fr_or_threading", ri.total_ev});
                    }
                    phase_a_resolved++;
                } else if (partial_unroll) {
                    std::string r_seq = nodes[ru].seq;
                    int applied_local = 0;
                    for (const auto& wp : winners) {
                        OrientNode lp = ri.in_ports[static_cast<size_t>(wp.first)];
                        OrientNode rp = ri.out_ports[static_cast<size_t>(wp.second)];
                        if (!nodes[lp.u].active || !nodes[rp.u].active) continue;
                        if (!has_edge(lp, OrientNode{ru, 0}) || !has_edge(OrientNode{ru, 0}, rp)) continue;
                        if (in_deg(OrientNode{ru, 0}) < 2 || out_deg(OrientNode{ru, 0}) < 2) break;

                        double est_cov = std::max(1.0, std::min({nodes[ru].cov * 0.5, nodes[lp.u].cov, nodes[rp.u].cov}));
                        remove_edge(lp, OrientNode{ru, 0});
                        remove_edge(OrientNode{ru, 0}, rp);
                        nodes[ru].cov = std::max(1.0, nodes[ru].cov - est_cov);

                        uint32_t cid = static_cast<uint32_t>(nodes.size());
                        Unitig clone;
                        clone.id = cid;
                        clone.seq = r_seq;
                        clone.cov = est_cov;
                        clone.is_circular = false;
                        clone.active = true;
                        nodes.push_back(std::move(clone));
                        out_adj.emplace_back();
                        out_adj.emplace_back();
                        add_edge(lp, OrientNode{cid, 0});
                        add_edge(OrientNode{cid, 0}, rp);
                        applied_local++;
                    }
                    if (applied_local > 0) {
                        if (round == 0) {
                            rep.nodes.push_back({ru, rlen, n_in, n_out, true, "partial_asymmetric_unroll", ri.total_ev});
                        }
                        phase_a_resolved += applied_local;
                    } else if (round == 0) {
                        rep.nodes.push_back({ru, rlen, n_in, n_out, false, "ambiguous_evidence", ri.total_ev});
                    }
                } else if (round == 0) {
                    std::string reason = (static_cast<double>(rlen) > mu + 2.5 * sigma)
                        ? "exceeds_insert_size"
                        : (ri.total_ev < 3 ? "insufficient_evidence" : "ambiguous_evidence");
                    rep.nodes.push_back({ru, rlen, n_in, n_out, false, reason, ri.total_ev});
                }
            }

            if (phase_a_resolved > 0) {
                rep.n_resolved_repeats += phase_a_resolved;
                contract_linear_paths();
                // Proceed to next round to rebuild fresh unique anchors and coordinates before Phase B
                continue;
            }

            // Phase B: Path-aware multi-hop FR bridge unrolling (executes on untouched fresh coordinates)
            int phase_b_resolved = 0;
            if (!links.empty()) {
                auto find_unique_graph_path = [&](
                    OrientNode src,
                    OrientNode dst,
                    double max_mid_len,
                    std::vector<OrientNode>& best_path,
                    double& best_mid_int
                ) -> int {
                    constexpr int MAX_HOPS = 6;
                    constexpr int MAX_VISITS = 2000;
                    int found_count = 0;
                    int visits = 0;
                    std::vector<OrientNode> cur_path;
                    cur_path.reserve(MAX_HOPS);

                    std::function<void(OrientNode, int, double)> dfs = [&](OrientNode curr, int depth, double mid_acc) {
                        if (found_count >= 2 || depth > MAX_HOPS) return;
                        if (++visits > MAX_VISITS) {
                            found_count = 2; // treat search explosion as non-unique
                            return;
                        }
                        for (const auto& nxt : outs(curr)) {
                            if (!nodes[nxt.u].active || nodes[nxt.u].is_circular) continue;
                            if (nxt == dst && depth >= 1) {
                                double mid_int = mid_acc - static_cast<double>(overlap);
                                if (mid_int >= -static_cast<double>(overlap) && mid_int <= max_mid_len) {
                                    found_count++;
                                    if (found_count == 1) {
                                        best_path = cur_path;
                                        best_mid_int = mid_int;
                                    }
                                }
                                continue;
                            }
                            if (nxt.u == src.u || nxt.u == dst.u || depth >= MAX_HOPS) continue;
                            double step_add = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nodes[nxt.u].seq.size()) - overlap));
                            if (mid_acc + step_add - static_cast<double>(overlap) > max_mid_len) continue;
                            bool seen = false;
                            for (const auto& p : cur_path) {
                                if (p.u == nxt.u) { seen = true; break; }
                            }
                            if (seen) continue;
                            cur_path.push_back(nxt);
                            dfs(nxt, depth + 1, mid_acc + step_add);
                            cur_path.pop_back();
                            if (found_count >= 2) return;
                        }
                    };
                    dfs(src, 0, 0.0);
                    return found_count;
                };

                auto get_best_in = [&](uint64_t dst_k, uint64_t& best_src_k, uint32_t& best_c, uint32_t& second_c) {
                    best_src_k = 0; best_c = 0; second_c = 0;
                    OrientNode dst_n{static_cast<uint32_t>(dst_k >> 1), static_cast<uint8_t>(dst_k & 1)};
                    auto it = links.find(make_port_key(dst_n.rc()));
                    if (it == links.end()) return;
                    for (const auto& kv : it->second) {
                        OrientNode src_rc{static_cast<uint32_t>(kv.first >> 1), static_cast<uint8_t>(kv.first & 1)};
                        uint64_t sk = make_port_key(src_rc.rc());
                        uint32_t c = kv.second.count;
                        if (c > best_c) {
                            second_c = best_c;
                            best_c = c;
                            best_src_k = sk;
                        } else if (c > second_c) {
                            second_c = c;
                        }
                    }
                };

                struct VerifiedBridge {
                    OrientNode src;
                    OrientNode dst;
                    std::vector<OrientNode> path;
                };
                std::vector<VerifiedBridge> accepted;

                std::vector<uint64_t> src_keys;
                src_keys.reserve(links.size());
                for (const auto& kv : links) src_keys.push_back(kv.first);
                std::sort(src_keys.begin(), src_keys.end());

                std::unordered_map<uint64_t, bool> used_src, used_dst;
                const double max_d_ends = mu + 3.0 * sigma;
                for (uint64_t sk : src_keys) {
                    if (used_src.count(sk)) continue;
                    const auto& nbrs = links[sk];
                    uint64_t best_dk = 0;
                    uint32_t best_c = 0, second_c = 0;
                    for (const auto& kv : nbrs) {
                        uint32_t c = kv.second.count;
                        if (c > best_c) {
                            second_c = best_c;
                            best_c = c;
                            best_dk = kv.first;
                        } else if (c > second_c) {
                            second_c = c;
                        }
                    }
                    if (best_c < 3u || used_dst.count(best_dk)) continue;
                    if (static_cast<double>(best_c) < 2.5 * static_cast<double>(second_c)) continue;

                    uint64_t rev_best_sk = 0;
                    uint32_t rev_best_c = 0, rev_second_c = 0;
                    get_best_in(best_dk, rev_best_sk, rev_best_c, rev_second_c);
                    if (rev_best_sk != sk || rev_best_c < 3u) continue;
                    if (static_cast<double>(rev_best_c) < 2.5 * static_cast<double>(rev_second_c)) continue;

                    OrientNode src_n{static_cast<uint32_t>(sk >> 1), static_cast<uint8_t>(sk & 1)};
                    OrientNode dst_n{static_cast<uint32_t>(best_dk >> 1), static_cast<uint8_t>(best_dk & 1)};
                    if (src_n.u == dst_n.u || !nodes[src_n.u].active || !nodes[dst_n.u].active) continue;
                    if (!check_cov_compat(src_n.u, dst_n.u)) continue;
                    if (out_deg(src_n) == 1 && outs(src_n)[0] == dst_n && in_deg(dst_n) == 1) continue;

                    const PairStat& st = nbrs.at(best_dk);
                    double mean_d = st.sum_d / static_cast<double>(st.count);
                    if (mean_d > max_d_ends) continue;
                    double var_d = std::max(0.0, st.sum_d2 / static_cast<double>(st.count) - mean_d * mean_d);
                    double std_d = std::sqrt(var_d);

                    std::vector<OrientNode> path;
                    double mid_int = 0.0;
                    int n_paths = find_unique_graph_path(src_n, dst_n, max_d_ends, path, mid_int);
                    if (n_paths != 1 || path.empty()) continue;

                    // Exact signed mid_int (do NOT clamp negative mid_int to 0!)
                    double est_mean_span = mean_d + mid_int;
                    if (est_mean_span < span_lo || est_mean_span > span_hi) continue;
                    if (std_d > std::max(60.0, 2.5 * sigma)) continue;

                    uint64_t rsk = make_port_key(dst_n.rc());
                    uint64_t rdk = make_port_key(src_n.rc());
                    if (used_src.count(rsk) || used_dst.count(rdk)) continue;

                    used_src[sk] = true;
                    used_dst[best_dk] = true;
                    used_src[rsk] = true;
                    used_dst[rdk] = true;
                    accepted.push_back({src_n, dst_n, std::move(path)});
                }

                for (const auto& br : accepted) {
                    if (!nodes[br.src.u].active || !nodes[br.dst.u].active) continue;
                    if (!has_edge(br.src, br.path.front()) || !has_edge(br.path.back(), br.dst)) continue;
                    std::string mid_seq = orient_seq(br.path[0]);
                    double cov_sum = nodes[br.path[0].u].cov;
                    bool ok = true;
                    for (size_t i = 1; i < br.path.size(); ++i) {
                        std::string ps = orient_seq(br.path[i]);
                        if (static_cast<int>(ps.size()) < overlap) { ok = false; break; }
                        mid_seq.append(ps.data() + overlap, ps.size() - static_cast<size_t>(overlap));
                        cov_sum += nodes[br.path[i].u].cov;
                    }
                    if (!ok) continue;

                    remove_edge(br.src, br.path.front());
                    remove_edge(br.path.back(), br.dst);

                    uint32_t cid = static_cast<uint32_t>(nodes.size());
                    Unitig clone;
                    clone.id = cid;
                    clone.seq = std::move(mid_seq);
                    clone.cov = cov_sum / static_cast<double>(br.path.size());
                    clone.is_circular = false;
                    clone.active = true;
                    nodes.push_back(std::move(clone));
                    out_adj.emplace_back();
                    out_adj.emplace_back();
                    add_edge(br.src, OrientNode{cid, 0});
                    add_edge(OrientNode{cid, 0}, br.dst);
                    phase_b_resolved++;
                }

                if (phase_b_resolved > 0) {
                    rep.n_resolved_repeats += phase_b_resolved;
                    contract_linear_paths();
                    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                        if (!nodes[u].active || nodes[u].is_circular) continue;
                        OrientNode f{u, 0};
                        if (in_deg(f) == 0 && out_deg(f) == 0 && nodes[u].seq.size() < static_cast<size_t>(k + 20)) {
                            nodes[u].active = false;
                            nodes[u].seq.clear();
                        }
                    }
                    continue;
                }
            }

            // Neither Phase A nor Phase B made progress -> converged
            break;
        }

        int remain_branch = 0;
        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode f{u, 0};
            if (in_deg(f) >= 2 && out_deg(f) >= 2) remain_branch++;
        }
        rep.n_unresolved_repeats = remain_branch;
        rep.status = (rep.n_unresolved_repeats == 0) ? "FULLY_RESOLVABLE" : "IDENTIFIABILITY_LIMIT";
        return rep;
    }

    std::vector<Unitig> collect_active_unitigs() const {
        std::vector<Unitig> res;
        for (const auto& nd : nodes) {
            if (nd.active && !nd.seq.empty()) res.push_back(nd);
        }
        return res;
    }
};

// Cross-tier unitig + seam-edge graph projection verified against Bloom Filter reads.
// Prevents inter-unitig k-mer cliff drops (e.g. k=99 -> k=119) without creating false chimeric edges.
template <typename IntType>
inline size_t inject_prior_graph(
    CanonicalKmerTable<IntType>& table,
    const BidirectedUnitigGraph& prev_graph,
    int prev_k,
    uint32_t min_cov,
    double prior_min_cov,
    double mean_read_len,
    int cur_main_peak,
    const std::string& mode
) {
    const int k = table.k;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double cov_floor_in = std::max(2.0, prior_min_cov);
    const size_t min_unitig_len = static_cast<size_t>(std::max(prev_k + 10, k));
    const double eff_upper = std::max(static_cast<double>(min_cov), 20.0);
    const uint32_t max_mask = CanonicalKmerTable<IntType>::COUNT_MASK;
    size_t raised = 0;

    auto node_ok = [&](uint32_t u, bool for_seam) -> bool {
        if (u >= prev_graph.nodes.size()) return false;
        const auto& nd = prev_graph.nodes[u];
        if (!nd.active || nd.cov < cov_floor_in) return false;
        if (!for_seam && nd.seq.size() < min_unitig_len && !nd.is_circular) return false;
        if (for_seam && nd.seq.size() < static_cast<size_t>(prev_k)) return false;
        if (is_meta) {
            if (!nd.is_circular && nd.seq.size() < 200u && nd.cov < 3.0) return false;
        } else {
            if (!nd.is_circular && nd.seq.size() < 250u && nd.cov < 4.0) return false;
            if (!nd.is_circular && cur_main_peak >= 100 && nd.seq.size() < 400u &&
                nd.cov < 0.03 * static_cast<double>(cur_main_peak)) {
                return false;
            }
        }
        return true;
    };

    auto raise_seq_kmers = [&](std::string_view sv, uint32_t eff_cov, bool require_bloom_or_hit) {
        if (sv.size() < static_cast<size_t>(k)) return;
        IntType curr = table.codec.zero();
        int valid = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFF) { curr = table.codec.zero(); valid = 0; continue; }
            curr = table.codec.shift_left(curr, b);
            valid++;
            if (valid >= k) {
                IntType ck = table.codec.canonical(curr);
                uint64_t h = KmerHasher<IntType>{}(ck);
                int p = CanonicalKmerTable<IntType>::part_of_hash(h);
                auto& mp = table.parts[static_cast<size_t>(p)];
                uint32_t* existing = mp.find_by_hash(ck, h);
                uint32_t cur_c = existing ? (*existing & max_mask) : 0u;
                if (cur_c < min_cov) {
                    if (require_bloom_or_hit && cur_c == 0u && !table.bloom_test_only(p, h)) {
                        continue;
                    }
                    mp.raise_min(ck, eff_cov);
                    raised++;
                }
            }
        }
    };

    // 1. Interior unitig continuity floor
    for (uint32_t u = 0; u < static_cast<uint32_t>(prev_graph.nodes.size()); ++u) {
        if (!node_ok(u, false)) continue;
        const auto& nd = prev_graph.nodes[u];
        double eff_d = nd.cov;
        if (mean_read_len > static_cast<double>(k)) {
            double num = std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0);
            double den = std::max(1.0, mean_read_len - static_cast<double>(prev_k) + 1.0);
            eff_d = nd.cov * num / den;
        }
        uint32_t eff_cov = std::min(
            static_cast<uint32_t>(std::clamp(std::round(eff_d), static_cast<double>(min_cov), eff_upper)),
            max_mask
        );
        if (nd.is_circular && static_cast<int>(nd.seq.size()) >= k) {
            std::string work = nd.seq;
            work.append(nd.seq.data(), static_cast<size_t>(k - 1));
            raise_seq_kmers(work, eff_cov, false);
        } else {
            raise_seq_kmers(nd.seq, eff_cov, false);
        }
    }

    // 2. Seam edge projection across unique-sided prior edges (verified by Bloom 1x or count >= 1)
    if (k > prev_k && prev_k >= 2) {
        const size_t prev_ol = static_cast<size_t>(prev_k - 1);
        const size_t need_tail = static_cast<size_t>(k - 1);
        const size_t need_head_ext = static_cast<size_t>(k) - prev_ol;
        std::string seam;
        seam.reserve(need_tail + need_head_ext + 4);
        for (uint32_t u = 0; u < static_cast<uint32_t>(prev_graph.nodes.size()); ++u) {
            if (!node_ok(u, true)) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode a{u, d};
                int oa = prev_graph.out_deg(a);
                if (oa == 0) continue;
                std::string sa = prev_graph.orient_seq(a);
                size_t t_off = (sa.size() > need_tail) ? (sa.size() - need_tail) : 0u;
                for (const auto& b : prev_graph.outs(a)) {
                    if (!node_ok(b.u, true)) continue;
                    // Avoid double projecting canonical reverse edge
                    if (b.u < u || (b.u == u && b.dir < d)) continue;
                    if (oa != 1 && prev_graph.in_deg(b) != 1) continue;
                    std::string sb = prev_graph.orient_seq(b);
                    if (sb.size() <= prev_ol) continue;
                    size_t take_b = std::min(need_head_ext, sb.size() - prev_ol);
                    seam.assign(sa.data() + t_off, sa.size() - t_off);
                    seam.append(sb.data() + prev_ol, take_b);
                    raise_seq_kmers(seam, std::min(min_cov, max_mask), true);
                }
            }
        }
    }
    return raised;
}

// Strict containment deduplication (>= 99.5% identity full-length containment only)
// Preserves 65% homologous prophages and 98.8% homologous substrains!
inline std::vector<Unitig> dedup_strict_containment(
    std::vector<Unitig> unitigs,
    double min_identity = 0.995
) {
    if (unitigs.size() <= 1) return unitigs;
    std::sort(unitigs.begin(), unitigs.end(), [](const Unitig& a, const Unitig& b) {
        if (a.seq.size() != b.seq.size()) return a.seq.size() > b.seq.size();
        return a.cov > b.cov;
    });

    constexpr int SK = 25;
    constexpr size_t SEED_STEP = 16;
    KmerCodec<uint64_t> codec(SK);
    // Sparse-sampled seed index (step 16) from kept longer unitigs
    struct SeedPos {
        uint32_t idx;
        uint32_t pos;
        uint8_t is_rc;
    };
    FlatRobinHoodMap<uint64_t, std::vector<SeedPos>> seed_idx(16384, 0.72f);

    auto index_unitig = [&](uint32_t kidx, const std::string& s) {
        if (s.size() < static_cast<size_t>(SK)) return;
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= SK) {
                size_t start_pos = i + 1 - static_cast<size_t>(SK);
                if ((start_pos % SEED_STEP) != 0) continue;
                uint64_t rc = codec.rev_comp(curr);
                uint64_t ck = (curr < rc) ? curr : rc;
                uint8_t is_rc = (curr < rc) ? 0u : 1u;
                auto* lst = seed_idx.find(ck);
                if (!lst) {
                    seed_idx.set(ck, std::vector<SeedPos>{{kidx, static_cast<uint32_t>(start_pos), is_rc}});
                } else if (lst->size() < 32) {
                    lst->push_back({kidx, static_cast<uint32_t>(start_pos), is_rc});
                }
            }
        }
    };

    auto check_contained_at = [&](const std::string& q, const std::string& ref, int64_t offset, bool is_circular_ref) -> bool {
        size_t ql = q.size();
        size_t rl = ref.size();
        if (!is_circular_ref && (offset < 0 || static_cast<size_t>(offset) + ql > rl)) return false;
        size_t max_mm = static_cast<size_t>(std::floor((1.0 - min_identity) * static_cast<double>(ql)));
        size_t mm = 0;
        for (size_t i = 0; i < ql; ++i) {
            int64_t rp = offset + static_cast<int64_t>(i);
            if (is_circular_ref) {
                rp %= static_cast<int64_t>(rl);
                if (rp < 0) rp += static_cast<int64_t>(rl);
            }
            if (std::toupper(static_cast<unsigned char>(q[i])) !=
                std::toupper(static_cast<unsigned char>(ref[static_cast<size_t>(rp)]))) {
                mm++;
                if (mm > max_mm) return false;
            }
        }
        return true;
    };

    std::vector<Unitig> kept;
    kept.reserve(unitigs.size());

    for (auto& cand : unitigs) {
        if (cand.is_circular && kept.empty()) {
            index_unitig(0u, cand.seq);
            kept.push_back(std::move(cand));
            continue;
        }
        bool is_dup = false;
        const size_t L = cand.seq.size();
        if (L >= static_cast<size_t>(SK)) {
            std::string rc_q = rev_comp_str(cand.seq);
            const size_t max_pos = L - static_cast<size_t>(SK);
            // Probe contiguous phase windows of width SEED_STEP to guarantee hitting mod-16 indexed ref seeds
            auto probe_window = [&](size_t win_start) {
                size_t win_end = std::min(max_pos + 1, win_start + SEED_STEP);
                for (size_t p = win_start; p < win_end && !is_dup; ++p) {
                    uint64_t km = 0;
                    if (!codec.encode(cand.seq, p, km)) continue;
                    uint64_t rc = codec.rev_comp(km);
                    uint64_t ck = (km < rc) ? km : rc;
                    uint8_t q_rc = (km < rc) ? 0u : 1u;
                    const auto* lst = seed_idx.find(ck);
                    if (!lst) continue;
                    for (const auto& sp : *lst) {
                        const auto& ref = kept[sp.idx];
                        if (ref.seq.size() < L) continue;
                        if (q_rc == sp.is_rc) {
                            int64_t off = static_cast<int64_t>(sp.pos) - static_cast<int64_t>(p);
                            if (check_contained_at(cand.seq, ref.seq, off, ref.is_circular)) {
                                is_dup = true;
                                break;
                            }
                        } else {
                            size_t p_rc = L - static_cast<size_t>(SK) - p;
                            int64_t off = static_cast<int64_t>(sp.pos) - static_cast<int64_t>(p_rc);
                            if (check_contained_at(rc_q, ref.seq, off, ref.is_circular)) {
                                is_dup = true;
                                break;
                            }
                        }
                    }
                }
            };
            probe_window(0);
            if (!is_dup && max_pos >= SEED_STEP) {
                probe_window(max_pos / 2);
            }
            if (!is_dup && max_pos >= SEED_STEP * 2) {
                probe_window(max_pos - (SEED_STEP - 1));
            }
        } else if (L > 0) {
            std::string rc_q = rev_comp_str(cand.seq);
            for (const auto& ref : kept) {
                if (ref.seq.find(cand.seq) != std::string::npos || ref.seq.find(rc_q) != std::string::npos) {
                    is_dup = true;
                    break;
                }
            }
        }
        if (!is_dup) {
            index_unitig(static_cast<uint32_t>(kept.size()), cand.seq);
            kept.push_back(std::move(cand));
        }
    }
    return kept;
}

// Conservative cross-tier rescue: only rescue prior unitigs with >= 70% uncovered k-mers
// Protects low-abundance commensal species / phages lost at high k-tiers.
inline size_t supplement_uncovered_prior(
    std::vector<Unitig>& current,
    const std::vector<Unitig>& prior,
    int prev_k,
    double prior_min_cov,
    size_t min_len = 150
) {
    if (prior.empty()) return 0;
    int probe_k = std::min(25, std::max(15, prev_k));
    KmerCodec<uint64_t> codec(probe_k);
    FlatRobinHoodMap<uint64_t, uint8_t> covered(16384, 0.72f);

    for (const auto& u : current) {
        if (!u.active) continue;
        std::string work;
        std::string_view sv = u.seq;
        if (u.is_circular && static_cast<int>(u.seq.size()) >= probe_k) {
            work = u.seq;
            work.append(u.seq.data(), static_cast<size_t>(probe_k - 1));
            sv = work;
        }
        if (sv.size() < static_cast<size_t>(probe_k)) continue;
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= probe_k) {
                covered.set(codec.canonical(curr), 1u);
            }
        }
    }

    size_t added = 0;
    double cov_floor = std::max(2.0, prior_min_cov);
    size_t len_floor = std::max<size_t>(150, min_len);

    for (const auto& pu : prior) {
        if (!pu.active) continue;
        if (pu.seq.size() < len_floor) continue;
        if (pu.cov < cov_floor) continue;

        uint64_t curr = 0;
        int valid = 0;
        size_t total_km = 0, uncov_km = 0;
        for (size_t i = 0; i < pu.seq.size(); ++i) {
            uint8_t b = char_to_2bit(pu.seq[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= probe_k) {
                total_km++;
                if (covered.find(codec.canonical(curr)) == nullptr) uncov_km++;
            }
        }
        if (total_km == 0) continue;
        double uncov_ratio = static_cast<double>(uncov_km) / static_cast<double>(total_km);
        if (uncov_ratio >= 0.85) {
            current.push_back(pu);
            // Update covered k-mer set immediately to avoid duplicate appends across tiers
            std::string work;
            std::string_view sv = pu.seq;
            if (pu.is_circular && static_cast<int>(pu.seq.size()) >= probe_k) {
                work = pu.seq;
                work.append(pu.seq.data(), static_cast<size_t>(probe_k - 1));
                sv = work;
            }
            uint64_t c2 = 0;
            int v2 = 0;
            for (size_t i = 0; i < sv.size(); ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) { c2 = 0; v2 = 0; continue; }
                c2 = codec.shift_left(c2, b);
                v2++;
                if (v2 >= probe_k) covered.set(codec.canonical(c2), 1u);
            }
            added++;
        }
    }
    return added;
}

} // namespace ngcs_v2

#endif // NGCS_COMPACT_DBG_V2_HPP
