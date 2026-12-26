// -*- coding: utf-8 -*-
#ifndef NGCS_CIRCULARIZER_SCAFFOLDER_HPP
#define NGCS_CIRCULARIZER_SCAFFOLDER_HPP

#include <cstdint>
#include <string>
#include <vector>

#include "compact_dbg_v2.hpp"
#include "read_path_index.hpp"

namespace ngcs_v2 {

size_t verify_and_close_circular_contigs(
    std::vector<Unitig>& unitigs,
    int k,
    const ReadPairPool* pool,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const InsertDist& ins
);

struct GapScaffoldReport {
    size_t joins = 0;
    size_t total_n_bases = 0;
    size_t contigs_before = 0;
    size_t scaffolds_after = 0;
};

GapScaffoldReport scaffold_contigs_with_pe_gaps(
    const std::vector<Unitig>& contigs,
    const ReadPairPool* pool,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const InsertDist& ins,
    const std::string& mode,
    std::vector<Unitig>& out_scaffolds
);

} // namespace ngcs_v2

#endif // NGCS_CIRCULARIZER_SCAFFOLDER_HPP
