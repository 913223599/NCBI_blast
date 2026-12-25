// -*- coding: utf-8 -*-
// NGCS v2 Compact 2-bit K-mer Encoding & SplitMix64 Hashing
// Pure standard C++20, compatible with GCC / Clang / MSVC
// Supports: uint64_t (k <= 32), uint128_kmer (k <= 64), uint192_kmer (k <= 96), uint256_kmer (k <= 128), uint512_kmer (k <= 256)
#ifndef NGCS_COMPACT_KMER_V2_HPP
#define NGCS_COMPACT_KMER_V2_HPP

#include <array>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string>
#include <string_view>

#if defined(_MSC_VER)
#include <intrin.h>
#endif

namespace ngcs_v2 {

// 2-bit base LUT: A=0, C=1, G=2, T=3, invalid/N=0xFF
inline constexpr std::array<uint8_t, 256> make_char_to_2bit_lut() noexcept {
    std::array<uint8_t, 256> lut{};
    for (size_t i = 0; i < 256; ++i) lut[i] = 0xFF;
    lut[static_cast<unsigned char>('A')] = 0;
    lut[static_cast<unsigned char>('a')] = 0;
    lut[static_cast<unsigned char>('C')] = 1;
    lut[static_cast<unsigned char>('c')] = 1;
    lut[static_cast<unsigned char>('G')] = 2;
    lut[static_cast<unsigned char>('g')] = 2;
    lut[static_cast<unsigned char>('T')] = 3;
    lut[static_cast<unsigned char>('t')] = 3;
    return lut;
}

inline constexpr std::array<uint8_t, 256> CHAR_TO_2BIT_LUT = make_char_to_2bit_lut();
inline constexpr char BIT2_TO_CHAR_LUT[4] = {'A', 'C', 'G', 'T'};

inline uint8_t char_to_2bit(char c) noexcept {
    return CHAR_TO_2BIT_LUT[static_cast<unsigned char>(c)];
}

inline char bit2_to_char(uint8_t b) noexcept {
    return BIT2_TO_CHAR_LUT[b & 3u];
}

inline uint64_t bswap64_portable(uint64_t v) noexcept {
#if defined(_MSC_VER)
    return _byteswap_uint64(v);
#elif defined(__GNUC__) || defined(__clang__)
    return __builtin_bswap64(v);
#else
    v = ((v & 0x00FF00FF00FF00FFULL) << 8) | ((v & 0xFF00FF00FF00FF00ULL) >> 8);
    v = ((v & 0x0000FFFF0000FFFFULL) << 16) | ((v & 0xFFFF0000FFFF0000ULL) >> 16);
    return (v << 32) | (v >> 32);
#endif
}

// Reverse order of 2-bit pairs in a 64-bit word (branchless)
inline uint64_t bit_reverse_2bit_64(uint64_t val) noexcept {
    val = ((val >> 2) & 0x3333333333333333ULL) | ((val & 0x3333333333333333ULL) << 2);
    val = ((val >> 4) & 0x0F0F0F0F0F0F0F0FULL) | ((val & 0x0F0F0F0F0F0F0F0FULL) << 4);
    return bswap64_portable(val);
}

inline uint64_t mask_64(int k) noexcept {
    if (k <= 0) return 0ULL;
    if (k >= 32) return ~0ULL;
    return (1ULL << (2 * k)) - 1ULL;
}

inline uint64_t reverse_complement_64(uint64_t val, int k) noexcept {
    if (k <= 0) return 0ULL;
    uint64_t rev = bit_reverse_2bit_64(val);
    int shift = 64 - 2 * k;
    if (shift > 0) rev >>= shift;
    return (~rev) & mask_64(k);
}

// SplitMix64 high-avalanche hash
inline uint64_t splitmix64(uint64_t x) noexcept {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

// Portable 128-bit k-mer type (little-endian: w[0] low, w[1] high), supports k <= 64
struct uint128_kmer {
    uint64_t lo = 0;
    uint64_t hi = 0;

    constexpr uint128_kmer() noexcept = default;
    constexpr uint128_kmer(uint64_t l) noexcept : lo(l), hi(0) {}
    constexpr uint128_kmer(uint64_t l, uint64_t h) noexcept : lo(l), hi(h) {}

    constexpr bool operator==(const uint128_kmer& o) const noexcept {
        return lo == o.lo && hi == o.hi;
    }
    constexpr bool operator!=(const uint128_kmer& o) const noexcept {
        return lo != o.lo || hi != o.hi;
    }
    constexpr bool operator<(const uint128_kmer& o) const noexcept {
        return (hi != o.hi) ? (hi < o.hi) : (lo < o.lo);
    }
    constexpr uint8_t low_base() const noexcept {
        return static_cast<uint8_t>(lo & 3ULL);
    }
};

// Portable 192-bit k-mer type (little-endian: w[0] lowest, w[2] highest), supports k <= 96
struct uint192_kmer {
    uint64_t w[3] = {0, 0, 0};

    constexpr uint192_kmer() noexcept = default;
    constexpr uint192_kmer(uint64_t w0) noexcept : w{w0, 0, 0} {}
    constexpr uint192_kmer(uint64_t w0, uint64_t w1, uint64_t w2) noexcept
        : w{w0, w1, w2} {}

    constexpr bool operator==(const uint192_kmer& o) const noexcept {
        return w[0] == o.w[0] && w[1] == o.w[1] && w[2] == o.w[2];
    }
    constexpr bool operator!=(const uint192_kmer& o) const noexcept {
        return !(*this == o);
    }
    constexpr bool operator<(const uint192_kmer& o) const noexcept {
        if (w[2] != o.w[2]) return w[2] < o.w[2];
        if (w[1] != o.w[1]) return w[1] < o.w[1];
        return w[0] < o.w[0];
    }
    constexpr uint8_t low_base() const noexcept {
        return static_cast<uint8_t>(w[0] & 3ULL);
    }
};
static_assert(sizeof(uint192_kmer) == 24, "uint192_kmer must be 24 bytes");

// Portable 256-bit k-mer type (little-endian: w[0] lowest, w[3] highest), supports k <= 128
struct uint256_kmer {
    uint64_t w[4] = {0, 0, 0, 0};

    constexpr uint256_kmer() noexcept = default;
    constexpr uint256_kmer(uint64_t w0) noexcept : w{w0, 0, 0, 0} {}
    constexpr uint256_kmer(uint64_t w0, uint64_t w1, uint64_t w2, uint64_t w3) noexcept
        : w{w0, w1, w2, w3} {}

    constexpr bool operator==(const uint256_kmer& o) const noexcept {
        return w[0] == o.w[0] && w[1] == o.w[1] && w[2] == o.w[2] && w[3] == o.w[3];
    }
    constexpr bool operator!=(const uint256_kmer& o) const noexcept {
        return !(*this == o);
    }
    constexpr bool operator<(const uint256_kmer& o) const noexcept {
        for (int i = 3; i >= 0; --i) {
            if (w[i] != o.w[i]) return w[i] < o.w[i];
        }
        return false;
    }
    constexpr uint8_t low_base() const noexcept {
        return static_cast<uint8_t>(w[0] & 3ULL);
    }
};

// Portable 512-bit k-mer type (little-endian: w[0] lowest, w[7] highest), supports k <= 256
struct uint512_kmer {
    std::array<uint64_t, 8> w{};

    constexpr uint512_kmer() noexcept = default;
    constexpr uint512_kmer(uint64_t w0) noexcept : w{w0, 0, 0, 0, 0, 0, 0, 0} {}
    constexpr uint512_kmer(const std::array<uint64_t, 8>& words) noexcept : w(words) {}

    constexpr bool operator==(const uint512_kmer& o) const noexcept {
        for (size_t i = 0; i < 8; ++i) {
            if (w[i] != o.w[i]) return false;
        }
        return true;
    }
    constexpr bool operator!=(const uint512_kmer& o) const noexcept {
        return !(*this == o);
    }
    constexpr bool operator<(const uint512_kmer& o) const noexcept {
        for (int i = 7; i >= 0; --i) {
            if (w[static_cast<size_t>(i)] != o.w[static_cast<size_t>(i)]) {
                return w[static_cast<size_t>(i)] < o.w[static_cast<size_t>(i)];
            }
        }
        return false;
    }
    constexpr uint8_t low_base() const noexcept {
        return static_cast<uint8_t>(w[0] & 3ULL);
    }
};

// Multi-word helper operations (shift right by even bit counts, no UB)
inline uint128_kmer mask_128(int k) noexcept {
    if (k <= 0) return {0, 0};
    int bits = 2 * k;
    if (bits <= 64) {
        uint64_t lo_m = (bits == 64) ? ~0ULL : ((1ULL << bits) - 1ULL);
        return {lo_m, 0ULL};
    }
    int hi_bits = bits - 64;
    uint64_t hi_m = (hi_bits >= 64) ? ~0ULL : ((1ULL << hi_bits) - 1ULL);
    return {~0ULL, hi_m};
}

inline uint128_kmer shr_128(const uint128_kmer& v, int shift) noexcept {
    if (shift <= 0) return v;
    if (shift >= 128) return {0, 0};
    if (shift >= 64) return {v.hi >> (shift - 64), 0ULL};
    return {(v.lo >> shift) | (v.hi << (64 - shift)), v.hi >> shift};
}

inline uint128_kmer reverse_complement_128(const uint128_kmer& val, int k) noexcept {
    if (k <= 0) return {0, 0};
    uint128_kmer rev{bit_reverse_2bit_64(val.hi), bit_reverse_2bit_64(val.lo)};
    rev = shr_128(rev, 128 - 2 * k);
    uint128_kmer m = mask_128(k);
    return {(~rev.lo) & m.lo, (~rev.hi) & m.hi};
}

inline uint192_kmer mask_192(int k) noexcept {
    uint192_kmer m;
    int bits = 2 * k;
    for (int i = 0; i < 3; ++i) {
        if (bits <= 0) {
            m.w[i] = 0ULL;
        } else if (bits >= 64) {
            m.w[i] = ~0ULL;
            bits -= 64;
        } else {
            m.w[i] = (1ULL << bits) - 1ULL;
            bits = 0;
        }
    }
    return m;
}

inline uint192_kmer shr_192(const uint192_kmer& v, int shift) noexcept {
    uint192_kmer r;
    if (shift <= 0) return v;
    if (shift >= 192) return r;
    const int word_shift = shift >> 6;
    const int bit_shift = shift & 63;
    for (int i = 0; i < 3; ++i) {
        const int src = i + word_shift;
        if (src < 3) {
            uint64_t val = v.w[src] >> bit_shift;
            if (bit_shift > 0 && src + 1 < 3) {
                val |= (v.w[src + 1] << (64 - bit_shift));
            }
            r.w[i] = val;
        }
    }
    return r;
}

inline uint192_kmer reverse_complement_192(const uint192_kmer& val, int k) noexcept {
    if (k <= 0) return uint192_kmer{};
    uint192_kmer rev{
        bit_reverse_2bit_64(val.w[2]),
        bit_reverse_2bit_64(val.w[1]),
        bit_reverse_2bit_64(val.w[0])
    };
    rev = shr_192(rev, 192 - 2 * k);
    const uint192_kmer m = mask_192(k);
    rev.w[0] = (~rev.w[0]) & m.w[0];
    rev.w[1] = (~rev.w[1]) & m.w[1];
    rev.w[2] = (~rev.w[2]) & m.w[2];
    return rev;
}

inline uint256_kmer mask_256(int k) noexcept {
    uint256_kmer m;
    int bits = 2 * k;
    for (int i = 0; i < 4; ++i) {
        if (bits <= 0) {
            m.w[i] = 0ULL;
        } else if (bits >= 64) {
            m.w[i] = ~0ULL;
            bits -= 64;
        } else {
            m.w[i] = (1ULL << bits) - 1ULL;
            bits = 0;
        }
    }
    return m;
}

inline uint256_kmer shr_256(const uint256_kmer& v, int shift) noexcept {
    uint256_kmer r;
    if (shift <= 0) return v;
    if (shift >= 256) return r;
    int word_shift = shift >> 6;
    int bit_shift = shift & 63;
    for (int i = 0; i < 4; ++i) {
        int src = i + word_shift;
        if (src < 4) {
            uint64_t val = v.w[src] >> bit_shift;
            if (bit_shift > 0 && src + 1 < 4) {
                val |= (v.w[src + 1] << (64 - bit_shift));
            }
            r.w[i] = val;
        }
    }
    return r;
}

inline uint256_kmer reverse_complement_256(const uint256_kmer& val, int k) noexcept {
    if (k <= 0) return uint256_kmer{};
    uint256_kmer rev{
        bit_reverse_2bit_64(val.w[3]),
        bit_reverse_2bit_64(val.w[2]),
        bit_reverse_2bit_64(val.w[1]),
        bit_reverse_2bit_64(val.w[0])
    };
    rev = shr_256(rev, 256 - 2 * k);
    uint256_kmer m = mask_256(k);
    for (int i = 0; i < 4; ++i) {
        rev.w[i] = (~rev.w[i]) & m.w[i];
    }
    return rev;
}

inline uint512_kmer mask_512(int k) noexcept {
    uint512_kmer m;
    int bits = 2 * k;
    for (size_t i = 0; i < 8; ++i) {
        if (bits <= 0) {
            m.w[i] = 0ULL;
        } else if (bits >= 64) {
            m.w[i] = ~0ULL;
            bits -= 64;
        } else {
            m.w[i] = (1ULL << bits) - 1ULL;
            bits = 0;
        }
    }
    return m;
}

inline uint512_kmer shr_512(const uint512_kmer& v, int shift) noexcept {
    uint512_kmer r;
    if (shift <= 0) return v;
    if (shift >= 512) return r;
    const int word_shift = shift >> 6;
    const int bit_shift = shift & 63;
    for (int i = 0; i < 8; ++i) {
        const int src = i + word_shift;
        if (src < 8) {
            uint64_t val = v.w[static_cast<size_t>(src)] >> bit_shift;
            if (bit_shift > 0 && src + 1 < 8) {
                val |= (v.w[static_cast<size_t>(src + 1)] << (64 - bit_shift));
            }
            r.w[static_cast<size_t>(i)] = val;
        }
    }
    return r;
}

inline uint512_kmer reverse_complement_512(const uint512_kmer& km, int k) noexcept {
    if (k <= 0) return uint512_kmer{};
    uint512_kmer rev;
    for (size_t i = 0; i < 8; ++i) {
        rev.w[i] = bit_reverse_2bit_64(km.w[7 - i]);
    }
    rev = shr_512(rev, 512 - 2 * k);
    const uint512_kmer m = mask_512(k);
    for (size_t i = 0; i < 8; ++i) {
        rev.w[i] = (~rev.w[i]) & m.w[i];
    }
    return rev;
}

// Hashers
template <typename KeyType>
struct KmerHasher;

template <>
struct KmerHasher<uint64_t> {
    inline uint64_t operator()(uint64_t k) const noexcept {
        return splitmix64(k);
    }
};

template <>
struct KmerHasher<uint128_kmer> {
    inline uint64_t operator()(const uint128_kmer& k) const noexcept {
        return splitmix64(k.lo ^ (k.hi * 0x517cc1b727220a95ULL + 0x9e3779b97f4a7c15ULL));
    }
};

template <>
struct KmerHasher<uint192_kmer> {
    inline uint64_t operator()(const uint192_kmer& k) const noexcept {
        // Single splitmix64 finalizer after per-word odd-multiplier folding
        const uint64_t folded = k.w[0]
            ^ (k.w[1] * 0x517cc1b727220a95ULL + 0x9e3779b97f4a7c15ULL)
            ^ (k.w[2] * 0x94d049bb133111ebULL + 0x2545f4914f6cdd1dULL);
        return splitmix64(folded);
    }
};

template <>
struct KmerHasher<uint256_kmer> {
    inline uint64_t operator()(const uint256_kmer& k) const noexcept {
        uint64_t h = splitmix64(k.w[0] ^ (k.w[1] * 0x517cc1b727220a95ULL));
        h ^= splitmix64(k.w[2] ^ (k.w[3] * 0x94d049bb133111ebULL)) + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
        return h;
    }
};

template <>
struct KmerHasher<uint512_kmer> {
    inline uint64_t operator()(const uint512_kmer& k) const noexcept {
        uint64_t h = splitmix64(k.w[0] ^ (k.w[1] * 0x517cc1b727220a95ULL));
        h ^= splitmix64(k.w[2] ^ (k.w[3] * 0x94d049bb133111ebULL)) + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
        h ^= splitmix64(k.w[4] ^ (k.w[5] * 0xbf58476d1ce4e5b9ULL)) + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
        h ^= splitmix64(k.w[6] ^ (k.w[7] * 0x2545f4914f6cdd1dULL)) + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
        return h;
    }
};

// Unified KmerCodec<IntType>
template <typename IntType>
class KmerCodec;

template <>
class KmerCodec<uint64_t> {
public:
    static constexpr int MAX_K = 32;
    int k;
    uint64_t mask;
    uint64_t mask_k1;

    explicit KmerCodec(int k_len) : k(k_len), mask(mask_64(k_len)), mask_k1(mask_64(k_len - 1)) {
        if (k < 1 || k > MAX_K) throw std::invalid_argument("uint64_t k must be in [1, 32]");
    }

    inline uint64_t zero() const noexcept { return 0ULL; }

    inline uint64_t shift_left(uint64_t km, uint8_t next_base) const noexcept {
        return ((km << 2) & mask) | (next_base & 3ULL);
    }

    inline uint64_t shift_right(uint64_t km, uint8_t prev_base) const noexcept {
        return (km >> 2) | (static_cast<uint64_t>(prev_base & 3u) << (2 * (k - 1)));
    }

    inline void shift_left_pair(uint64_t& fwd, uint64_t& rc, uint8_t next_base) const noexcept {
        fwd = shift_left(fwd, next_base);
        rc = shift_right(rc, static_cast<uint8_t>((next_base & 3u) ^ 3u));
    }

    inline uint64_t prefix_k1(uint64_t km) const noexcept { return km >> 2; }
    inline uint64_t suffix_k1(uint64_t km) const noexcept { return km & mask_k1; }
    inline uint8_t first_base(uint64_t km) const noexcept {
        return static_cast<uint8_t>((km >> (2 * (k - 1))) & 3ULL);
    }
    inline uint8_t first_base_k1(uint64_t k1) const noexcept {
        if (k < 2) return 0u;
        return static_cast<uint8_t>((k1 >> (2 * (k - 2))) & 3ULL);
    }
    inline uint8_t last_base(uint64_t km) const noexcept {
        return static_cast<uint8_t>(km & 3ULL);
    }

    inline uint64_t rev_comp(uint64_t km) const noexcept {
        return reverse_complement_64(km, k);
    }

    inline uint64_t rev_comp_k1(uint64_t k1) const noexcept {
        return reverse_complement_64(k1, k - 1);
    }

    inline uint64_t canonical(uint64_t km) const noexcept {
        uint64_t rc = rev_comp(km);
        return (km < rc) ? km : rc;
    }

    inline uint64_t canonical_k1(uint64_t k1) const noexcept {
        uint64_t rc = rev_comp_k1(k1);
        return (k1 < rc) ? k1 : rc;
    }

    inline bool encode(std::string_view s, size_t start, uint64_t& out) const noexcept {
        if (start + static_cast<size_t>(k) > s.size()) return false;
        uint64_t v = 0ULL;
        for (int i = 0; i < k; ++i) {
            uint8_t b = char_to_2bit(s[start + i]);
            if (b == 0xFF) return false;
            v = (v << 2) | b;
        }
        out = v;
        return true;
    }

    std::string decode(uint64_t km) const {
        std::string s(static_cast<size_t>(k), 'A');
        for (int i = k - 1; i >= 0; --i) {
            s[static_cast<size_t>(i)] = bit2_to_char(static_cast<uint8_t>(km & 3ULL));
            km >>= 2;
        }
        return s;
    }
};

template <>
class KmerCodec<uint128_kmer> {
public:
    static constexpr int MAX_K = 64;
    int k;
    uint128_kmer mask;
    uint128_kmer mask_k1;

    explicit KmerCodec(int k_len) : k(k_len), mask(mask_128(k_len)), mask_k1(mask_128(k_len - 1)) {
        if (k < 1 || k > MAX_K) throw std::invalid_argument("uint128_kmer k must be in [1, 64]");
    }

    inline uint128_kmer zero() const noexcept { return {0ULL, 0ULL}; }

    inline uint128_kmer shift_left(const uint128_kmer& km, uint8_t next_base) const noexcept {
        uint64_t new_hi = ((km.hi << 2) | (km.lo >> 62)) & mask.hi;
        uint64_t new_lo = ((km.lo << 2) | (next_base & 3ULL)) & mask.lo;
        return {new_lo, new_hi};
    }

    inline uint128_kmer shift_right(const uint128_kmer& km, uint8_t prev_base) const noexcept {
        uint64_t new_lo = (km.lo >> 2) | (km.hi << 62);
        uint64_t new_hi = (km.hi >> 2);
        int p = 2 * (k - 1);
        if (p < 64) {
            new_lo |= (static_cast<uint64_t>(prev_base & 3u) << p);
        } else {
            new_hi |= (static_cast<uint64_t>(prev_base & 3u) << (p - 64));
        }
        return {new_lo & mask.lo, new_hi & mask.hi};
    }

    inline void shift_left_pair(uint128_kmer& fwd, uint128_kmer& rc, uint8_t next_base) const noexcept {
        fwd = shift_left(fwd, next_base);
        rc = shift_right(rc, static_cast<uint8_t>((next_base & 3u) ^ 3u));
    }

    inline uint128_kmer prefix_k1(const uint128_kmer& km) const noexcept {
        return {(km.lo >> 2) | (km.hi << 62), km.hi >> 2};
    }
    inline uint128_kmer suffix_k1(const uint128_kmer& km) const noexcept {
        return {km.lo & mask_k1.lo, km.hi & mask_k1.hi};
    }
    inline uint8_t first_base(const uint128_kmer& km) const noexcept {
        int p = 2 * (k - 1);
        if (p < 64) return static_cast<uint8_t>((km.lo >> p) & 3ULL);
        return static_cast<uint8_t>((km.hi >> (p - 64)) & 3ULL);
    }
    inline uint8_t first_base_k1(const uint128_kmer& k1) const noexcept {
        if (k < 2) return 0u;
        const int p = 2 * (k - 2);
        if (p < 64) return static_cast<uint8_t>((k1.lo >> p) & 3ULL);
        return static_cast<uint8_t>((k1.hi >> (p - 64)) & 3ULL);
    }
    inline uint8_t last_base(const uint128_kmer& km) const noexcept {
        return km.low_base();
    }

    inline uint128_kmer rev_comp(const uint128_kmer& km) const noexcept {
        return reverse_complement_128(km, k);
    }

    inline uint128_kmer rev_comp_k1(const uint128_kmer& k1) const noexcept {
        return reverse_complement_128(k1, k - 1);
    }

    inline uint128_kmer canonical(const uint128_kmer& km) const noexcept {
        uint128_kmer rc = rev_comp(km);
        return (km < rc) ? km : rc;
    }

    inline uint128_kmer canonical_k1(const uint128_kmer& k1) const noexcept {
        uint128_kmer rc = rev_comp_k1(k1);
        return (k1 < rc) ? k1 : rc;
    }

    inline bool encode(std::string_view s, size_t start, uint128_kmer& out) const noexcept {
        if (start + static_cast<size_t>(k) > s.size()) return false;
        uint128_kmer v{0ULL, 0ULL};
        for (int i = 0; i < k; ++i) {
            uint8_t b = char_to_2bit(s[start + i]);
            if (b == 0xFF) return false;
            v = shift_left(v, b);
        }
        out = v;
        return true;
    }

    std::string decode(uint128_kmer km) const {
        std::string s(static_cast<size_t>(k), 'A');
        for (int i = k - 1; i >= 0; --i) {
            s[static_cast<size_t>(i)] = bit2_to_char(km.low_base());
            km.lo = (km.lo >> 2) | (km.hi << 62);
            km.hi >>= 2;
        }
        return s;
    }
};

template <>
class KmerCodec<uint192_kmer> {
public:
    static constexpr int MAX_K = 96;
    int k;
    uint192_kmer mask;
    uint192_kmer mask_k1;
    int top_bit_shift = 0;
    std::array<uint64_t, 3> top_sel{};

    explicit KmerCodec(int k_len) : k(k_len), mask(mask_192(k_len)), mask_k1(mask_192(k_len - 1)) {
        if (k < 1 || k > MAX_K) throw std::invalid_argument("uint192_kmer k must be in [1, 96]");
        const int p = 2 * (k - 1);
        top_bit_shift = p & 63;
        top_sel[static_cast<size_t>(p >> 6)] = ~0ULL;
    }

    inline uint192_kmer zero() const noexcept { return uint192_kmer{}; }

    inline uint192_kmer shift_left(const uint192_kmer& km, uint8_t next_base) const noexcept {
        uint192_kmer r;
        r.w[2] = ((km.w[2] << 2) | (km.w[1] >> 62)) & mask.w[2];
        r.w[1] = ((km.w[1] << 2) | (km.w[0] >> 62)) & mask.w[1];
        r.w[0] = ((km.w[0] << 2) | (next_base & 3ULL)) & mask.w[0];
        return r;
    }

    inline uint192_kmer shift_right(const uint192_kmer& km, uint8_t prev_base) const noexcept {
        const uint64_t ins = static_cast<uint64_t>(prev_base & 3u) << top_bit_shift;
        uint192_kmer r;
        r.w[0] = (((km.w[0] >> 2) | (km.w[1] << 62)) | (ins & top_sel[0])) & mask.w[0];
        r.w[1] = (((km.w[1] >> 2) | (km.w[2] << 62)) | (ins & top_sel[1])) & mask.w[1];
        r.w[2] = ((km.w[2] >> 2) | (ins & top_sel[2])) & mask.w[2];
        return r;
    }

    inline void shift_left_pair(uint192_kmer& fwd, uint192_kmer& rc, uint8_t next_base) const noexcept {
        fwd = shift_left(fwd, next_base);
        rc = shift_right(rc, static_cast<uint8_t>((next_base & 3u) ^ 3u));
    }

    inline uint192_kmer prefix_k1(const uint192_kmer& km) const noexcept {
        return {
            (km.w[0] >> 2) | (km.w[1] << 62),
            (km.w[1] >> 2) | (km.w[2] << 62),
            (km.w[2] >> 2)
        };
    }

    inline uint192_kmer suffix_k1(const uint192_kmer& km) const noexcept {
        return {
            km.w[0] & mask_k1.w[0],
            km.w[1] & mask_k1.w[1],
            km.w[2] & mask_k1.w[2]
        };
    }

    inline uint8_t first_base(const uint192_kmer& km) const noexcept {
        const int p = 2 * (k - 1);
        const int wi = p >> 6;
        const int bs = p & 63;
        const uint64_t word = (wi == 0) ? km.w[0] : ((wi == 1) ? km.w[1] : km.w[2]);
        return static_cast<uint8_t>((word >> bs) & 3ULL);
    }

    inline uint8_t first_base_k1(const uint192_kmer& k1) const noexcept {
        if (k < 2) return 0u;
        const int p = 2 * (k - 2);
        const int wi = p >> 6;
        const int bs = p & 63;
        const uint64_t word = (wi == 0) ? k1.w[0] : ((wi == 1) ? k1.w[1] : k1.w[2]);
        return static_cast<uint8_t>((word >> bs) & 3ULL);
    }

    inline uint8_t last_base(const uint192_kmer& km) const noexcept {
        return km.low_base();
    }

    inline uint192_kmer rev_comp(const uint192_kmer& km) const noexcept {
        return reverse_complement_192(km, k);
    }

    inline uint192_kmer rev_comp_k1(const uint192_kmer& k1) const noexcept {
        return reverse_complement_192(k1, k - 1);
    }

    inline uint192_kmer canonical(const uint192_kmer& km) const noexcept {
        const uint192_kmer rc = rev_comp(km);
        return (km < rc) ? km : rc;
    }

    inline uint192_kmer canonical_k1(const uint192_kmer& k1) const noexcept {
        const uint192_kmer rc = rev_comp_k1(k1);
        return (k1 < rc) ? k1 : rc;
    }

    inline bool encode(std::string_view s, size_t start, uint192_kmer& out) const noexcept {
        if (start + static_cast<size_t>(k) > s.size()) return false;
        uint192_kmer v;
        for (int i = 0; i < k; ++i) {
            const uint8_t b = char_to_2bit(s[start + static_cast<size_t>(i)]);
            if (b == 0xFF) return false;
            v = shift_left(v, b);
        }
        out = v;
        return true;
    }

    std::string decode(uint192_kmer km) const {
        std::string s(static_cast<size_t>(k), 'A');
        for (int i = k - 1; i >= 0; --i) {
            s[static_cast<size_t>(i)] = bit2_to_char(km.low_base());
            km.w[0] = (km.w[0] >> 2) | (km.w[1] << 62);
            km.w[1] = (km.w[1] >> 2) | (km.w[2] << 62);
            km.w[2] = (km.w[2] >> 2);
        }
        return s;
    }
};

template <>
class KmerCodec<uint256_kmer> {
public:
    static constexpr int MAX_K = 128;
    int k;
    uint256_kmer mask;
    uint256_kmer mask_k1;
    int top_bit_shift = 0;
    std::array<uint64_t, 4> top_sel{};

    explicit KmerCodec(int k_len) : k(k_len), mask(mask_256(k_len)), mask_k1(mask_256(k_len - 1)) {
        if (k < 1 || k > MAX_K) throw std::invalid_argument("uint256_kmer k must be in [1, 128]");
        const int p = 2 * (k - 1);
        top_bit_shift = p & 63;
        top_sel[static_cast<size_t>(p >> 6)] = ~0ULL;
    }

    inline uint256_kmer zero() const noexcept { return uint256_kmer{}; }

    inline uint256_kmer shift_left(const uint256_kmer& km, uint8_t next_base) const noexcept {
        uint256_kmer r;
        r.w[3] = ((km.w[3] << 2) | (km.w[2] >> 62)) & mask.w[3];
        r.w[2] = ((km.w[2] << 2) | (km.w[1] >> 62)) & mask.w[2];
        r.w[1] = ((km.w[1] << 2) | (km.w[0] >> 62)) & mask.w[1];
        r.w[0] = ((km.w[0] << 2) | (next_base & 3ULL)) & mask.w[0];
        return r;
    }

    inline uint256_kmer shift_right(const uint256_kmer& km, uint8_t prev_base) const noexcept {
        const uint64_t ins = static_cast<uint64_t>(prev_base & 3u) << top_bit_shift;
        uint256_kmer r;
        r.w[0] = (((km.w[0] >> 2) | (km.w[1] << 62)) | (ins & top_sel[0])) & mask.w[0];
        r.w[1] = (((km.w[1] >> 2) | (km.w[2] << 62)) | (ins & top_sel[1])) & mask.w[1];
        r.w[2] = (((km.w[2] >> 2) | (km.w[3] << 62)) | (ins & top_sel[2])) & mask.w[2];
        r.w[3] = ((km.w[3] >> 2) | (ins & top_sel[3])) & mask.w[3];
        return r;
    }

    inline void shift_left_pair(uint256_kmer& fwd, uint256_kmer& rc, uint8_t next_base) const noexcept {
        fwd = shift_left(fwd, next_base);
        rc = shift_right(rc, static_cast<uint8_t>((next_base & 3u) ^ 3u));
    }

    inline uint256_kmer prefix_k1(const uint256_kmer& km) const noexcept {
        return {
            (km.w[0] >> 2) | (km.w[1] << 62),
            (km.w[1] >> 2) | (km.w[2] << 62),
            (km.w[2] >> 2) | (km.w[3] << 62),
            (km.w[3] >> 2)
        };
    }

    inline uint256_kmer suffix_k1(const uint256_kmer& km) const noexcept {
        return {
            km.w[0] & mask_k1.w[0],
            km.w[1] & mask_k1.w[1],
            km.w[2] & mask_k1.w[2],
            km.w[3] & mask_k1.w[3]
        };
    }

    inline uint8_t first_base(const uint256_kmer& km) const noexcept {
        int p = 2 * (k - 1);
        return static_cast<uint8_t>((km.w[p >> 6] >> (p & 63)) & 3ULL);
    }

    inline uint8_t first_base_k1(const uint256_kmer& k1) const noexcept {
        if (k < 2) return 0u;
        const int p = 2 * (k - 2);
        return static_cast<uint8_t>((k1.w[p >> 6] >> (p & 63)) & 3ULL);
    }

    inline uint8_t last_base(const uint256_kmer& km) const noexcept {
        return km.low_base();
    }

    inline uint256_kmer rev_comp(const uint256_kmer& km) const noexcept {
        return reverse_complement_256(km, k);
    }

    inline uint256_kmer rev_comp_k1(const uint256_kmer& k1) const noexcept {
        return reverse_complement_256(k1, k - 1);
    }

    inline uint256_kmer canonical(const uint256_kmer& km) const noexcept {
        uint256_kmer rc = rev_comp(km);
        return (km < rc) ? km : rc;
    }

    inline uint256_kmer canonical_k1(const uint256_kmer& k1) const noexcept {
        uint256_kmer rc = rev_comp_k1(k1);
        return (k1 < rc) ? k1 : rc;
    }

    inline bool encode(std::string_view s, size_t start, uint256_kmer& out) const noexcept {
        if (start + static_cast<size_t>(k) > s.size()) return false;
        uint256_kmer v;
        for (int i = 0; i < k; ++i) {
            uint8_t b = char_to_2bit(s[start + i]);
            if (b == 0xFF) return false;
            v = shift_left(v, b);
        }
        out = v;
        return true;
    }

    std::string decode(uint256_kmer km) const {
        std::string s(static_cast<size_t>(k), 'A');
        for (int i = k - 1; i >= 0; --i) {
            s[static_cast<size_t>(i)] = bit2_to_char(km.low_base());
            km.w[0] = (km.w[0] >> 2) | (km.w[1] << 62);
            km.w[1] = (km.w[1] >> 2) | (km.w[2] << 62);
            km.w[2] = (km.w[2] >> 2) | (km.w[3] << 62);
            km.w[3] = (km.w[3] >> 2);
        }
        return s;
    }
};

template <>
class KmerCodec<uint512_kmer> {
public:
    static constexpr int MAX_K = 256;
    int k;
    uint512_kmer mask;
    uint512_kmer mask_k1;
    int top_bit_shift = 0;
    std::array<uint64_t, 8> top_sel{};

    explicit KmerCodec(int k_len) : k(k_len), mask(mask_512(k_len)), mask_k1(mask_512(k_len - 1)) {
        if (k < 1 || k > MAX_K) throw std::invalid_argument("uint512_kmer k must be in [1, 256]");
        const int p = 2 * (k - 1);
        top_bit_shift = p & 63;
        top_sel[static_cast<size_t>(p >> 6)] = ~0ULL;
    }

    inline uint512_kmer zero() const noexcept { return uint512_kmer{}; }

    inline uint512_kmer shift_left(const uint512_kmer& km, uint8_t next_base) const noexcept {
        uint512_kmer r;
        for (int i = 7; i > 0; --i) {
            const auto ui = static_cast<size_t>(i);
            r.w[ui] = ((km.w[ui] << 2) | (km.w[ui - 1] >> 62)) & mask.w[ui];
        }
        r.w[0] = ((km.w[0] << 2) | (next_base & 3ULL)) & mask.w[0];
        return r;
    }

    inline uint512_kmer shift_right(const uint512_kmer& km, uint8_t prev_base) const noexcept {
        const uint64_t ins = static_cast<uint64_t>(prev_base & 3u) << top_bit_shift;
        uint512_kmer r;
        r.w[0] = (((km.w[0] >> 2) | (km.w[1] << 62)) | (ins & top_sel[0])) & mask.w[0];
        r.w[1] = (((km.w[1] >> 2) | (km.w[2] << 62)) | (ins & top_sel[1])) & mask.w[1];
        r.w[2] = (((km.w[2] >> 2) | (km.w[3] << 62)) | (ins & top_sel[2])) & mask.w[2];
        r.w[3] = (((km.w[3] >> 2) | (km.w[4] << 62)) | (ins & top_sel[3])) & mask.w[3];
        r.w[4] = (((km.w[4] >> 2) | (km.w[5] << 62)) | (ins & top_sel[4])) & mask.w[4];
        r.w[5] = (((km.w[5] >> 2) | (km.w[6] << 62)) | (ins & top_sel[5])) & mask.w[5];
        r.w[6] = (((km.w[6] >> 2) | (km.w[7] << 62)) | (ins & top_sel[6])) & mask.w[6];
        r.w[7] = ((km.w[7] >> 2) | (ins & top_sel[7])) & mask.w[7];
        return r;
    }

    inline void shift_left_pair(uint512_kmer& fwd, uint512_kmer& rc, uint8_t next_base) const noexcept {
        fwd = shift_left(fwd, next_base);
        rc = shift_right(rc, static_cast<uint8_t>((next_base & 3u) ^ 3u));
    }

    inline uint512_kmer prefix_k1(const uint512_kmer& km) const noexcept {
        uint512_kmer r;
        for (size_t i = 0; i < 7; ++i) {
            r.w[i] = (km.w[i] >> 2) | (km.w[i + 1] << 62);
        }
        r.w[7] = (km.w[7] >> 2);
        return r;
    }

    inline uint512_kmer suffix_k1(const uint512_kmer& km) const noexcept {
        uint512_kmer r;
        for (size_t i = 0; i < 8; ++i) r.w[i] = km.w[i] & mask_k1.w[i];
        return r;
    }

    inline uint8_t first_base(const uint512_kmer& km) const noexcept {
        const int p = 2 * (k - 1);
        return static_cast<uint8_t>((km.w[static_cast<size_t>(p >> 6)] >> (p & 63)) & 3ULL);
    }

    inline uint8_t first_base_k1(const uint512_kmer& k1) const noexcept {
        if (k < 2) return 0u;
        const int p = 2 * (k - 2);
        return static_cast<uint8_t>((k1.w[static_cast<size_t>(p >> 6)] >> (p & 63)) & 3ULL);
    }

    inline uint8_t last_base(const uint512_kmer& km) const noexcept {
        return km.low_base();
    }

    inline uint512_kmer rev_comp(const uint512_kmer& km) const noexcept {
        return reverse_complement_512(km, k);
    }

    inline uint512_kmer rev_comp_k1(const uint512_kmer& k1) const noexcept {
        return reverse_complement_512(k1, k - 1);
    }

    inline uint512_kmer canonical(const uint512_kmer& km) const noexcept {
        const uint512_kmer rc = rev_comp(km);
        return (km < rc) ? km : rc;
    }

    inline uint512_kmer canonical_k1(const uint512_kmer& k1) const noexcept {
        const uint512_kmer rc = rev_comp_k1(k1);
        return (k1 < rc) ? k1 : rc;
    }

    inline bool encode(std::string_view s, size_t start, uint512_kmer& out) const noexcept {
        if (start + static_cast<size_t>(k) > s.size()) return false;
        uint512_kmer v;
        for (int i = 0; i < k; ++i) {
            const uint8_t b = char_to_2bit(s[start + static_cast<size_t>(i)]);
            if (b == 0xFF) return false;
            v = shift_left(v, b);
        }
        out = v;
        return true;
    }

    std::string decode(uint512_kmer km) const {
        std::string s(static_cast<size_t>(k), 'A');
        for (int i = k - 1; i >= 0; --i) {
            s[static_cast<size_t>(i)] = bit2_to_char(km.low_base());
            for (size_t j = 0; j < 7; ++j) {
                km.w[j] = (km.w[j] >> 2) | (km.w[j + 1] << 62);
            }
            km.w[7] >>= 2;
        }
        return s;
    }
};

// String reverse complement helper (preserves N/ambiguous)
inline std::string rev_comp_str(std::string_view s) {
    std::string out;
    out.resize(s.size());
    for (size_t i = 0; i < s.size(); ++i) {
        char c = s[s.size() - 1 - i];
        switch (c) {
            case 'A': case 'a': out[i] = 'T'; break;
            case 'T': case 't': out[i] = 'A'; break;
            case 'C': case 'c': out[i] = 'G'; break;
            case 'G': case 'g': out[i] = 'C'; break;
            default: out[i] = 'N'; break;
        }
    }
    return out;
}

inline double compute_gc_percent(std::string_view s) noexcept {
    if (s.empty()) return 0.0;
    size_t gc = 0, acgt = 0;
    for (char c : s) {
        uint8_t b = char_to_2bit(c);
        if (b != 0xFF) {
            acgt++;
            if (b == 1 || b == 2) gc++;
        }
    }
    return acgt == 0 ? 0.0 : (100.0 * static_cast<double>(gc) / static_cast<double>(acgt));
}

} // namespace ngcs_v2

#endif // NGCS_COMPACT_KMER_V2_HPP
