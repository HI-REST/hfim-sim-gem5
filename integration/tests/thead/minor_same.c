/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

#include <stdio.h>
#include <stdint.h>
static uint8_t buf[64] __attribute__((aligned(64)));
int main(void) {
    uint8_t *p = buf + 8; uint64_t old;
    __asm__ volatile("mv %1, %0\n\tth.sbia %0, (%0), 1, 0" : "+r"(p), "=&r"(old) :: "memory");
    printf("base=%p old=%#llx p_after=%p stored=%#x\n", (void*)(buf + 8), (unsigned long long)old, (void*)p, buf[8]);
    uint8_t *q = buf + 16; uint64_t o2;
    __asm__ volatile("mv %1, %0\n\tnop\n\tnop\n\tnop\n\tth.sbia %0, (%0), 1, 0" : "+r"(q), "=&r"(o2) :: "memory");
    printf("with nops: old=%#llx q_after=%p stored=%#x\n", (unsigned long long)o2, (void*)q, buf[16]);
    return 0;
}
