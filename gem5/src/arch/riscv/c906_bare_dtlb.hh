// SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
// SPDX-License-Identifier: MIT

#ifndef __ARCH_RISCV_C906_BARE_DTLB_HH__
#define __ARCH_RISCV_C906_BARE_DTLB_HH__

#include <algorithm>
#include <array>
#include <cstdint>

namespace gem5
{
namespace RiscvISA
{

/**
 * Timing of the OpenC906 machine-mode data micro-TLB. A bare access
 * still looks up a page's physical attributes (aq_mmu_utlb, aq_mmu_ptw).
 * This table only schedules the response. It never supplies permissions
 * or overrides a translation result.
 */
class C906BareDTLB
{
    // aq_mmu_plru uses a pruned tree. Six pairs have a single leaf.
    static constexpr std::array<unsigned, 10> leaves =
        {0, 1, 3, 5, 7, 9, 11, 13, 14, 15};
    static constexpr uint64_t Empty = UINT64_MAX;
    std::array<uint64_t, 16> pages;
    std::array<bool, 16> victimRight{};
    uint64_t nextLookup = 0;

    unsigned
    victim() const
    {
        for (auto i : leaves) {
            if (pages[i] == Empty)
                return i;
        }
        unsigned node = 1;
        while (node < 16)
            node = 2 * node + victimRight[node];
        return node - 16;
    }

    void
    touch(unsigned leaf)
    {
        for (unsigned node = 16 + leaf; node > 1; node /= 2) {
            // P31 through P36 are wired high, even on a hit.
            if (node / 2 <= 8 || node / 2 == 15)
                victimRight[node / 2] = !(node & 1);
        }
    }

  public:
    C906BareDTLB() { flush(); }

    void
    flush()
    {
        pages.fill(Empty);
        victimRight.fill(false);
        for (unsigned node = 9; node < 15; ++node)
            victimRight[node] = true;
    }

    void
    invalidate(uint64_t addr)
    {
        for (auto i : leaves) {
            if (pages[i] == (addr >> 12))
                pages[i] = Empty;
        }
    }

    uint64_t
    ready(uint64_t addr, uint64_t now, uint64_t period)
    {
        // Model the serial AG port in request order. The first request
        // to a new 4 KiB page spends nine additional edges waiting for
        // PA valid in the machine-mode path. No DRAM walk is generated.
        uint64_t done = std::max(now, nextLookup);
        const uint64_t page = addr >> 12;
        auto found = std::find(pages.begin(), pages.end(), page);
        if (found == pages.end()) {
            const unsigned i = victim();
            pages[i] = page;
            touch(i);
            done += 9 * period;
        } else {
            touch(found - pages.begin());
        }
        nextLookup = done + period;
        return done;
    }
};

} // namespace RiscvISA
} // namespace gem5

#endif
