// SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
// SPDX-License-Identifier: MIT

// Compile with -std=c++17 -Igem5/src. This covers the table, not the
// front end. The paired RTL and HFIM tests exercise the real redirects.
#include <cassert>
#include "cpu/minor/c906_btb.hh"

using gem5::minor::C906BTB;

int
main()
{
    C906BTB off(false);
    off.record(0x100, 0x200);
    assert(off.lookup(0x100) == C906BTB::Miss);

    C906BTB btb(true);
    assert(btb.lookup(0x40000100) == C906BTB::Miss);
    btb.record(0x40000100, 0x40000142);
    assert(btb.lookup(0x40000100) == 0x40000142);
    assert(btb.lookup(0x40000102) == C906BTB::Miss);
    // Resolve the high bits at lookup. Fetch2 must check this alias.
    assert(btb.lookup(0x40010100) == 0x40010142);
    btb.invalidate(0x40010100);
    assert(btb.lookup(0x40000100) == C906BTB::Miss);
    for (unsigned i = 0; i < 16; ++i)
        btb.record(0x100 + 4 * i, 0x400 + 2 * i);
    btb.record(0x110, 0x60a);
    assert(btb.lookup(0x110) == 0x60a);
    btb.record(0x140, 0x500);
    assert(btb.lookup(0x100) == C906BTB::Miss);
    assert(btb.lookup(0x104) == 0x402);
    btb.invalidate(0x118);
    btb.record(0x144, 0x544);
    assert(btb.lookup(0x144) == 0x544);
    assert(btb.lookup(0x118) == C906BTB::Miss);
    assert(btb.lookup(0x104) == 0x402);
}
