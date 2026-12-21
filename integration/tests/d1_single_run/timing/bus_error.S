/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/* A data access the bus answers with an error. Each case logs what the
 * trap handler saw, or that no trap came, and the log is compared with
 * the table at the end. The address belongs to the error slave of
 * smart_run (bus_error.v makes it answer SLVERR) and to no device or
 * memory of the D1 model. */

.option norvc
.option norelax
.text
.global _start, fim_init, fim_exit, test, start_timer, stop_timer, check
.global spin, both_pending

.macro log reg
    /* The tag makes every write a change of mscratch for the observer. */
    csrw mscratch,s10
    addi s10,s10,1
    csrw mscratch,\reg
    sd \reg,0(s7)
    addi s7,s7,8
.endm

.macro begin next
    la s6,\next
    li s1,0x55
    li s3,0x55
    li s8,0x55
    li s5,0
.endm

.macro tail
    .rept 12
    addi s5,s5,1
    .endr
    j notrap
.endm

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
    la s7,table
    la t0,trap
    csrw mtvec,t0
    li s2,0x1000000
    li s4,0x1234
    li s10,0xa5
    slli s10,s10,56
    li a0,1
    j fim_init
.org 0x100
fim_init:
start_timer:
    /* Warm the line of the table and of the good data. */
    ld t0,0(s0)
    ld t0,0(s7)
    j dependent

.balign 4
trap:
    csrr t0,mcause
    log t0
    csrr t0,mepc
    la t1,fim_init
    sub t0,t0,t1
    log t0
    csrr t0,mtval
    log t0
    log s1
    log s3
    log s8
    log s5
    csrw mepc,s6
    mret
notrap:
    li t0,-1
    log t0
    log s1
    log s3
    log s8
    log s5
    jr s6

/* The next instruction needs the value that was read. */
dependent:
    begin independent
test:
    ld s1,0(s2)
    addi s3,s1,1
    tail

/* An instruction that does not need the value retires first. */
independent:
    begin again
    ld s1,0(s2)
    addi s5,s5,1
    addi s3,s1,1
    tail

/* The failed line was not kept: the same line fails again. */
again:
    begin narrow
    ld s1,8(s2)
    addi s3,s1,1
    tail

/* A narrow load extends the all ones byte by its own rule. */
narrow:
    begin narrow_signed
    lbu s1,3(s2)
    addi s3,s1,1
    tail
narrow_signed:
    begin reserved
    lw s1,4(s2)
    addi s3,s1,1
    tail

/* A locked read reports the store cause. */
reserved:
    begin atomic
    lr.d s1,(s2)
    addi s3,s1,1
    tail
atomic:
    begin store
    amoadd.d s1,s4,(s2)
    addi s3,s1,1
    tail

/* The write response is not looked at. */
store:
    begin after_store
    sd s4,0(s2)
    tail
after_store:
    begin two
    ld s1,0(s2)
    addi s3,s1,1
    tail

/* A second error. Its trap is taken in the handler of the first one,
 * whose own log entry is therefore never written. */
two:
    begin quiet
    ld s1,0(s2)
    ld s8,128(s2)
    addi s3,s1,1
    tail
quiet:
    begin merged
    tail

/* The first instruction to retire needs the second value. */
merged:
    begin quiet_again
    ld s1,0(s2)
    ld s8,128(s2)
    addi s3,s8,1
    tail
quiet_again:
    begin faulting
    tail

/* The next instruction has its own exception. */
faulting:
    begin jump
    ld s1,0(s2)
    ecall
    tail

/* The next instruction changes the PC. */
jump:
    begin hit
    ld s1,0(s2)
    j 1f
    tail
1:  addi s3,s1,1
    tail

/* A load that hits retires behind the one that failed. */
hit:
    begin flush
    ld s1,0(s2)
    ld s3,0(s0)
    addi s8,s1,1
    tail

/* A CSR write flushes the pipeline, which waits for the response. */
flush:
    begin pair
    ld s1,0(s2)
    addi s5,s5,1
    csrw sscratch,s4
    tail

/* Both halves of a paired load fail, then both halves of a paired store. */
pair:
    begin pair_quiet
    .word 0xf989448b  /* th.ldd s1,s8,(s2),0,4 */
    addi s3,s1,1
    tail
pair_quiet:
    begin pair_store
    tail
pair_store:
    begin overwrite
    .word 0xf9495a0b  /* th.sdd s4,s4,(s2),0,4 */
    tail

