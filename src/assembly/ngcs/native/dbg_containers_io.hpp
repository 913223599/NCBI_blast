// -*- coding: utf-8 -*-
#ifndef NGCS_DBG_CONTAINERS_IO_HPP
#define NGCS_DBG_CONTAINERS_IO_HPP

#include <algorithm>
#include <array>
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
#include <queue>
#include <string>
#include <string_view>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#include <omp.h>

#if defined(__x86_64__) || defined(_M_X64) || defined(_M_IX86)
#include <xmmintrin.h>
#endif

#include "compact_kmer_v2.hpp"

#ifndef NGCS_V2_HAS_ZLIB
#if __has_include(<zlib.h>)
#include <zlib.h>
#define NGCS_V2_HAS_ZLIB 1
#endif
#endif

#ifndef NGCS_V2_HAS_ZLIB
#define NGCS_V2_HAS_ZLIB 0
struct gzFile_s;
typedef struct gzFile_s* gzFile;
inline gzFile gzopen(const char*, const char*) { return nullptr; }
inline int gzread(gzFile, void*, unsigned) { return -1; }
inline int gzclose(gzFile) { return 0; }
inline int64_t gzoffset(gzFile) { return 0; }
#endif

namespace ngcs_v2 {

inline void prefetch_read_t0(const void* addr) noexcept {
#if defined(__GNUC__) || defined(__clang__)
    __builtin_prefetch(addr, 0, 3);
#elif defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
    _mm_prefetch(static_cast<const char*>(addr), _MM_HINT_T0);
#else
    (void)addr;
#endif
}

inline void prefetch_write_t1(const void* addr) noexcept {
#if defined(__GNUC__) || defined(__clang__)
    __builtin_prefetch(addr, 1, 1);
#elif defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
    _mm_prefetch(static_cast<const char*>(addr), _MM_HINT_T1);
#else
    (void)addr;
#endif
}

// Lightweight spinlock to minimize contention on shard flush
class SpinLock {
    std::atomic_flag flag_ = ATOMIC_FLAG_INIT;
public:
    inline void lock() noexcept {
        int spins = 0;
        while (flag_.test_and_set(std::memory_order_acquire)) {
            if (++spins < 64) {
#if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
                _mm_pause();
#elif defined(__x86_64__) || defined(__i386__)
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
    bool insert_impl_with_hash(
        KArg&& key,
        uint64_t h,
        VArg&& val,
        int op,
        const ValType& delta = ValType{},
        const ValType& cap = ValType{}
    ) {
        if (static_cast<float>(num_elements_ + 1) / static_cast<float>(table_.size()) > max_load_factor_) {
            rehash(table_.size() * 2);
        }
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        KeyType cur_k(std::forward<KArg>(key));
        ValType cur_v(std::forward<VArg>(val));
        bool displaced = false;

        while (true) {
            Slot& slot = table_[idx];
            if (slot.dist == 0) {
                slot.key = std::move(cur_k);
                slot.val = std::move(cur_v);
                slot.dist = dist;
                num_elements_++;
                return true;
            }
            if (!displaced && slot.key == cur_k) {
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
                displaced = true;
            }
            dist++;
            idx = (idx + 1) & mask_;
            if (dist > 60000) {
                rehash(table_.size() * 2);
                if (displaced) {
                    insert_move_new(std::move(cur_k), std::move(cur_v));
                    return true;
                }
                return insert_impl_with_hash(std::move(cur_k), h, std::move(cur_v), op, delta, cap);
            }
        }
    }

    template <typename KArg, typename VArg>
    bool insert_impl(KArg&& key, VArg&& val, int op, const ValType& delta = ValType{}, const ValType& cap = ValType{}) {
        const uint64_t h = hasher_(key);
        return insert_impl_with_hash(std::forward<KArg>(key), h, std::forward<VArg>(val), op, delta, cap);
    }

public:
    explicit FlatRobinHoodMap(size_t initial_cap = 64, float max_load = 0.72f)
        : max_load_factor_(max_load) {
        size_t cap = next_pow2(initial_cap);
        table_.assign(cap, Slot{});
        mask_ = cap - 1;
    }

    inline size_t size() const noexcept { return num_elements_; }
    inline size_t capacity() const noexcept { return table_.size(); }
    inline size_t mask() const noexcept { return mask_; }
    inline size_t index_of_hash(uint64_t h) const noexcept { return static_cast<size_t>(h) & mask_; }
    inline bool empty() const noexcept { return num_elements_ == 0; }
    inline size_t slot_count() const noexcept { return table_.size(); }
    inline const Slot& slot_at(size_t idx) const noexcept { return table_[idx]; }
    inline Slot& slot_at(size_t idx) noexcept { return table_[idx]; }

    inline const ValType* find_index_by_hash(const KeyType& key, uint64_t h, size_t& idx_out) const noexcept {
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        while (true) {
            const Slot& slot = table_[idx];
            if (slot.dist == 0 || dist > slot.dist) return nullptr;
            if (slot.key == key) {
                idx_out = idx;
                return &slot.val;
            }
            dist++;
            idx = (idx + 1) & mask_;
        }
    }

    inline ValType* find_index_by_hash(const KeyType& key, uint64_t h, size_t& idx_out) noexcept {
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        while (true) {
            Slot& slot = table_[idx];
            if (slot.dist == 0 || dist > slot.dist) return nullptr;
            if (slot.key == key) {
                idx_out = idx;
                return &slot.val;
            }
            dist++;
            idx = (idx + 1) & mask_;
        }
    }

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

    inline bool add_sat_capped_with_hash(const KeyType& key, uint64_t h, const ValType& delta, const ValType& cap) {
        return insert_impl_with_hash(key, h, delta, 1, delta, cap);
    }

    inline bool add_sat_init_capped(const KeyType& key, const ValType& init_val, const ValType& delta, const ValType& cap) {
        return insert_impl(key, init_val, 3, delta, cap);
    }

    inline bool add_sat_init_capped_with_hash(
        const KeyType& key,
        uint64_t h,
        const ValType& init_val,
        const ValType& delta,
        const ValType& cap
    ) {
        return insert_impl_with_hash(key, h, init_val, 3, delta, cap);
    }

    inline void upsert_seed_count_with_hash(
        const KeyType& key,
        uint64_t h,
        bool keep,
        uint32_t max_postings,
        uint64_t count_mask,
        uint64_t keep_flag,
        uint64_t overflow_cnt
    ) {
        if constexpr (std::is_same_v<ValType, uint64_t>) {
            if (static_cast<float>(num_elements_ + 1) / static_cast<float>(table_.size()) > max_load_factor_) {
                rehash(table_.size() * 2);
            }
            const uint64_t kbit = keep ? keep_flag : 0ULL;
            size_t idx = static_cast<size_t>(h) & mask_;
            uint16_t dist = 1;
            KeyType cur_k = key;
            uint64_t cur_v = 1ULL | kbit;
            bool displaced = false;
            while (true) {
                Slot& slot = table_[idx];
                if (slot.dist == 0) {
                    slot.key = std::move(cur_k);
                    slot.val = cur_v;
                    slot.dist = dist;
                    num_elements_++;
                    return;
                }
                if (!displaced && slot.key == cur_k) {
                    uint64_t c = slot.val & count_mask;
                    if (c == overflow_cnt) return;
                    if (c >= static_cast<uint64_t>(max_postings)) {
                        slot.val = overflow_cnt;
                    } else {
                        slot.val = (c + 1ULL) | (slot.val & keep_flag) | kbit;
                    }
                    return;
                }
                if (dist > slot.dist) {
                    std::swap(cur_k, slot.key);
                    std::swap(cur_v, slot.val);
                    std::swap(dist, slot.dist);
                    displaced = true;
                }
                dist++;
                idx = (idx + 1) & mask_;
                if (dist > 60000) {
                    rehash(table_.size() * 2);
                    if (displaced) {
                        insert_move_new(std::move(cur_k), std::move(cur_v));
                    } else {
                        upsert_seed_count_with_hash(cur_k, h, keep, max_postings, count_mask, keep_flag, overflow_cnt);
                    }
                    return;
                }
            }
        }
    }

    inline bool raise_min(const KeyType& key, const ValType& floor_val) {
        return insert_impl(key, floor_val, 2);
    }

    inline bool raise_min_with_hash(const KeyType& key, uint64_t h, const ValType& floor_val) {
        return insert_impl_with_hash(key, h, floor_val, 2);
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
        if (num_elements_ == 0) return;
        size_t seen = 0;
        for (const auto& s : table_) {
            if (s.dist != 0) {
                cb(s.key, s.val);
                if (++seen == num_elements_) break;
            }
        }
    }

    template <typename Callback>
    inline void for_each_mut(Callback&& cb) {
        if (num_elements_ == 0) return;
        size_t seen = 0;
        for (auto& s : table_) {
            if (s.dist != 0) {
                cb(s.key, s.val);
                if (++seen == num_elements_) break;
            }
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
    uint64_t file_size_ = 0ULL;
    uint64_t plain_bytes_read_ = 0ULL;

    static bool detect_gzip_and_size(const std::string& path, uint64_t& size_out) {
        size_out = 0ULL;
        FILE* f = std::fopen(path.c_str(), "rb");
        if (!f) return false;
        unsigned char magic[2] = {0, 0};
        size_t n = std::fread(magic, 1, 2, f);
#if defined(_WIN32)
        if (_fseeki64(f, 0, SEEK_END) == 0) {
            long long sz = _ftelli64(f);
            if (sz > 0) size_out = static_cast<uint64_t>(sz);
        }
#else
        if (fseeko(f, 0, SEEK_END) == 0) {
            off_t sz = ftello(f);
            if (sz > 0) size_out = static_cast<uint64_t>(sz);
        }
#endif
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
            plain_bytes_read_ += static_cast<uint64_t>(n);
            buf_len_ = n;
        }
        return true;
    }

    // Zero-copy line skip using memchr('\n'); returns false on EOF with no bytes remaining.
    bool skip_line() {
        bool got_any = false;
        while (true) {
            if (buf_pos_ >= buf_len_) {
                if (!refill()) break;
            }
            const char* base = buf_.data() + buf_pos_;
            const size_t avail = buf_len_ - buf_pos_;
            const void* nl = std::memchr(base, '\n', avail);
            if (nl) {
                const size_t len = static_cast<size_t>(static_cast<const char*>(nl) - base);
                buf_pos_ += len + 1u;
                return true;
            }
            buf_pos_ = buf_len_;
            got_any = true;
        }
        return got_any;
    }

    // Zero-copy header line reader: skips blank lines and returns first char of non-empty header.
    bool skip_to_nonempty_header(char& first_ch_out) {
        first_ch_out = '\0';
        while (true) {
            if (buf_pos_ >= buf_len_) {
                if (!refill()) return false;
            }
            const char* base = buf_.data() + buf_pos_;
            const size_t avail = buf_len_ - buf_pos_;
            const void* nl = std::memchr(base, '\n', avail);
            if (nl) {
                size_t len = static_cast<size_t>(static_cast<const char*>(nl) - base);
                if (len > 0u && base[len - 1u] == '\r') len--;
                buf_pos_ += static_cast<size_t>(static_cast<const char*>(nl) - base) + 1u;
                if (len == 0u) continue;
                first_ch_out = base[0];
                return true;
            }
            // Header spans buffer boundary: capture first non-CR char if present and skip rest of line.
            if (avail == 1u && base[0] == '\r') {
                buf_pos_ = buf_len_;
                continue;
            }
            first_ch_out = base[0];
            buf_pos_ = buf_len_;
            while (true) {
                if (buf_pos_ >= buf_len_) {
                    if (!refill()) return true;
                }
                const char* b2 = buf_.data() + buf_pos_;
                const size_t a2 = buf_len_ - buf_pos_;
                const void* nl2 = std::memchr(b2, '\n', a2);
                if (nl2) {
                    buf_pos_ += static_cast<size_t>(static_cast<const char*>(nl2) - b2) + 1u;
                    return true;
                }
                buf_pos_ = buf_len_;
            }
        }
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
        is_gz_ = detect_gzip_and_size(path, file_size_);
        if (is_gz_) {
            gz_ = gzopen(path.c_str(), "rb");
            if (gz_) gzbuffer(gz_, 1u << 20);
        } else {
            fp_ = std::fopen(path.c_str(), "rb");
        }
    }

    ~FastqFileReader() { close(); }

    FastqFileReader(const FastqFileReader&) = delete;
    FastqFileReader& operator=(const FastqFileReader&) = delete;

    bool is_open() const noexcept { return (gz_ != nullptr) || (fp_ != nullptr); }
    uint64_t file_size_bytes() const noexcept { return file_size_; }

    uint64_t consumed_file_bytes() const noexcept {
        if (is_gz_) {
#ifdef NGCS_V2_HAS_ZLIB
            if (gz_) {
                const z_off_t off = gzoffset(gz_);
                return off > 0 ? static_cast<uint64_t>(off) : 0ULL;
            }
#endif
            return 0ULL;
        }
        const uint64_t rem = static_cast<uint64_t>(buf_len_ - buf_pos_);
        return (plain_bytes_read_ > rem) ? (plain_bytes_read_ - rem) : 0ULL;
    }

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

    // Read next sequence and quality lines; returns false on EOF.
    // Zero-copy skips header and '+' lines via memchr('\n').
    // Tolerates missing trailing newline, blank trailing lines, and truncated FASTA-like records.
    bool next_seq_with_qual(std::string& seq_out, std::string& qual_out) {
        char hdr_first = '\0';
        if (!skip_to_nonempty_header(hdr_first)) return false;
        if (!read_line(seq_out)) return false;
        if (!skip_line()) {
            qual_out.clear();
            return (hdr_first == '@' || hdr_first == '>');
        }
        if (!read_line(qual_out)) qual_out.clear();
        return true;
    }

    // Read next sequence line; returns false on EOF.
    bool next_seq(std::string& seq_out) {
        return next_seq_with_qual(seq_out, tmp_qual_);
    }

    // Read full 4-line FASTQ record (header line, sequence, quality); returns false on EOF.
    bool next_record(std::string& hdr_out, std::string& seq_out, std::string& qual_out) {
        while (read_line(hdr_out)) {
            if (hdr_out.empty()) continue;
            if (!read_line(seq_out)) return false;
            if (!skip_line()) {
                qual_out.clear();
                return (hdr_out[0] == '@' || hdr_out[0] == '>');
            }
            if (!read_line(qual_out)) qual_out.clear();
            return true;
        }
        return false;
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

// 4-bit quality-aware base encoding:
//   bit 0..1 = base A/C/G/T (0..3), lowercase normalized to uppercase
//   bit 2..3 = Phred quality tier (0=N/invalid, 1=Q<15, 2=Q15..27, 3=Q>=28)
// FASTA / missing-quality reads default to tier 3 for valid ACGT bases.
inline constexpr uint8_t qual_char_to_tier(char q) noexcept {
    int phred = static_cast<int>(static_cast<unsigned char>(q)) - 33;
    if (phred < 15) return 1u;
    if (phred < 28) return 2u;
    return 3u;
}

inline constexpr uint8_t encode_4bit_base_qual(char base, uint8_t qtier = 3u) noexcept {
    uint8_t b2 = 0xFFu;
    switch (base) {
        case 'A': case 'a': b2 = 0u; break;
        case 'C': case 'c': b2 = 1u; break;
        case 'G': case 'g': b2 = 2u; break;
        case 'T': case 't': b2 = 3u; break;
        default: return 0u;
    }
    if (qtier == 0u) return 0u;
    return static_cast<uint8_t>(((qtier & 0x03u) << 2) | b2);
}

inline constexpr char BIT4_TO_CHAR_LUT[16] = {
    'N', 'N', 'N', 'N',
    'A', 'C', 'G', 'T',
    'A', 'C', 'G', 'T',
    'A', 'C', 'G', 'T'
};
inline constexpr uint8_t BIT4_TO_2BIT_LUT[16] = {
    0xFFu, 0xFFu, 0xFFu, 0xFFu,
    0u, 1u, 2u, 3u,
    0u, 1u, 2u, 3u,
    0u, 1u, 2u, 3u
};

inline constexpr std::array<uint32_t, 256> make_byte_2bit_to_4char_lut() noexcept {
    std::array<uint32_t, 256> lut{};
    for (uint32_t byte = 0; byte < 256u; ++byte) {
        const uint32_t c0 = static_cast<uint8_t>(BIT2_TO_CHAR_LUT[(byte >> 6) & 3u]);
        const uint32_t c1 = static_cast<uint8_t>(BIT2_TO_CHAR_LUT[(byte >> 4) & 3u]);
        const uint32_t c2 = static_cast<uint8_t>(BIT2_TO_CHAR_LUT[(byte >> 2) & 3u]);
        const uint32_t c3 = static_cast<uint8_t>(BIT2_TO_CHAR_LUT[byte & 3u]);
        if constexpr (std::endian::native == std::endian::big) {
            lut[byte] = (c0 << 24) | (c1 << 16) | (c2 << 8) | c3;
        } else {
            lut[byte] = c0 | (c1 << 8) | (c2 << 16) | (c3 << 24);
        }
    }
    return lut;
}

// Flat 4-bit quality-aware packed read pool to eliminate millions of std::string heap allocations
// and repeated gzip decompression across multi-k tiers.
// Stores 2 bp per byte (low 2 bits = ACGT, high 2 bits = Phred tier), default cap 4.0 Gbp (~2.0 GB).
struct ReadPairPool {
    static constexpr size_t DEFAULT_MAX_TOTAL_BASES = 4000000000ULL;
    alignas(64) static constexpr std::array<uint32_t, 256> BYTE_2BIT_TO_4CHAR_LUT = make_byte_2bit_to_4char_lut();

    std::vector<uint8_t> data;
    std::vector<uint64_t> base_offsets; // length = num_slots + 1; if has_r2, slots are (2*i, 2*i+1)
    std::vector<uint64_t> n_positions;  // sorted N coordinates used only after shrink_to_2bit_after_ec()
    std::vector<uint64_t> slot_has_n_bits; // 1 bit per slot indicating presence of N bases
    size_t total_bases = 0;
    size_t total_pairs = 0;
    bool has_r2 = false;
    bool loaded = false;
    bool packed_2bit = false;

    static inline void atomic_update_byte(
        uint8_t& byte,
        uint8_t clear_mask,
        uint8_t set_val,
        size_t byte_idx
    ) noexcept {
#if defined(__cpp_lib_atomic_ref) && __cpp_lib_atomic_ref >= 201806L
        (void)byte_idx;
        std::atomic_ref<uint8_t> ab(byte);
        uint8_t cur = ab.load(std::memory_order_relaxed);
        while (!ab.compare_exchange_weak(
            cur, static_cast<uint8_t>((cur & clear_mask) | set_val),
            std::memory_order_relaxed, std::memory_order_relaxed)) {}
#elif defined(__GNUC__) || defined(__clang__)
        (void)byte_idx;
        uint8_t cur = __atomic_load_n(&byte, __ATOMIC_RELAXED);
        uint8_t next = static_cast<uint8_t>((cur & clear_mask) | set_val);
        while (!__atomic_compare_exchange_n(
            &byte, &cur, next, true, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
            next = static_cast<uint8_t>((cur & clear_mask) | set_val);
        }
#else
        // Fallback shard locks eliminate cross-nibble/cross-base data races on shared bytes.
        static std::array<SpinLock, 64> s_byte_locks{};
        SpinLockGuard g(s_byte_locks[byte_idx & 63u]);
        byte = static_cast<uint8_t>((byte & clear_mask) | set_val);
#endif
    }

    inline bool is_n_pos_2bit(uint64_t base_pos) const noexcept {
        return !n_positions.empty() &&
               std::binary_search(n_positions.begin(), n_positions.end(), base_pos);
    }

    inline bool has_n_in_slot(size_t slot) const noexcept {
        if (slot_has_n_bits.empty()) {
            return !packed_2bit || !n_positions.empty();
        }
        const size_t wi = slot >> 6;
        if (wi >= slot_has_n_bits.size()) return false;
        return ((slot_has_n_bits[wi] >> (slot & 63u)) & 1ULL) != 0ULL;
    }

    inline void slot_n_range(size_t slot, const uint64_t*& n_lo, const uint64_t*& n_hi) const noexcept {
        if (!packed_2bit || n_positions.empty() || !has_n_in_slot(slot)) {
            n_lo = nullptr;
            n_hi = nullptr;
            return;
        }
        const uint64_t b0 = base_offsets[slot];
        const uint64_t b1 = base_offsets[slot + 1u];
        const uint64_t* beg = n_positions.data();
        const uint64_t* end = beg + n_positions.size();
        n_lo = std::lower_bound(beg, end, b0);
        n_hi = std::lower_bound(n_lo, end, b1);
    }

    inline bool encode_kmer_2bit(
        size_t slot,
        size_t rel_pos,
        int sk,
        const uint64_t* n_lo,
        const uint64_t* n_hi,
        uint64_t& out_km
    ) const noexcept {
        if (sk <= 0 || sk > 29) return false;
        if (slot >= slot_count()) return false;
        const uint64_t b0 = base_offsets[slot];
        const uint64_t b1 = base_offsets[slot + 1u];
        const uint64_t slen = b1 - b0;
        if (static_cast<uint64_t>(rel_pos) > slen) return false;
        if (static_cast<uint64_t>(sk) > (slen - static_cast<uint64_t>(rel_pos))) return false;
        const uint64_t abs_p = b0 + static_cast<uint64_t>(rel_pos);
        if (packed_2bit) {
            if (n_lo != nullptr && n_lo < n_hi) {
                const uint64_t end_p = abs_p + static_cast<uint64_t>(sk);
                const uint64_t* p = (n_hi - n_lo > 8) ? std::lower_bound(n_lo, n_hi, abs_p) : n_lo;
                for (; p < n_hi; ++p) {
                    if (*p >= end_p) break;
                    if (*p >= abs_p) return false;
                }
            }
            const size_t byte_idx = static_cast<size_t>(abs_p >> 2);
            if (byte_idx + 8u <= data.size()) {
                uint64_t w = 0ULL;
                std::memcpy(&w, data.data() + byte_idx, sizeof(uint64_t));
                if constexpr (std::endian::native == std::endian::little) {
                    w = bswap64_portable(w);
                }
                const int shift = 64 - 2 * (static_cast<int>(abs_p & 3ULL) + sk);
                out_km = (w >> shift) & mask_64(sk);
                return true;
            }
            uint64_t km = 0ULL;
            for (int i = 0; i < sk; ++i) {
                const uint64_t bp = abs_p + static_cast<uint64_t>(i);
                const uint8_t byte = data[static_cast<size_t>(bp >> 2)];
                const uint8_t sh = static_cast<uint8_t>((3u - (bp & 3ULL)) * 2u);
                km = (km << 2) | static_cast<uint64_t>((byte >> sh) & 0x03u);
            }
            out_km = km;
            return true;
        }
        uint64_t km = 0ULL;
        for (int i = 0; i < sk; ++i) {
            const uint8_t b = base_2bit_at(abs_p + static_cast<uint64_t>(i));
            if (b == 0xFFu) return false;
            km = (km << 2) | static_cast<uint64_t>(b);
        }
        out_km = km;
        return true;
    }

    template <typename ValidFn, typename NFn>
    inline void for_each_base_in_slot(size_t slot, ValidFn&& cb_valid, NFn&& cb_n) const {
        const uint64_t b0 = base_offsets[slot];
        const uint64_t b1 = base_offsets[slot + 1u];
        if (b0 >= b1) return;
        if (packed_2bit) {
            if (!has_n_in_slot(slot)) {
                uint64_t pos = b0;
                while (pos < b1 && (pos & 3ULL) != 0ULL) {
                    const uint8_t byte = data[static_cast<size_t>(pos >> 2)];
                    const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                    cb_valid(static_cast<uint8_t>((byte >> sh) & 0x03u));
                    ++pos;
                }
                const uint64_t aligned_end = b1 & ~3ULL;
                const uint8_t* ptr = data.data() + static_cast<size_t>(pos >> 2);
                for (; pos < aligned_end; pos += 4ULL, ++ptr) {
                    const uint8_t byte = *ptr;
                    cb_valid(static_cast<uint8_t>((byte >> 6) & 0x03u));
                    cb_valid(static_cast<uint8_t>((byte >> 4) & 0x03u));
                    cb_valid(static_cast<uint8_t>((byte >> 2) & 0x03u));
                    cb_valid(static_cast<uint8_t>(byte & 0x03u));
                }
                while (pos < b1) {
                    const uint8_t byte = data[static_cast<size_t>(pos >> 2)];
                    const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                    cb_valid(static_cast<uint8_t>((byte >> sh) & 0x03u));
                    ++pos;
                }
            } else {
                const uint64_t* n_lo = nullptr;
                const uint64_t* n_hi = nullptr;
                slot_n_range(slot, n_lo, n_hi);
                const uint64_t* np = n_lo;
                for (uint64_t pos = b0; pos < b1; ++pos) {
                    if (np < n_hi && *np == pos) {
                        ++np;
                        cb_n();
                    } else {
                        const uint8_t byte = data[static_cast<size_t>(pos >> 2)];
                        const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                        cb_valid(static_cast<uint8_t>((byte >> sh) & 0x03u));
                    }
                }
            }
            return;
        }
        uint64_t pos = b0;
        if ((pos & 1ULL) != 0ULL && pos < b1) {
            const uint8_t b = BIT4_TO_2BIT_LUT[data[static_cast<size_t>(pos >> 1)] & 0x0Fu];
            if (b == 0xFFu) cb_n(); else cb_valid(b);
            ++pos;
        }
        const uint64_t aligned_end = b1 & ~1ULL;
        const uint8_t* ptr = data.data() + static_cast<size_t>(pos >> 1);
        for (; pos < aligned_end; pos += 2ULL, ++ptr) {
            const uint8_t byte = *ptr;
            const uint8_t b_hi = BIT4_TO_2BIT_LUT[byte >> 4];
            if (b_hi == 0xFFu) cb_n(); else cb_valid(b_hi);
            const uint8_t b_lo = BIT4_TO_2BIT_LUT[byte & 0x0Fu];
            if (b_lo == 0xFFu) cb_n(); else cb_valid(b_lo);
        }
        if (pos < b1) {
            const uint8_t b = BIT4_TO_2BIT_LUT[data[static_cast<size_t>(pos >> 1)] >> 4];
            if (b == 0xFFu) cb_n(); else cb_valid(b);
        }
    }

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
        if (packed_2bit) {
            if (is_n_pos_2bit(base_pos)) return 0u;
            const uint8_t byte = data[static_cast<size_t>(base_pos >> 2)];
            const uint8_t shift = static_cast<uint8_t>((3u - (base_pos & 3ULL)) * 2u);
            return static_cast<uint8_t>(0x0Cu | ((byte >> shift) & 0x03u));
        }
        uint8_t byte = data[static_cast<size_t>(base_pos >> 1)];
        return (base_pos & 1ULL) ? static_cast<uint8_t>(byte & 0x0Fu) : static_cast<uint8_t>(byte >> 4);
    }

    inline uint8_t base_2bit_at(uint64_t base_pos) const noexcept {
        if (packed_2bit) {
            if (is_n_pos_2bit(base_pos)) return 0xFFu;
            const uint8_t byte = data[static_cast<size_t>(base_pos >> 2)];
            const uint8_t shift = static_cast<uint8_t>((3u - (base_pos & 3ULL)) * 2u);
            return static_cast<uint8_t>((byte >> shift) & 0x03u);
        }
        return BIT4_TO_2BIT_LUT[nibble_at(base_pos)];
    }

    inline uint8_t qual_tier_at(uint64_t base_pos) const noexcept {
        if (packed_2bit) {
            return is_n_pos_2bit(base_pos) ? 0u : 3u;
        }
        return static_cast<uint8_t>((nibble_at(base_pos) >> 2) & 0x03u);
    }

    // Update packed base and quality tier in place; b2==0xFF or qtier==0 stores N (0x00) in 4-bit mode.
    // Note: call shrink_to_2bit_after_ec() only after quality-aware base correction is complete.
    inline void set_base_2bit_at(uint64_t base_pos, uint8_t b2, uint8_t qtier = 2u) noexcept {
        if (packed_2bit) {
            if (b2 == 0xFFu || b2 > 3u || qtier == 0u) return;
            const size_t byte_idx = static_cast<size_t>(base_pos >> 2);
            const uint8_t shift = static_cast<uint8_t>((3u - (base_pos & 3ULL)) * 2u);
            const uint8_t clear_mask = static_cast<uint8_t>(~(0x03u << shift));
            const uint8_t set_val = static_cast<uint8_t>((b2 & 0x03u) << shift);
            atomic_update_byte(data[byte_idx], clear_mask, set_val, byte_idx);
            return;
        }
        const uint8_t nib = (b2 == 0xFFu || b2 > 3u || qtier == 0u)
            ? 0u
            : static_cast<uint8_t>(((qtier & 0x03u) << 2) | (b2 & 0x03u));
        const size_t byte_idx = static_cast<size_t>(base_pos >> 1);
        const uint8_t shift = (base_pos & 1ULL) ? 0u : 4u;
        const uint8_t clear_mask = static_cast<uint8_t>(~(0x0Fu << shift));
        const uint8_t set_val = static_cast<uint8_t>(nib << shift);
        atomic_update_byte(data[byte_idx], clear_mask, set_val, byte_idx);
        if (nib == 0u && base_offsets.size() >= 2u && !slot_has_n_bits.empty()) {
            auto it = std::upper_bound(base_offsets.begin(), base_offsets.end(), base_pos);
            if (it != base_offsets.begin() && it != base_offsets.end()) {
                const size_t slot = static_cast<size_t>((it - base_offsets.begin()) - 1);
                const size_t wi = slot >> 6;
                if (wi < slot_has_n_bits.size()) {
                    const uint64_t bit = 1ULL << (slot & 63u);
#if defined(__cpp_lib_atomic_ref) && __cpp_lib_atomic_ref >= 201806L
                    std::atomic_ref<uint64_t>(slot_has_n_bits[wi]).fetch_or(bit, std::memory_order_relaxed);
#elif defined(__GNUC__) || defined(__clang__)
                    __atomic_fetch_or(&slot_has_n_bits[wi], bit, __ATOMIC_RELAXED);
#else
                    static std::array<SpinLock, 64> s_nbit_locks{};
                    SpinLockGuard g(s_nbit_locks[wi & 63u]);
                    slot_has_n_bits[wi] |= bit;
#endif
                }
            }
        }
    }

    // Losslessly repack 4-bit (base+qual) storage into 2-bit storage once error correction finishes.
    // Preserves N positions in a sorted index vector and per-slot N presence bitmap; aborts if N overhead > 1 bit/base.
    // Appends 8-byte zero sentinel tail so encode_kmer_2bit 8-byte loads never read past end.
    // Optionally splices validated sparse 1-2 bp Indel corrections in the same pass without extra full-pool copies.
    // Returns bytes released (0 if skipped or already 2-bit packed).
    size_t shrink_to_2bit_after_ec(
        int threads = 1,
        const std::vector<std::pair<uint64_t, std::string>>* indel_fixes = nullptr
    ) {
        if (!loaded || packed_2bit || total_bases == 0u) return 0u;
        const size_t nslots = slot_count();
        if (indel_fixes != nullptr && !indel_fixes->empty()) {
            std::unordered_map<size_t, const std::string*> fix_map;
            fix_map.reserve(indel_fixes->size() * 2u);
            for (const auto& kv : *indel_fixes) {
                if (kv.first < nslots && !kv.second.empty()) fix_map[static_cast<size_t>(kv.first)] = &kv.second;
            }
            if (!fix_map.empty()) {
                std::vector<uint64_t> new_offsets(nslots + 1u, 0ULL);
                uint64_t acc = 0ULL;
                for (size_t sl = 0; sl < nslots; ++sl) {
                    new_offsets[sl] = acc;
                    auto it = fix_map.find(sl);
                    if (it != fix_map.end()) acc += static_cast<uint64_t>(it->second->size());
                    else acc += (base_offsets[sl + 1u] - base_offsets[sl]);
                }
                new_offsets[nslots] = acc;
                const size_t n_budget_fix = static_cast<size_t>(acc) / (8u * sizeof(uint64_t));
                std::vector<uint8_t> packed_fix(static_cast<size_t>((acc + 3ULL) >> 2) + 8u, 0u);
                std::vector<uint64_t> n_pos_fix;
                std::vector<uint64_t> new_has_n_fix((nslots + 63u) >> 6, 0ULL);
                for (size_t sl = 0; sl < nslots; ++sl) {
                    uint64_t dst = new_offsets[sl];
                    bool slot_n = false;
                    auto it = fix_map.find(sl);
                    if (it != fix_map.end()) {
                        for (char ch : *(it->second)) {
                            uint8_t b2 = char_to_2bit(ch);
                            if (b2 == 0xFFu) {
                                n_pos_fix.push_back(dst);
                                slot_n = true;
                                b2 = 0u;
                            }
                            const uint8_t shift = static_cast<uint8_t>((3u - (dst & 3ULL)) * 2u);
                            packed_fix[static_cast<size_t>(dst >> 2)] |= static_cast<uint8_t>(b2 << shift);
                            ++dst;
                        }
                    } else {
                        for (uint64_t src = base_offsets[sl]; src < base_offsets[sl + 1u]; ++src) {
                            const uint8_t byte4 = data[static_cast<size_t>(src >> 1)];
                            const uint8_t nib = (src & 1ULL) ? static_cast<uint8_t>(byte4 & 0x0Fu) : static_cast<uint8_t>(byte4 >> 4);
                            uint8_t b2 = BIT4_TO_2BIT_LUT[nib];
                            if (b2 == 0xFFu) {
                                n_pos_fix.push_back(dst);
                                slot_n = true;
                                b2 = 0u;
                            }
                            const uint8_t shift = static_cast<uint8_t>((3u - (dst & 3ULL)) * 2u);
                            packed_fix[static_cast<size_t>(dst >> 2)] |= static_cast<uint8_t>(b2 << shift);
                            ++dst;
                        }
                    }
                    if (slot_n) new_has_n_fix[sl >> 6] |= (1ULL << (sl & 63u));
                    if (n_pos_fix.size() > n_budget_fix) {
                        std::vector<uint8_t> packed4(static_cast<size_t>((acc + 1ULL) >> 1), 0u);
                        for (size_t s2 = 0; s2 < nslots; ++s2) {
                            uint64_t d2 = new_offsets[s2];
                            auto it2 = fix_map.find(s2);
                            if (it2 != fix_map.end()) {
                                for (char ch : *(it2->second)) {
                                    const uint8_t b2 = char_to_2bit(ch);
                                    const uint8_t nib = (b2 == 0xFFu) ? 0u : static_cast<uint8_t>(0x0Cu | (b2 & 3u));
                                    const size_t bi = static_cast<size_t>(d2 >> 1);
                                    if (d2 & 1ULL) packed4[bi] = static_cast<uint8_t>((packed4[bi] & 0xF0u) | nib);
                                    else packed4[bi] = static_cast<uint8_t>((packed4[bi] & 0x0Fu) | (nib << 4));
                                    ++d2;
                                }
                            } else {
                                for (uint64_t s_pos = base_offsets[s2]; s_pos < base_offsets[s2 + 1u]; ++s_pos) {
                                    const uint8_t byte4 = data[static_cast<size_t>(s_pos >> 1)];
                                    const uint8_t nib = (s_pos & 1ULL) ? static_cast<uint8_t>(byte4 & 0x0Fu) : static_cast<uint8_t>(byte4 >> 4);
                                    const size_t bi = static_cast<size_t>(d2 >> 1);
                                    if (d2 & 1ULL) packed4[bi] = static_cast<uint8_t>((packed4[bi] & 0xF0u) | nib);
                                    else packed4[bi] = static_cast<uint8_t>((packed4[bi] & 0x0Fu) | (nib << 4));
                                    ++d2;
                                }
                            }
                        }
                        data.swap(packed4);
                        base_offsets.swap(new_offsets);
                        total_bases = static_cast<size_t>(acc);
                        return 0u;
                    }
                }
                const size_t old_b = data.capacity();
                data.swap(packed_fix);
                data.shrink_to_fit();
                base_offsets.swap(new_offsets);
                total_bases = static_cast<size_t>(acc);
                n_positions.swap(n_pos_fix);
                slot_has_n_bits.swap(new_has_n_fix);
                packed_2bit = true;
                const size_t kept_b = data.capacity() + n_positions.capacity() * sizeof(uint64_t);
                return (old_b > kept_b) ? (old_b - kept_b) : 0u;
            }
        }
        const size_t n_budget = total_bases / (8u * sizeof(uint64_t));
        const size_t new_bytes = (total_bases + 3u) >> 2;
        if (new_bytes >= data.size()) return 0u;

        std::vector<uint8_t> packed(new_bytes + 8u, 0u);
        std::vector<uint64_t> n_pos;
        std::vector<uint64_t> new_has_n((nslots + 63u) >> 6, 0ULL);

        auto pack_slot_range = [&](
            size_t s_beg, size_t s_end,
            std::vector<uint64_t>& out_n,
            std::vector<size_t>& out_n_slots,
            bool& over_budget
        ) {
            for (size_t slot = s_beg; slot < s_end; ++slot) {
                const uint64_t b0 = base_offsets[slot];
                const uint64_t b1 = base_offsets[slot + 1u];
                bool slot_n = false;
                uint64_t i = b0;
                // Prefix until 4-base aligned
                while (i < b1 && (i & 3ULL) != 0ULL) {
                    const uint8_t byte4 = data[static_cast<size_t>(i >> 1)];
                    const uint8_t nib = (i & 1ULL) ? static_cast<uint8_t>(byte4 & 0x0Fu) : static_cast<uint8_t>(byte4 >> 4);
                    uint8_t b2 = BIT4_TO_2BIT_LUT[nib];
                    if (b2 == 0xFFu) {
                        out_n.push_back(i);
                        slot_n = true;
                        b2 = 0u;
                        if (out_n.size() > n_budget) { over_budget = true; return; }
                    }
                    const uint8_t shift = static_cast<uint8_t>((3u - (i & 3ULL)) * 2u);
                    packed[static_cast<size_t>(i >> 2)] |= static_cast<uint8_t>(b2 << shift);
                    ++i;
                }
                // Fast aligned body: 4 bases (2 source bytes -> 1 dest byte)
                const uint64_t aligned_end = b1 & ~3ULL;
                const uint8_t* src = data.data() + static_cast<size_t>(i >> 1);
                uint8_t* dst = packed.data() + static_cast<size_t>(i >> 2);
                for (; i < aligned_end; i += 4ULL, src += 2, ++dst) {
                    const uint8_t s0 = src[0];
                    const uint8_t s1 = src[1];
                    const uint8_t n0 = static_cast<uint8_t>(s0 >> 4);
                    const uint8_t n1 = static_cast<uint8_t>(s0 & 0x0Fu);
                    const uint8_t n2 = static_cast<uint8_t>(s1 >> 4);
                    const uint8_t n3 = static_cast<uint8_t>(s1 & 0x0Fu);
                    if ((n0 & 0x0Cu) != 0u && (n1 & 0x0Cu) != 0u && (n2 & 0x0Cu) != 0u && (n3 & 0x0Cu) != 0u) {
                        *dst = static_cast<uint8_t>(
                            ((n0 & 0x03u) << 6) | ((n1 & 0x03u) << 4) | ((n2 & 0x03u) << 2) | (n3 & 0x03u)
                        );
                    } else {
                        const uint8_t ns[4] = {n0, n1, n2, n3};
                        uint8_t out_b = 0u;
                        for (uint32_t j = 0; j < 4u; ++j) {
                            uint8_t b2 = BIT4_TO_2BIT_LUT[ns[j]];
                            if (b2 == 0xFFu) {
                                out_n.push_back(i + j);
                                slot_n = true;
                                b2 = 0u;
                                if (out_n.size() > n_budget) { over_budget = true; return; }
                            }
                            out_b |= static_cast<uint8_t>(b2 << ((3u - j) * 2u));
                        }
                        *dst = out_b;
                    }
                }
                // Suffix
                while (i < b1) {
                    const uint8_t byte4 = data[static_cast<size_t>(i >> 1)];
                    const uint8_t nib = (i & 1ULL) ? static_cast<uint8_t>(byte4 & 0x0Fu) : static_cast<uint8_t>(byte4 >> 4);
                    uint8_t b2 = BIT4_TO_2BIT_LUT[nib];
                    if (b2 == 0xFFu) {
                        out_n.push_back(i);
                        slot_n = true;
                        b2 = 0u;
                        if (out_n.size() > n_budget) { over_budget = true; return; }
                    }
                    const uint8_t shift = static_cast<uint8_t>((3u - (i & 3ULL)) * 2u);
                    packed[static_cast<size_t>(i >> 2)] |= static_cast<uint8_t>(b2 << shift);
                    ++i;
                }
                if (slot_n) out_n_slots.push_back(slot);
            }
        };

        const int n_threads = std::max(1, threads);
        if (n_threads <= 1 || nslots < 16384u) {
            std::vector<size_t> n_slots;
            bool over = false;
            pack_slot_range(0u, nslots, n_pos, n_slots, over);
            if (over || n_pos.size() > n_budget || (new_bytes + n_pos.size() * sizeof(uint64_t)) >= data.size()) {
                return 0u;
            }
            for (size_t sl : n_slots) new_has_n[sl >> 6] |= (1ULL << (sl & 63u));
        } else {
            // Partition slots on exact 4-base-aligned byte boundaries so thread output ranges never overlap.
            std::vector<size_t> cuts;
            cuts.reserve(static_cast<size_t>(n_threads) + 1u);
            cuts.push_back(0u);
            for (int t = 1; t < n_threads; ++t) {
                size_t cand = (nslots * static_cast<size_t>(t)) / static_cast<size_t>(n_threads);
                size_t found = nslots;
                const size_t limit = std::min(nslots, cand + 64u);
                for (size_t s = cand; s < limit; ++s) {
                    if ((base_offsets[s] & 3ULL) == 0ULL) { found = s; break; }
                }
                if (found < nslots && found > cuts.back()) cuts.push_back(found);
            }
            cuts.push_back(nslots);

            const size_t n_segs = cuts.size() - 1u;
            std::vector<std::vector<uint64_t>> seg_n(n_segs);
            std::vector<std::vector<size_t>> seg_n_slots(n_segs);
            std::vector<uint8_t> seg_over(n_segs, 0u);

            #pragma omp parallel for schedule(static, 1) num_threads(n_threads)
            for (size_t si = 0; si < n_segs; ++si) {
                bool over = false;
                pack_slot_range(cuts[si], cuts[si + 1u], seg_n[si], seg_n_slots[si], over);
                if (over) seg_over[si] = 1u;
            }

            size_t total_n = 0u;
            for (size_t si = 0; si < n_segs; ++si) {
                if (seg_over[si]) return 0u;
                total_n += seg_n[si].size();
            }
            if (total_n > n_budget || (new_bytes + total_n * sizeof(uint64_t)) >= data.size()) {
                return 0u;
            }
            n_pos.reserve(total_n);
            for (size_t si = 0; si < n_segs; ++si) {
                n_pos.insert(n_pos.end(), seg_n[si].begin(), seg_n[si].end());
                for (size_t sl : seg_n_slots[si]) new_has_n[sl >> 6] |= (1ULL << (sl & 63u));
            }
        }

        const size_t old_bytes = data.capacity();
        data.swap(packed);
        data.shrink_to_fit();
        n_positions.swap(n_pos);
        slot_has_n_bits.swap(new_has_n);
        packed_2bit = true;
        const size_t kept_bytes = data.capacity() + n_positions.capacity() * sizeof(uint64_t);
        return (old_bytes > kept_bytes) ? (old_bytes - kept_bytes) : 0u;
    }

    inline void append_seq(std::string_view s, std::string_view q = {}) {
        if (base_offsets.empty()) base_offsets.push_back(0ULL);
        const size_t slot = base_offsets.size() - 1u;
        const bool has_q = (q.size() == s.size() && !q.empty());
        uint64_t pos = total_bases;
        bool saw_n = false;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t qtier = has_q ? qual_char_to_tier(q[i]) : 3u;
            uint8_t nib = encode_4bit_base_qual(s[i], qtier);
            if (nib == 0u) saw_n = true;
            if ((pos & 1ULL) == 0ULL) {
                data.push_back(static_cast<uint8_t>(nib << 4));
            } else {
                data.back() |= nib;
            }
            pos++;
        }
        total_bases = static_cast<size_t>(pos);
        base_offsets.push_back(pos);
        const size_t wi = slot >> 6;
        if (slot_has_n_bits.size() <= wi) {
            slot_has_n_bits.resize(wi + 1u, 0ULL);
        }
        if (saw_n) {
            slot_has_n_bits[wi] |= (1ULL << (slot & 63u));
        }
    }

    void decode_slot_into(size_t slot, std::string& out) const {
        const uint64_t b0 = base_offsets[slot];
        const uint64_t b1 = base_offsets[slot + 1u];
        const size_t len = static_cast<size_t>(b1 - b0);
        out.resize(len);
        if (len == 0u) return;
        char* dst = out.data();
        if (packed_2bit) {
            uint64_t pos = b0;
            size_t oi = 0u;
            while (pos < b1 && (pos & 3ULL) != 0ULL) {
                const uint8_t byte = data[static_cast<size_t>(pos >> 2)];
                const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                dst[oi++] = BIT2_TO_CHAR_LUT[(byte >> sh) & 0x03u];
                ++pos;
            }
            const uint64_t aligned_end = b1 & ~3ULL;
            const uint8_t* src = data.data() + static_cast<size_t>(pos >> 2);
            for (; pos < aligned_end; pos += 4ULL, ++src, oi += 4u) {
                const uint32_t chars4 = BYTE_2BIT_TO_4CHAR_LUT[*src];
                std::memcpy(dst + oi, &chars4, 4u);
            }
            while (pos < b1) {
                const uint8_t byte = data[static_cast<size_t>(pos >> 2)];
                const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                dst[oi++] = BIT2_TO_CHAR_LUT[(byte >> sh) & 0x03u];
                ++pos;
            }
            if (has_n_in_slot(slot)) {
                const uint64_t* n_lo = nullptr;
                const uint64_t* n_hi = nullptr;
                slot_n_range(slot, n_lo, n_hi);
                for (const uint64_t* np = n_lo; np < n_hi; ++np) {
                    dst[static_cast<size_t>(*np - b0)] = 'N';
                }
            }
            return;
        }
        uint64_t pos = b0;
        size_t oi = 0u;
        if ((pos & 1ULL) != 0ULL && pos < b1) {
            dst[oi++] = BIT4_TO_CHAR_LUT[data[static_cast<size_t>(pos >> 1)] & 0x0Fu];
            ++pos;
        }
        const uint64_t aligned_end = b1 & ~1ULL;
        const uint8_t* src = data.data() + static_cast<size_t>(pos >> 1);
        for (; pos < aligned_end; pos += 2ULL, ++src, oi += 2u) {
            const uint8_t byte = *src;
            dst[oi] = BIT4_TO_CHAR_LUT[byte >> 4];
            dst[oi + 1u] = BIT4_TO_CHAR_LUT[byte & 0x0Fu];
        }
        if (pos < b1) {
            dst[oi] = BIT4_TO_CHAR_LUT[data[static_cast<size_t>(pos >> 1)] >> 4];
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
        n_positions.clear();
        n_positions.shrink_to_fit();
        slot_has_n_bits.clear();
        slot_has_n_bits.shrink_to_fit();
        total_bases = 0;
        total_pairs = 0;
        loaded = false;
        packed_2bit = false;
    }

    inline void append_encoded_nibs(const uint8_t* nibs, size_t len, bool saw_n) {
        if (base_offsets.empty()) base_offsets.push_back(0ULL);
        const size_t slot = base_offsets.size() - 1u;
        uint64_t pos = total_bases;
        size_t i = 0u;
        if ((pos & 1ULL) != 0ULL && i < len) {
            data.back() |= nibs[i++];
            pos++;
        }
        const size_t pair_end = i + ((len - i) & ~size_t{1});
        if (pair_end > i) {
            const size_t old_sz = data.size();
            const size_t add_bytes = (pair_end - i) >> 1;
            data.resize(old_sz + add_bytes);
            uint8_t* dst = data.data() + old_sz;
            for (; i < pair_end; i += 2u, ++dst) {
                *dst = static_cast<uint8_t>((nibs[i] << 4) | nibs[i + 1u]);
            }
            pos += (add_bytes << 1);
        }
        if (i < len) {
            data.push_back(static_cast<uint8_t>(nibs[i] << 4));
            pos++;
        }
        total_bases = static_cast<size_t>(pos);
        base_offsets.push_back(pos);
        const size_t need_words = (slot >> 6) + 1u;
        if (slot_has_n_bits.size() < need_words) {
            slot_has_n_bits.resize(need_words, 0ULL);
        }
        if (saw_n) {
            slot_has_n_bits[slot >> 6] |= (1ULL << (slot & 63u));
        }
    }

    static ReadPairPool try_load(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs = 0,
        size_t max_total_bases = DEFAULT_MAX_TOTAL_BASES,
        int threads = 1
    ) {
        ReadPairPool pool;
        pool.has_r2 = (!fq2.empty() && fq2 != "-");
        FastqFileReader f1(fq1);
        FastqFileReader f2(pool.has_r2 ? fq2 : "");
        if (!f1.is_open()) return pool;

        pool.base_offsets.reserve(262144);
        pool.base_offsets.push_back(0ULL);
        pool.data.reserve(std::min<size_t>(max_total_bases / 2 + 16, 16ULL * 1024 * 1024));

        if (pool.has_r2 && f2.is_open() && threads >= 2) {
            // Double-buffered 2-side parallel gzip decompression overlapped with main-thread pool merge.
            // Strictly bit-exact vs 1-thread load (appends pairs in deterministic index order).
            constexpr size_t BATCH_READS = 65536u;
            struct EncBatch {
                std::vector<uint8_t> nibs;
                std::vector<uint32_t> offs;
                std::vector<uint8_t> has_n;
                size_t count = 0u;
                void reserve_hint(size_t n) {
                    nibs.reserve(n * 152u);
                    offs.reserve(n + 1u);
                    has_n.reserve(n);
                }
                void clear() {
                    nibs.clear();
                    offs.clear();
                    offs.push_back(0u);
                    has_n.clear();
                    count = 0u;
                }
            };
            EncBatch b1_a, b2_a, b1_b, b2_b;
            b1_a.reserve_hint(BATCH_READS);
            b2_a.reserve_hint(BATCH_READS);
            b1_b.reserve_hint(BATCH_READS);
            b2_b.reserve_hint(BATCH_READS);

            auto fill_side = [](FastqFileReader& fr, EncBatch& out, size_t limit) {
                out.clear();
                std::string s, q;
                while (out.count < limit && fr.next_seq_with_qual(s, q)) {
                    const size_t slen = s.size();
                    const bool has_q = (q.size() == slen && !q.empty());
                    const size_t old_sz = out.nibs.size();
                    out.nibs.resize(old_sz + slen);
                    uint8_t* dst = out.nibs.data() + old_sz;
                    uint8_t saw_n = 0u;
                    for (size_t i = 0; i < slen; ++i) {
                        const uint8_t qt = has_q ? qual_char_to_tier(q[i]) : 3u;
                        const uint8_t nib = encode_4bit_base_qual(s[i], qt);
                        if (nib == 0u) saw_n = 1u;
                        dst[i] = nib;
                    }
                    out.offs.push_back(static_cast<uint32_t>(out.nibs.size()));
                    out.has_n.push_back(saw_n);
                    out.count++;
                }
            };

            auto append_batch = [&](const EncBatch& b1, const EncBatch& b2) -> bool {
                const size_t n_batch = std::max(b1.count, b2.count);
                for (size_t i = 0; i < n_batch; ++i) {
                    const size_t l1 = (i < b1.count) ? static_cast<size_t>(b1.offs[i + 1u] - b1.offs[i]) : 0u;
                    const size_t l2 = (i < b2.count) ? static_cast<size_t>(b2.offs[i + 1u] - b2.offs[i]) : 0u;
                    if (pool.total_bases + l1 + l2 > max_total_bases) {
                        pool.clear_storage();
                        return false;
                    }
                    if (l1 > 0u) {
                        pool.append_encoded_nibs(b1.nibs.data() + b1.offs[i], l1, b1.has_n[i] != 0u);
                    } else {
                        pool.append_encoded_nibs(nullptr, 0u, false);
                    }
                    if (l2 > 0u) {
                        pool.append_encoded_nibs(b2.nibs.data() + b2.offs[i], l2, b2.has_n[i] != 0u);
                    } else {
                        pool.append_encoded_nibs(nullptr, 0u, false);
                    }
                    pool.total_pairs++;
                }
                return true;
            };

            bool did_reserve_est = false;
            auto try_reserve_from_first_batch = [&](const EncBatch& b1, const EncBatch& b2) {
                if (did_reserve_est) return;
                did_reserve_est = true;
                const uint64_t fsz_total = f1.file_size_bytes() + f2.file_size_bytes();
                const uint64_t fcons = f1.consumed_file_bytes() + f2.consumed_file_bytes();
                const uint64_t first_bases = static_cast<uint64_t>(b1.nibs.size() + b2.nibs.size());
                const size_t first_pairs = std::max(b1.count, b2.count);
                if (fsz_total == 0ULL || fcons == 0ULL || first_bases == 0ULL || first_pairs == 0u) return;
                const double ratio = static_cast<double>(fsz_total) / static_cast<double>(fcons);
                if (!(ratio > 1.05 && ratio < 2000.0)) return;
                const uint64_t est_bases = static_cast<uint64_t>(
                    static_cast<double>(first_bases) * ratio * 1.08
                );
                const uint64_t est_pairs = static_cast<uint64_t>(
                    static_cast<double>(first_pairs) * ratio * 1.08
                );
                const size_t cap_bases = static_cast<size_t>(std::min<uint64_t>(est_bases, max_total_bases));
                const size_t cap_pairs = (max_pairs > 0u)
                    ? static_cast<size_t>(std::min<uint64_t>(est_pairs, max_pairs))
                    : static_cast<size_t>(std::min<uint64_t>(est_pairs, 200000000ULL));
                const size_t cap_bytes = (cap_bases + 1u) >> 1;
                if (cap_bytes > pool.data.capacity()) pool.data.reserve(cap_bytes);
                if (cap_pairs * 2u + 1u > pool.base_offsets.capacity()) pool.base_offsets.reserve(cap_pairs * 2u + 1u);
                const size_t nbits_words = (cap_pairs * 2u) / 64u + 2u;
                if (nbits_words > pool.slot_has_n_bits.capacity()) pool.slot_has_n_bits.reserve(nbits_words);
            };

            EncBatch* cur1 = &b1_a;
            EncBatch* cur2 = &b2_a;
            EncBatch* nxt1 = &b1_b;
            EncBatch* nxt2 = &b2_b;

            size_t want_init = (max_pairs > 0u) ? std::min(BATCH_READS, max_pairs) : BATCH_READS;
            #pragma omp parallel sections num_threads(2)
            {
                #pragma omp section
                { fill_side(f1, *cur1, want_init); }
                #pragma omp section
                { fill_side(f2, *cur2, want_init); }
            }
            size_t issued_pairs = std::max(cur1->count, cur2->count);
            bool has_cur = (issued_pairs > 0u);
            if (has_cur && (cur1->count == want_init || cur2->count == want_init)) {
                try_reserve_from_first_batch(*cur1, *cur2);
            }

            while (has_cur) {
                const bool prev_full = (cur1->count == want_init || cur2->count == want_init);
                size_t want_next = 0u;
                if (prev_full) {
                    if (max_pairs == 0u) {
                        want_next = BATCH_READS;
                    } else if (issued_pairs < max_pairs) {
                        want_next = std::min(BATCH_READS, max_pairs - issued_pairs);
                    }
                }
                if (want_next == 0u) {
                    if (!append_batch(*cur1, *cur2)) return pool;
                    break;
                }

                bool merge_ok = true;
                const int sec_threads = std::min(threads, 3);
                #pragma omp parallel sections num_threads(sec_threads)
                {
                    #pragma omp section
                    { merge_ok = append_batch(*cur1, *cur2); }
                    #pragma omp section
                    { fill_side(f1, *nxt1, want_next); }
                    #pragma omp section
                    { fill_side(f2, *nxt2, want_next); }
                }
                if (!merge_ok) return pool;
                want_init = want_next;
                const size_t n_nxt = std::max(nxt1->count, nxt2->count);
                issued_pairs += n_nxt;
                has_cur = (n_nxt > 0u);
                std::swap(cur1, nxt1);
                std::swap(cur2, nxt2);
            }
            pool.loaded = true;
            return pool;
        }

        std::string s1, s2, q1, q2;
        while (true) {
            if (max_pairs > 0 && pool.total_pairs >= max_pairs) break;
            bool ok1 = f1.next_seq_with_qual(s1, q1);
            bool ok2 = (pool.has_r2 && f2.is_open()) ? f2.next_seq_with_qual(s2, q2) : false;
            if (!ok1 && !ok2) break;
            size_t add_bases = (ok1 ? s1.size() : 0) + (ok2 ? s2.size() : 0);
            if (pool.total_bases + add_bases > max_total_bases) {
                // Exceeds memory cap: abort caching and fall back to streaming
                pool.clear_storage();
                return pool;
            }
            if (ok1) {
                pool.append_seq(std::string_view(s1), std::string_view(q1));
            } else {
                pool.append_seq(std::string_view{}, std::string_view{});
            }
            if (pool.has_r2) {
                if (ok2) {
                    pool.append_seq(std::string_view(s2), std::string_view(q2));
                } else {
                    pool.append_seq(std::string_view{}, std::string_view{});
                }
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

} // namespace ngcs_v2

#endif // NGCS_DBG_CONTAINERS_IO_HPP
