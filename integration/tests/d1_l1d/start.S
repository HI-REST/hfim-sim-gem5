/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/* D1 bare-metal start: M-mode, stack, bss, main, then idle. */
    .section .text.start
    .global _start
_start:
    la sp, __stack_top
    la t0, __bss_start
    la t1, __bss_end
1:  bgeu t0, t1, 2f
    sd zero, 0(t0)
    addi t0, t0, 8
    j 1b
2:  call main
3:  j 3b