/* An instruction that writes the register of the failed read waits for
 * the response as well. Another load does not. */
overwrite:
    begin overwrite_load
    ld s1,0(s2)
    addi s5,s5,1
    li s1,0x77
    tail
overwrite_load:
    begin postinc
    ld s1,0(s2)
    ld s1,0(s0)
    addi s5,s5,1
    addi s3,s1,1
    tail

/* The address register an incrementing load updates is not read data. */
postinc:
    begin two_late
    mv t2,s2
    .word 0x7883c48b  /* th.ldia s1,(t2),8,0 */
    addi s3,t2,1
    addi s5,s5,1
    addi s8,s1,1
    tail

/* Two errors, and instructions behind them that need neither value. */
two_late:
    begin two_late_quiet
    ld s1,0(s2)
    ld s8,128(s2)
    addi s5,s5,1
both_pending:
    addi s5,s5,1
    addi s3,s1,1
    tail
two_late_quiet:
    begin window
    tail

/* Nothing needs the value. How far the core gets depends on how long
 * the bus takes, so only the trap itself is checked. */
window:
    begin compare
    ld s1,0(s2)
1:  addi s5,s5,1
spin:
    j 1b

compare:
stop_timer:
check:
    li a0,1
    addi s7,s7,-56
    ld t0,0(s7)
    li t1,5
    bne t0,t1,done
    ld t0,16(s7)
    bne t0,s2,done
    ld t0,24(s7)
    not t0,t0
    bnez t0,done
    ld t0,48(s7)
    beqz t0,done
    la t0,table
    la t1,expect
    la t2,expect_end
    sub t3,s7,t0
    sub t4,t2,t1
    li a0,1
    bne t3,t4,done
1:  ld t3,0(t0)
    ld t4,0(t1)
    bne t3,t4,done
    addi t0,t0,8
    addi t1,t1,8
    bne t1,t2,1b
    li a0,0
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
.global data, result, table
data:
    .dword 7
result:
    .dword 12345
.balign 64
/* What OpenC906 logs. A trap: mcause, mepc from fim_init, mtval, then
 * s1, s3, s8 and s5. No trap: -1, then the same four registers. */
expect:
    .dword 5,0x144,0x1000000,-1,0,0x55,0 /* dependent */
    .dword 5,0x19c,0x1000000,-1,0,0x55,1 /* independent */
    .dword 5,0x1f0,0x1000008,-1,0,0x55,0 /* again */
    .dword 5,0x244,0x1000003,0xff,0x100,0x55,0 /* narrow */
    .dword 5,0x298,0x1000004,-1,0,0x55,0 /* narrow_signed */
    .dword 7,0x2ec,0x1000000,-1,0,0x55,0 /* reserved */
    .dword 7,0x340,0x1000000,-1,0,0x55,0 /* atomic */
    .dword -1,0x55,0x55,0x55,0xc /* store */
    .dword 5,0x3e4,0x1000000,-1,0,0x55,0 /* after_store */
    .dword 5,0x10,0x1000080,-1,0,-1,0 /* two */
    .dword -1,0x55,0x55,0x55,0xc /* quiet */
    .dword 5,0x4e0,0x1000000,-1,0,-1,0 /* merged */
    .dword -1,0x55,0x55,0x55,0xc /* quiet_again */
    .dword 5,0x57c,0x1000000,-1,0x55,0x55,0 /* faulting */
    .dword 5,0x60c,0x1000000,-1,0,0x55,0 /* jump */
    .dword 5,0x664,0x1000000,-1,7,0,0 /* hit */
    .dword 5,0x6bc,0x1000000,-1,0x55,0x55,1 /* flush */
    .dword 5,0x10,0x1000008,-1,0,-1,0 /* pair */
    .dword -1,0x55,0x55,0x55,0xc /* pair_quiet */
    .dword -1,0x55,0x55,0x55,0xc /* pair_store */
    .dword 5,0x804,0x1000000,0x77,0x55,0x55,1 /* overwrite */
    .dword 5,0x860,0x1000000,7,8,0x55,1 /* overwrite_load */
    .dword 5,0x8c0,0x1000000,-1,0x1000009,0,1 /* postinc */
    .dword 5,0x10,0x1000080,-1,0,-1,2 /* two_late */
    .dword -1,0x55,0x55,0x55,0xc /* two_late_quiet */
expect_end:
.balign 64
table:
    .fill 512,8,0
