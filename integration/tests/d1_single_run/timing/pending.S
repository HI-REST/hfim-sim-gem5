/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
 * SPDX-License-Identifier: MIT
 */
/* Observe the final cold store at a committed PC without extra fence cycles. */
.option norvc
.option norelax
.text
.global _start, fim_init, fim_exit, test, start_timer, stop_timer, check
_start:
#ifdef RTL
    li t0,0x400000
    csrs 0x7c0,t0
    li t0,0x30013
    csrs 0x7c2,t0
    li t0,0x77
    csrw 0x7c1,t0
    li t0,0x104
    csrw 0x7c5,t0
#endif
    la s0,result
    li t0,12345
    j fim_init
.org 0x100
fim_init:
    addi a0,zero,0
start_timer:
    li s1,291
test:
    sd s1,64(s0)
    ld s2,64(s0)
    bne s1,s2,bad
check:
    li s3,3
    sh s3,2(s0)
    addi t0,t0,0
stop_timer:
    sd t0,0(s0)
fim_exit:
    bnez a0,bad
    ld t1,0(s0)
    bne t1,t0,bad
    li t0,0x444333222
1:  j 1b
bad:
    li t0,0x2382348720
2:  j 2b
.data
.balign 64
.global result
result:
    .dword 0
    .zero 120
