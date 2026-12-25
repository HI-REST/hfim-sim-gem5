/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/* The program of check_live.py. arr and other are one page each, so with a
 * 4 kB direct-mapped L1D line n of one evicts line n of the other. The fault
 * lands in hold(), which touches no data. */

#include <stdio.h>
#define WORDS 512
#define VICTIM 256              /* first word of line 32; holds 0x301 */

volatile unsigned long arr[WORDS] __attribute__((aligned(4096)));
volatile unsigned long other[WORDS] __attribute__((aligned(4096)));
#ifdef POOL
volatile unsigned long pool[POOL];
#endif

__attribute__((noinline)) void fim_init(void) { asm volatile(""); }
__attribute__((noinline)) void fim_exit(int c) { (void)c; asm volatile(""); }

static inline void hold(void)
{
    for (register long i = 0; i < 20000; i++)
        asm volatile("" : "+r"(i));
}

#ifndef POOL
static unsigned long evict(void)
{
    unsigned long s = 0;
    for (int i = 0; i < WORDS; i += 8)
        s += other[i];
    return s;
}
#endif

int main(void)
{
    unsigned long s = 0;
#ifdef POOL
    for (long i = 0; i < POOL; i++)
        pool[i] = ~0UL;
    fim_init();
    hold();
    for (long i = 0; i < POOL; i++)
        s += ~pool[i];
#else
#ifdef RESIDENT
    /* The state dump is written when the program ends: print now and end
     * right after fim_exit, so nothing evicts the line in between. */
    printf("sum 0\n");
    fflush(stdout);
#endif
    for (int i = 0; i < WORDS; i++)
        arr[i] = 3 * i + 1;
#ifdef CLEAN
    s += evict();               /* arr is written back ... */
    s += arr[VICTIM] & 0;       /* ... and its line comes back clean */
#endif
    fim_init();
    hold();
#ifdef READ_FIRST
    s += arr[VICTIM] & 0;
#endif
#ifdef STORE_NEAR
    arr[VICTIM + 1] = 3 * (VICTIM + 1) + 1;     /* same line, same value */
#endif
#ifndef RESIDENT
    s += evict();
    for (int i = 0; i < WORDS; i++)
        s += arr[i];
#endif
#endif
    fim_exit(0);
#ifdef RESIDENT
    asm volatile("li a0, 0\n li a7, 94\n ecall" ::: "a0", "a7");
#endif
    printf("sum %lu\n", s);
    return 0;
}
