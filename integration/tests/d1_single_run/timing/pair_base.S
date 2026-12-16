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
    la a1,data
    la t0,trap
    csrw mtvec,t0
    li s4,13
    li a0,1
    j fim_init
.org 0x100
fim_init:
start_timer:
    /* The first result replaces the base for the second half.
       Give both possible second addresses distinct valid values. */
    mv s0,a1
    addi s1,s0,64
    sd s1,0(s0)
    fence rw,rw
test:
    .word 0xf8f5c58b  /* th.ldd x11,x15,(x11),0,4 */
    bne a1,s1,failed
    li t0,25
    bne a5,t0,failed
    mv a1,s0
    .word 0xf8b5c70b  /* th.ldd x14,x11,(x11),0,4 */
    bne a4,s1,failed
    li t0,9
    bne a1,t0,failed
    mv a1,s0
    .word 0xf8b5c58b  /* th.ldd x11,x11,(x11),0,4 */
stop_timer:
check:
    li t0,25
    bne a1,t0,failed
    li a0,0
    j done
trap:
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
    .dword 7,9
    .balign 64
    .dword 19,25
result:
    .dword 12345
