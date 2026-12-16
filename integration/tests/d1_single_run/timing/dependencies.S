/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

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
    li s2,3
    li s3,7
    li s4,1
    slli s4,s4,40
    addi s4,s4,1
    li s5,-3
    li s6,0
    li s7,0
    li s8,0
    ld t0,0(s0)
    j fim_init
.org 0x100
fim_init:
    addi a0,zero,0
start_timer:
    ld t1,0(s0)
    mul t2,t1,s2
    add s6,s6,t2
    mul t2,s2,s3
    addi s7,s7,1
    add s6,s6,t2
    mul t2,s2,s3
    ld t0,0(s0)
    add s6,s6,t2
    mul t2,s2,s3
    mul t3,s2,s3
    add s6,s6,t2
    add s6,s6,t3
    mul t2,s2,s3
    bnez t2,test
    j failed
test:
    mul t2,s4,s2
    add s8,s8,t2
    mul t2,s2,s4
    add s8,s8,t2
    mul t2,s4,s4
    add s8,s8,t2
    mulw t2,s4,s4
    add s8,s8,t2
    mul t2,s5,s3
    add s6,s6,t2
    mulhu t2,s4,s2
    add s8,s8,t2
    mulhu t2,s4,s4
    add s8,s8,t2
    mul t2,s4,s2
    addi s7,s7,1
    addi s7,s7,1
    addi s7,s7,1
    add s8,s8,t2
    ld t0,8(s0)
    sd t0,16(s0)
    ld t1,16(s0)
    bne t0,t1,failed
    ld t2,24(s0)
    sd s2,32(t2)
    ld t3,32(s0)
    bne s2,t3,failed
    ld t0,8(s0)
    ld zero,0(s0)
    addi s7,s7,1
    fence rw,rw
    ld t1,0(s0)
    addi s1,s1,-1
    bnez s1,start_timer
stop_timer:
    addi t0,zero,0
check:
    li a0,1
    li t0,1008
    bne s6,t0,failed
    li t0,60
    bne s7,t0,failed
    li t0,145135535652996
    bne s8,t0,failed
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
    .dword 7,13,0,data,0
result:
    .dword 12345
