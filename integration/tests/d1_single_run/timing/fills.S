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
    li s2,2
    li s3,0
    li s4,0
    li s5,0
    li s6,0
    li s7,0
    j fim_init
.org 0x100
fim_init:
    addi a0,zero,0
again:
    la s0,data
    li s1,12
start_timer:
    ld t0,0(s0)
    ld t1,128(s0)
    ld t2,64(s0)
    ld t3,320(s0)
    ld t4,192(s0)
    addi s6,s6,1
    addi s7,s7,1
    add s3,s3,t0
    add s4,s4,t1
    add s5,s5,t2
    add s3,s3,t3
    add s4,s4,t4
    ld a0,448(s0)
    ld a1,456(s0)
    add s5,s5,a0
    add s5,s5,a1
    ld a2,704(s0)
    beq a2,zero,failed
    addi s6,s6,1
    addi s0,s0,1536
    addi s1,s1,-1
    bnez s1,start_timer
stop_timer:
    addi s2,s2,-1
    bnez s2,again
test:
    li a0,1
    li t0,336
    bne s3,t0,failed
    bne s4,t0,failed
    li t0,504
    bne s5,t0,failed
    li t0,48
    bne s6,t0,failed
    li t0,24
    bne s7,t0,failed
check:
    li a0,0
    j skip
failed:
    li a0,1
skip:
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
.global result, data
data:
    .rept 2304
    .dword 7
    .endr
result:
    .dword 12345
