/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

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
    la s0,data
    li s1,16
    li s2,3
    li s3,7
    li s4,1
    slli s4,s4,40
    li s6,0
    li s7,0
    j fim_init
.org 0x100
fim_init:
start_timer:
    /* The load and independent product write the same register. */
    ld t2,0(s0)
    mul t2,s2,s3
    add s6,s6,t2
    /* Both source positions of the hardwired zero register. */
    mul t0,zero,s4
    mul t1,s4,zero
    or s7,t0,t1
    mulh t0,zero,s2
    mulhu t1,s3,zero
    or s7,s7,t0
    or s7,s7,t1
    mulhsu t0,zero,s4
    mulw t1,s3,zero
    or s7,s7,t0
    or s7,s7,t1
    bnez s7,failed
    addi s1,s1,-1
    bnez s1,start_timer
stop_timer:
test:
check:
    li t0,336
    bne s6,t0,failed
    li a0,0
    j done
failed:
    li a0,1
done:
    addi t0,zero,0
fim_exit:
    bnez a0,bad
    li t0,0x444333222
1:  j 1b
bad:
    li t0,0x2382348720
2:  j 2b

.data
.balign 64
.global data, result
data:
    .dword 7
    .balign 64
    .dword 9
result:
    .dword 12345
