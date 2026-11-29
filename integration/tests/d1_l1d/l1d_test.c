/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/* L1D behaviour check for the C906 model (write-back, write-allocate,
 * 32 KB, 4-way, 64-byte lines: 128 sets, 8 KB per way).
 *
 * Case 1, clean line: A is read (clean in the L1D); a fault is injected
 * into A's line at mark_clean(); A reads back faulty; four other lines of
 * the same set are read, which evicts A; A reads back the original value.
 * The fault was in the cache only and never reached RAM.
 *
 * Case 2, dirty line: B[1] is written (write-allocate, line dirty); a
 * fault is injected into byte 0 of B's line at mark_dirty(); B[2] is
 * written after it; B is evicted; B[0] reads back faulty, B[1] and B[2]
 * hold the stores. The dirty writeback carried the fault and both stores
 * to RAM.
 *
 * Case 3: 10000 stores to one line; gem5's memory-controller write count
 * shows whether they reached RAM one by one or as one writeback.
 *
 * Lines printed: "A v0 r1 r2", "B b0 r3 r4 r5 r6", "DONE". */
#include <stdint.h>

#define WAY_BYTES 8192UL
#define UART0 0x02500000UL

/* 80 KB, 8 KB aligned: R[0] and R + k * 8 KB share a set. */
static volatile uint64_t R[10 * WAY_BYTES / 8] __attribute__((aligned(8192)));
#define A (R)
#define B (R + 8)   /* next line, next set */

static void putc_(char c)
{
    volatile uint32_t *u = (volatile uint32_t *)UART0;
    while (!(u[5] & 0x40)) {}
    u[0] = (uint32_t)c;
}
static void puts_(const char *s) { while (*s) putc_(*s++); }
static void puthex(uint64_t v)
{
    puts_("0x");
    for (int i = 60; i >= 0; i -= 4) putc_("0123456789abcdef"[(v >> i) & 15]);
}

/* With FIFO, the first four misses in a set evict the four lines it held.
 * Eight other lines of the set give at least five misses (at most three
 * of them can be resident next to p), so p is evicted. */
static void evict(volatile uint64_t *p)
{
    for (unsigned k = 1; k <= 8; ++k)
        (void)p[k * WAY_BYTES / 8];
}

/* Injection points: the fault is injected when the first instruction of
 * the mark commits. The loop keeps the next access well after it, also
 * on MinorCPU, which issues a load before older instructions commit. */
__attribute__((noinline)) void mark_clean(void)
{
    for (volatile int i = 0; i < 64; ++i) {}
}
__attribute__((noinline)) void mark_dirty(void)
{
    for (volatile int i = 0; i < 64; ++i) {}
}

static volatile uint64_t C[8] __attribute__((aligned(64)));

int main(void)
{
    for (unsigned i = 0; i < sizeof R / 8; ++i)
        R[i] = 0x0101010101010101ULL * (i & 0xff) + 0x1000;
    /* Write A's and B's lines back and drop them: RAM holds the values. */
    evict(A);
    evict(B);

    uint64_t v0 = A[0];
    mark_clean();
    uint64_t r1 = A[0];
    evict(A);
    uint64_t r2 = A[0];
    puts_("A "); puthex(v0); putc_(' '); puthex(r1); putc_(' '); puthex(r2); putc_('\n');

    uint64_t b0 = B[0];
    B[1] = 0x1111111111111111ULL;
    mark_dirty();
    B[2] = 0x2222222222222222ULL;
    uint64_t r3 = B[0];
    evict(B);
    uint64_t r4 = B[0], r5 = B[1], r6 = B[2];
    puts_("B "); puthex(b0); putc_(' '); puthex(r3); putc_(' '); puthex(r4);
    putc_(' '); puthex(r5); putc_(' '); puthex(r6); putc_('\n');

    for (unsigned i = 0; i < 10000; ++i) C[i & 7] = i;
    puts_("DONE\n");
    return 0;
}
