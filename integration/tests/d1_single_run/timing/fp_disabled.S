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
    li t0,0x6000
    csrc mstatus,t0
    la s0,data
    la t0,trap
    csrw mtvec,t0
    li s4,13
    li a0,1
    j fim_init
.org 0x100
fim_init:
start_timer:
    /* An older data miss keeps the illegal instruction in flight. */
    ld s1,0(s0)
test:
    .word 0x00000053  /* fadd.s f0,f0,f0,rne with FS=Off */
    /* This read is on the discarded path. It must not reach L1D. */
    ld s4,64(s0)
    j failed
.org 0x180
trap:
stop_timer:
    csrr t0,mcause
    li t1,2
    bne t0,t1,failed
    csrr t0,mepc
    la t1,test
    bne t0,t1,failed
check:
    li t0,13
    bne s4,t0,failed
    li t0,7
    bne s1,t0,failed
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
