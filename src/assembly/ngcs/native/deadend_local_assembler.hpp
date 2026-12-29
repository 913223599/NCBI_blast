// -*- coding: utf-8 -*-
#ifndef NGCS_DEADEND_LOCAL_ASSEMBLER_HPP
#define NGCS_DEADEND_LOCAL_ASSEMBLER_HPP

#include <cstdint>
#include <string>
#include <vector>

#include "bidirected_graph_v2.hpp"
#include "read_path_index.hpp"

namespace ngcs_v2 {

class DeadEndLocalAssembler {
public:
    static inline uint64_t port_key(OrientNode n) noexcept {
        return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
    }

    static size_t bridge_dead_ends_by_spanning_reads(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const ReadPairPool* pool,
        const MergeReport* merged_pool,
        int threads,
        const std::string& mode = "isolate"
    );

    static size_t bridge_dead_ends_by_exact_overlap(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode = "isolate"
    );

    static size_t bridge_dead_ends_by_pe_phasing_consensus(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const ReadPairPool* pool,
        const MergeReport* merged_pool,
        int threads,
        const std::string& mode = "isolate"
    );

    static size_t bridge_dead_ends_by_local_read_graph(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const ReadPairPool* pool,
        const MergeReport* merged_pool,
        int threads,
        const std::string& mode = "isolate"
    );

    static size_t bridge_dead_ends(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const ReadPairPool* pool,
        int threads,
        const std::string& mode = "isolate"
    );

    static std::vector<std::string> extend_dead_ends_local_dbg(
        const BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const ReadPairPool* pool,
        size_t min_ext_len = 20u,
        const std::string& mode = "isolate",
        size_t max_dead_ends = 2048u
    );
};

} // namespace ngcs_v2

#endif // NGCS_DEADEND_LOCAL_ASSEMBLER_HPP
