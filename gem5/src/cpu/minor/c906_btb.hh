// SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
// SPDX-License-Identifier: MIT

#ifndef __CPU_MINOR_C906_BTB_HH__
#define __CPU_MINOR_C906_BTB_HH__

#include <array>
#include <cstdint>

namespace gem5
{
namespace minor
{

/**
 * OpenC906 aq_ifu_btb and aq_ifu_btb_entry. The IF lookup predicts
 * the word after the current fetch. A separate decoded prediction must
 * confirm this guess, including on an alias in another 64 KiB region.
 */
class C906BTB
{
    static constexpr uint64_t Mask = 0xffff;

    struct Entry
    {
        bool valid = false;
        uint16_t tag = 0;
        uint16_t target = 0;
    };

    std::array<Entry, 16> entries;
    unsigned next = 0;

    unsigned
    find(uint64_t pc) const
    {
        for (unsigned i = 0; i < entries.size(); ++i) {
            if (entries[i].valid && entries[i].tag == (pc & Mask))
                return i;
        }
        return entries.size();
    }

  public:
    static constexpr uint64_t Miss = UINT64_MAX;
    const bool enabled;

    explicit C906BTB(bool enabled_) : enabled(enabled_) {}

    uint64_t
    lookup(uint64_t pc) const
    {
        if (!enabled)
            return Miss;
        const unsigned i = find(pc);
        return i == entries.size() ? Miss :
            (pc & ~Mask) | entries[i].target;
    }

    void
    record(uint64_t word, uint64_t target)
    {
        if (!enabled)
            return;
        unsigned i = find(word);
        if (i == entries.size()) {
            i = next;
            next = (next + 1) % entries.size();
        }
        entries[i] = {true, uint16_t(word), uint16_t(target)};
    }

    void
    invalidate(uint64_t word)
    {
        const unsigned i = find(word);
        if (i != entries.size()) {
            entries[i].valid = false;
            next = i;
        }
    }
};

} // namespace minor
} // namespace gem5

#endif
