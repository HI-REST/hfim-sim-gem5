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
    la t0,failed
    csrw mtvec,t0
    li t0,0x6000
    csrs mstatus,t0
    .word 0xf0000053  /* fmv.w.x f0,zero */
    li s4,13
    li a0,1
    j fim_init
.org 0x100
fim_init:
start_timer:
    ld s1,0(s0)
test:
    .word 0xe0000553  /* fmv.x.w a0,f0 with FS enabled */
    ld s4,64(s0)
stop_timer:
check:
    bnez a0,failed
    li t0,9
    bne s4,t0,failed
    li t0,7
    bne s1,t0,failed
    j done
.org 0x180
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
