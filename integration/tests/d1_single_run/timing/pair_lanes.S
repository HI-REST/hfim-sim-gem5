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
    /* Exercise every width, signedness and offset. */
test:
    .word 0xe2f5c70b  /* th.lwd x14,x15,(x11),1,3 */
    li t0,-2
    bne a4,t0,failed
    li t0,-3
    bne a5,t0,failed
    .word 0xe4f5d70b  /* th.swd x14,x15,(x11),2,3 */
    fence rw,rw
    .word 0xf515c80b  /* th.lwud x16,x17,(x11),2,3 */
    srli t0,a4,32
    addi t0,t0,-1
    bne a6,t0,failed
    addi t0,t0,-1
    bne a7,t0,failed
    .word 0xff15d80b  /* th.sdd x16,x17,(x11),3,4 */
    fence rw,rw
    .word 0xfef5c70b  /* th.ldd x14,x15,(x11),3,4 */
    bne a4,a6,failed
    bne a5,a7,failed
    /* Ignore x0 on either half without dropping a demand read. */
    .word 0xfee5c00b  /* th.ldd x0,x14,(x11),3,4 */
    bne a4,a7,failed
    .word 0xfe05c70b  /* th.ldd x14,x0,(x11),3,4 */
    bne a4,a6,failed
    /* A pair can straddle two lines at an element-aligned address. */
    addi a1,a1,56
    .word 0xf8f5c70b  /* th.ldd x14,x15,(x11),0,4 */
stop_timer:
check:
    bne a4,a7,failed
    li t0,9
    bne a5,t0,failed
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
    .dword 7
    .word -2,-3
    .balign 64
    .dword 9
result:
    .dword 12345
