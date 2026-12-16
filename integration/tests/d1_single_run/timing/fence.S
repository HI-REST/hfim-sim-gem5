/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
 * SPDX-License-Identifier: MIT
 */
/* Directed scalar timing probes. The same payload is linked at both reset bases. */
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
    li s1,12
    li s2,0
    li s3,0
    li s4,0
    j fim_init
.org 0x100
fim_init:
    li a0,1
start_timer:
test:
    ld t0,0(s0)
    ld t1,128(s0)
    fence rw,rw
    addi s3,s3,1
    add s2,s2,t0
    add s2,s2,t1
    sd s2,256(s0)
    fence rw,rw
    addi s4,s4,1
    ld t2,256(s0)
    bne s2,t2,failed
    addi s0,s0,512
    addi s1,s1,-1
    bnez s1,start_timer
stop_timer:
    li t0,12
check:
    bne s3,t0,failed
    bne s4,t0,failed
    li t0,72
    bne s2,t0,failed
    li a0,0
failed:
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
data:
    .rept 768
    .dword 3
    .endr
.global result
result:
    .dword 12345
