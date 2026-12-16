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
    la s0, data
    li s1, 32
    li s2, 0
    li s3, 0
    li s4, 0
    li s5, 0
    li s6, 0
    li s7, 0
    ld t0, 0(s0)
    add t1, t0, zero
    j fim_init
.org 0x100
fim_init:
start_timer:
    addi s6,s6,1
test:
    add t0,s0,zero
    ld t1,8(t0)
    add s2,s2,t1
    ld a0,8(s0)
    ld a1,16(s0)
    mul a2,a1,a0
    add s3,s3,a2
    ld t2,0(s0)
    ld t3,16(t2)
    add s4,s4,t3
    xori s5,s5,1
    beqz s5,taken
    addi s7,s7,1
taken:
    addi s2,s2,1
    slli t0,s5,3
    add t0,s0,t0
    ld t1,24(t0)
    beqz t1,bhit
    addi s7,s7,1
bhit:
    addi s2,s2,2
    .option push
    .option rvc
    c.addi s2,1
    .option norvc
    bnez s5,half
    addi s7,s7,1
half:
    addi s2,s2,1
    .option rvc
    c.addi s2,1
    .option pop
    addi s1,s1,-1
    bnez s1,start_timer
check:
    li a0,1
    li t1,288 /* 32 * (3+1+2+1+1+1) */
    bne s2,t1,failed
    li t1,480
    bne s3,t1,failed
    li t1,160
    bne s4,t1,failed
    li t1,48
    bne s7,t1,failed
    li a0,0
    j stop_timer
failed:
    li a0,1
stop_timer:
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
    .dword data,3,5,0,1
result:
    .dword 12345
