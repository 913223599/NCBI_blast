// -*- coding: utf-8 -*-
#ifndef NGCS_HAPLOTYPE_BUBBLE_PHASER_HPP
#define NGCS_HAPLOTYPE_BUBBLE_PHASER_HPP

#include <cstdint>
#include <string>

#include "compact_dbg_v2.hpp"
#include "read_path_index.hpp"

namespace ngcs_v2 {

class HaplotypeBubblePhaser {
public:
    struct Site {
        OrientNode entry;
        OrientNode exit;
        OrientNode b[2];
        OrientNode b_exit[2]; // last internal node connecting directly into exit (equals b[i] for 1-node arms)
        double cov[2] = {0.0, 0.0};
        double pos_bp = 0.0; // approximate start coordinate along chain
        size_t span_bp = 0;  // average net interior length
    };

    struct LinkAcc {
        double w[2][2] = {{0.0, 0.0}, {0.0, 0.0}};
        uint32_t c[2][2] = {{0, 0}, {0, 0}};
        double same_w() const noexcept { return w[0][0] + w[1][1]; }
        double cross_w() const noexcept { return w[0][1] + w[1][0]; }
        uint32_t same_c() const noexcept { return c[0][0] + c[1][1]; }
        uint32_t cross_c() const noexcept { return c[0][1] + c[1][0]; }
    };


    static size_t phase_at_mid_tier(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode
    );

    static size_t phase_bubble_chains(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode,
        bool allow_cov_bridge = true
    );

    static size_t collapse_unphasable_meta_bubbles(
        BidirectedUnitigGraph& g,
        const std::string& strain_variants_gfa_path = "",
        double mean_read_len = 0.0
    );
};

} // namespace ngcs_v2

#endif // NGCS_HAPLOTYPE_BUBBLE_PHASER_HPP
