// -*- coding: utf-8 -*-
#ifndef NGCS_EXSPANDER_RESOLVER_HPP
#define NGCS_EXSPANDER_RESOLVER_HPP

#include <array>
#include <cstdint>
#include <string>

#include "compact_dbg_v2.hpp"
#include "read_path_index.hpp"

namespace ngcs_v2 {

class ExSpanderPathResolver {
public:
    static inline uint64_t pkey(OrientNode n) noexcept {
        return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
    }

    struct Sub3Key {
        uint64_t a = 0, b = 0, c = 0;
        bool operator==(const Sub3Key& o) const noexcept { return a == o.a && b == o.b && c == o.c; }
    };
    struct Sub3Hash {
        size_t operator()(const Sub3Key& x) const noexcept {
            return static_cast<size_t>(splitmix64(x.a ^ splitmix64(x.b ^ splitmix64(x.c + 0x9E3779B97F4A7C15ULL))));
        }
    };
    struct Sub3Hash64 {
        uint64_t operator()(const Sub3Key& x) const noexcept {
            return splitmix64(x.a ^ splitmix64(x.b ^ splitmix64(x.c + 0x9E3779B97F4A7C15ULL)));
        }
    };
    struct PeEdgeKey {
        uint64_t a = 0, b = 0;
        bool operator==(const PeEdgeKey& o) const noexcept { return a == o.a && b == o.b; }
    };
    struct PeEdgeKeyHash64 {
        uint64_t operator()(const PeEdgeKey& x) const noexcept {
            return splitmix64(x.a ^ splitmix64(x.b + 0x9E3779B97F4A7C15ULL));
        }
    };
    static constexpr size_t SUBN_MAX_LEN = 12u;
    struct SubNFullKey {
        std::array<uint64_t, SUBN_MAX_LEN> nodes{};
        uint8_t len = 0;
        bool operator==(const SubNFullKey& o) const noexcept {
            if (len != o.len) return false;
            for (uint8_t i = 0; i < len; ++i) {
                if (nodes[i] != o.nodes[i]) return false;
            }
            return true;
        }
    };
    struct SubNFullKeyHash64 {
        uint64_t operator()(const SubNFullKey& x) const noexcept {
            uint64_t h = splitmix64(static_cast<uint64_t>(x.len) + 0x9E3779B97F4A7C15ULL);
            for (uint8_t i = 0; i < x.len; ++i) {
                h = splitmix64(h ^ splitmix64(x.nodes[i] + static_cast<uint64_t>(i) * 0xBF58476D1CE4E5B9ULL));
            }
            return h;
        }
    };
    struct SubNEntry {
        std::array<uint64_t, SUBN_MAX_LEN - 3u> suf{};
        uint8_t slen = 0; // total_len - 3 (1..9)
        uint32_t cnt = 0;
    };
    struct PeEdgeStats {
        static constexpr int NB = 64; // adaptive bin width covers up to p99 + 4*sigma
        uint32_t total = 0;
        std::array<uint32_t, NB> hist{};
        inline void add(double d, int bw) noexcept {
            int eff_bw = std::max(1, bw);
            int b = std::clamp(static_cast<int>(d / static_cast<double>(eff_bw)), 0, NB - 1);
            hist[static_cast<size_t>(b)]++;
            total++;
        }
        inline void merge_from(const PeEdgeStats& o) noexcept {
            total += o.total;
            for (int i = 0; i < NB; ++i) hist[static_cast<size_t>(i)] += o.hist[static_cast<size_t>(i)];
        }
    };

    static RepeatReport resolve(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode,
        int threads
    );
};

} // namespace ngcs_v2

#endif // NGCS_EXSPANDER_RESOLVER_HPP
