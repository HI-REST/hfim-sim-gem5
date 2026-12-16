// SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
// SPDX-License-Identifier: MIT

// Compile with -std=c++17 -Igem5/src. For end-to-end timing use pages.S.
#include <cassert>
#include "arch/riscv/c906_bare_dtlb.hh"

using gem5::RiscvISA::C906BareDTLB;

int
main()
{
    C906BareDTLB port;
    constexpr uint64_t page = 4096;
    constexpr uint64_t period = 992;
    // The port serves one access per edge including queued requests.
    assert(port.ready(0, 0, period) == 9 * period);
    assert(port.ready(page - 1, period, period) == 10 * period);
    assert(port.ready(page, 2 * period, period) == 20 * period);
    port.invalidate(123);
    assert(port.ready(page, 21 * period, period) == 21 * period);
    assert(port.ready(127, 22 * period, period) == 31 * period);

    port.flush();
    uint64_t tick = 32 * period;
    for (unsigned i = 0; i < 10; ++i) {
        assert(port.ready(i * page, tick, period) == tick + 9 * period);
        tick += 10 * period;
    }
    for (unsigned i = 0; i < 10; ++i) {
        assert(port.ready(i * page + 16, tick, period) == tick);
        tick += period;
    }
    // With ascending touches, the next cold page replaces slot zero.
    assert(port.ready(10 * page, tick, period) == tick + 9 * period);
    tick += 10 * period;
    assert(port.ready(0, tick, period) == tick + 9 * period);
    tick += 10 * period;
    assert(port.ready(page, tick, period) == tick);
}
