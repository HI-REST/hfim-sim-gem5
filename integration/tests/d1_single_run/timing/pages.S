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
    la s0,d0
    la s1,d1
    la s2,d2
    la s3,d3
    la s4,d4
    la s5,samedata
    li s6,4
    j fim_init
.org 0x100
fim_init:
    li a0,1
start_timer:
test:
    ld t0,0(s0)
    ld t1,0(s1)
    ld t2,0(s2)
    ld t3,0(s3)
    ld t4,0(s4)
    add t0,t0,t1
    add t0,t0,t2
    add t0,t0,t3
    add t0,t0,t4
    li t5,15
    bne t0,t5,failed
    ld t0,0(s5)
    ld t1,64(s5)
    ld t2,128(s5)
    ld t3,192(s5)
    ld t4,256(s5)
    add t0,t0,t1
    add t0,t0,t2
    add t0,t0,t3
    add t0,t0,t4
stop_timer:
    bne t0,t5,failed
    addi s6,s6,-1
    bnez s6,start_timer
check:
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
.global result
result:
    .dword 12345
    .org 0x1000
d0:
    .dword 1
    .org 0x2040
d1:
    .dword 2
    .org 0x3080
d2:
    .dword 3
    .org 0x40c0
d3:
    .dword 4
    .org 0x5100
d4:
    .dword 5
    .org 0x5a00
samedata:
    .balign 64
    .dword 1
    .balign 64
    .dword 2
    .balign 64
    .dword 3
    .balign 64
    .dword 4
    .balign 64
    .dword 5
