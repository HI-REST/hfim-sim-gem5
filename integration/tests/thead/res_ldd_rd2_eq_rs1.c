/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

#include <stdio.h>
#include <signal.h>
#include <stdlib.h>
static unsigned long long buf[8] = {1,2,3,4,5,6,7,8};
int main(void) {
    printf("start ldd_rd2_eq_rs1\n"); fflush(stdout);
    register unsigned long long *a0 __asm__("a0") = buf;
    __asm__ volatile(".word 0xf8a5460b" : "+r"(a0) :: "a1","a2","a3","memory");
    printf("EXECUTED ldd_rd2_eq_rs1 (not illegal)\n");
    return 0;
}
