#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
"""Generate thead_memtest.c: every XTheadMemIdx / XTheadMemPair instruction
over a grid of immediates and indices. Each case prints the loaded register
values, how far rs1 moved, and a checksum of the buffer, so two simulators
can be diffed line by line. A C model of the spec's Sail is computed next to
each case and a mismatch is flagged with MODEL_MISMATCH."""

IMM5 = [-16, -9, -1, 0, 1, 3, 15]
IMM2 = [0, 1, 2, 3]

LOAD_INC = {  # name: (C type, bytes)
    'lb': ('int8_t', 1), 'lbu': ('uint8_t', 1), 'lh': ('int16_t', 2),
    'lhu': ('uint16_t', 2), 'lw': ('int32_t', 4), 'lwu': ('uint32_t', 4),
    'ld': ('int64_t', 8),
}
STORE_INC = {'sb': ('uint8_t', 1), 'sh': ('uint16_t', 2),
             'sw': ('uint32_t', 4), 'sd': ('uint64_t', 8)}
LOAD_IDX = {'b': ('int8_t', 1), 'bu': ('uint8_t', 1), 'h': ('int16_t', 2),
            'hu': ('uint16_t', 2), 'w': ('int32_t', 4), 'wu': ('uint32_t', 4),
            'd': ('int64_t', 8)}
STORE_IDX = {'b': ('uint8_t', 1), 'h': ('uint16_t', 2), 'w': ('uint32_t', 4),
             'd': ('uint64_t', 8)}
# rs2 values for the indexed forms: small signed for lr/sr, garbage in the
# upper half for lur/sur (only rs2[31:0] counts, zero-extended).
IDX_S = [-5, -1, 0, 1, 2, 7]
IDX_U = [0, 1, 2, 7, 0xdeadbeef00000003, 0xffffffff00000005]

out = []
w = out.append
w('''#include <stdint.h>
#include <stdio.h>
#include <string.h>
static uint8_t buf[1024] __attribute__((aligned(64)));
static uint8_t ref[1024] __attribute__((aligned(64)));
static unsigned long fails;
static void fill(void) {
    uint32_t x = 0x12345678u;
    for (int i = 0; i < 1024; i++) { x = x * 1103515245u + 12345u; buf[i] = (uint8_t)(x >> 16); }
    memcpy(ref, buf, sizeof buf);
}
static uint64_t sum(const uint8_t *b) {
    uint64_t h = 1469598103934665603ull;
    for (int i = 0; i < 1024; i++) { h ^= b[i]; h *= 1099511628211ull; }
    return h;
}
#define BASE (buf + 512)
#define RBASE (ref + 512)
#define CHECK(c) do { if (!(c)) { fails++; printf("MODEL_MISMATCH %s:%d\\n", __func__, __LINE__); } } while (0)
''')

funcs = []

def fn(name, body):
    funcs.append(name)
    w('static void %s(void) {\n%s}\n' % (name, body))

# increment-after / increment-before loads
for op, (ct, sz) in LOAD_INC.items():
    for mode in ('ia', 'ib'):
        b = ''
        for i5 in IMM5:
            for i2 in IMM2:
                inc = i5 << i2
                b += ('  { fill(); uint8_t *p = BASE; uint64_t rd;\n'
                      '    __asm__ volatile("th.%s%s %%0, (%%1), %d, %d" : "=&r"(rd), "+r"(p) :: "memory");\n'
                      '    const uint8_t *a = RBASE%s; %s v; memcpy(&v, a, %d);\n'
                      '    CHECK(rd == (uint64_t)(int64_t)v); CHECK(p - BASE == %d);\n'
                      '    printf("th.%s%s %d %d rd=%%016llx d=%%ld\\n", (unsigned long long)rd, (long)(p - BASE)); }\n'
                      ) % (op, mode, i5, i2, '' if mode == 'ia' else ' + %d' % inc,
                           ct, sz, inc, op, mode, i5, i2)
        fn('t_%s%s' % (op, mode), b)

# increment stores
for op, (ct, sz) in STORE_INC.items():
    for mode in ('ia', 'ib'):
        b = ''
        for i5 in IMM5:
            for i2 in IMM2:
                inc = i5 << i2
                b += ('  { fill(); uint8_t *p = BASE; uint64_t v = 0x8877665544332211ull ^ %d;\n'
                      '    __asm__ volatile("th.%s%s %%1, (%%0), %d, %d" : "+r"(p) : "r"(v) : "memory");\n'
                      '    %s t = (%s)v; memcpy(RBASE%s, &t, %d);\n'
                      '    CHECK(memcmp(buf, ref, 1024) == 0); CHECK(p - BASE == %d);\n'
                      '    printf("th.%s%s %d %d sum=%%016llx d=%%ld\\n", (unsigned long long)sum(buf), (long)(p - BASE)); }\n'
                      ) % (i5 * 4 + i2, op, mode, i5, i2, ct, ct,
                           '' if mode == 'ia' else ' + %d' % inc, sz, inc,
                           op, mode, i5, i2)
        fn('t_%s%s' % (op, mode), b)
    # rd == rs1 is allowed for stores: the old rs1 is the data
    b = ('  { fill(); uint8_t *p = BASE; uint64_t old;\n'
         '    __asm__ volatile("mv %%1, %%0\\n\\tth.%sia %%0, (%%0), 1, 0" : "+r"(p), "=&r"(old) :: "memory");\n'
         '    %s t = (%s)old; memcpy(RBASE, &t, %d); CHECK(memcmp(buf, ref, 1024) == 0); CHECK(p - BASE == 1);\n'
         '    printf("th.%sia rd=rs1 sum=%%016llx d=%%ld\\n", (unsigned long long)(sum(buf) ^ (uint64_t)(uintptr_t)buf), (long)(p - BASE)); }\n'
         ) % (op, ct, ct, sz, op)
    fn('t_%sia_same' % op, b)

# indexed loads
for sfx, (ct, sz) in LOAD_IDX.items():
    for u in ('', 'u'):
        name = ('lur' if u else 'lr') + sfx
        b = ''
        for idx in (IDX_U if u else IDX_S):
            for i2 in IMM2:
                if u:
                    off = (idx & 0xffffffff) << i2
                else:
                    off = idx << i2
                b += ('  { fill(); uint8_t *p = BASE; uint64_t rd, ix = (uint64_t)%dll;\n'
                      '    __asm__ volatile("th.%s %%0, %%1, %%2, %d" : "=&r"(rd) : "r"(p), "r"(ix) : "memory");\n'
                      '    %s v; memcpy(&v, RBASE + %d, %d); CHECK(rd == (uint64_t)(int64_t)v);\n'
                      '    printf("th.%s %d %d rd=%%016llx\\n", (unsigned long long)rd); }\n'
                      ) % (idx if idx < (1 << 63) else idx - (1 << 64), name, i2,
                           ct, off, sz, name, idx if idx < (1 << 63) else idx - (1 << 64), i2)
        fn('t_%s' % name, b)

# indexed stores
for sfx, (ct, sz) in STORE_IDX.items():
    for u in ('', 'u'):
        name = ('sur' if u else 'sr') + sfx
        b = ''
        for idx in (IDX_U if u else IDX_S):
            for i2 in IMM2:
                off = ((idx & 0xffffffff) if u else idx) << i2
                sidx = idx if idx < (1 << 63) else idx - (1 << 64)
                b += ('  { fill(); uint8_t *p = BASE; uint64_t ix = (uint64_t)%dll, v = 0xf0e1d2c3b4a59687ull ^ %d;\n'
                      '    __asm__ volatile("th.%s %%0, %%1, %%2, %d" :: "r"(v), "r"(p), "r"(ix) : "memory");\n'
                      '    %s t = (%s)v; memcpy(RBASE + %d, &t, %d); CHECK(memcmp(buf, ref, 1024) == 0);\n'
                      '    printf("th.%s %d %d sum=%%016llx\\n", (unsigned long long)sum(buf)); }\n'
                      ) % (sidx, i2, name, i2, ct, ct, off, sz, name, sidx, i2)
        fn('t_%s' % name, b)

# pair loads / stores
PAIR_L = {'ldd': ('int64_t', 8, 4), 'lwd': ('int32_t', 4, 3),
          'lwud': ('uint32_t', 4, 3)}
for name, (ct, sz, sh) in PAIR_L.items():
    b = ''
    for i2 in IMM2:
        for start in (0, 8, -64):
            off = start + (i2 << sh)
            b += ('  { fill(); uint8_t *p = BASE + %d; uint64_t r1, r2;\n'
                  '    __asm__ volatile("th.%s %%0, %%1, (%%2), %d, %d" : "=&r"(r1), "=&r"(r2) : "r"(p) : "memory");\n'
                  '    %s v1, v2; memcpy(&v1, RBASE + %d, %d); memcpy(&v2, RBASE + %d, %d);\n'
                  '    CHECK(r1 == (uint64_t)(int64_t)v1); CHECK(r2 == (uint64_t)(int64_t)v2);\n'
                  '    printf("th.%s %d %d r1=%%016llx r2=%%016llx\\n", (unsigned long long)r1, (unsigned long long)r2); }\n'
                  ) % (start, name, i2, sh, ct, off, sz, off + sz, sz, name, start, i2)
    fn('t_%s' % name, b)
PAIR_S = {'sdd': ('uint64_t', 8, 4), 'swd': ('uint32_t', 4, 3)}
for name, (ct, sz, sh) in PAIR_S.items():
    b = ''
    for i2 in IMM2:
        for start in (0, 8, -64):
            off = start + (i2 << sh)
            b += ('  { fill(); uint8_t *p = BASE + %d; uint64_t v1 = 0x0123456789abcdefull ^ %d, v2 = 0xfedcba9876543210ull ^ %d;\n'
                  '    __asm__ volatile("th.%s %%0, %%1, (%%2), %d, %d" :: "r"(v1), "r"(v2), "r"(p) : "memory");\n'
                  '    %s t1 = (%s)v1, t2 = (%s)v2; memcpy(RBASE + %d, &t1, %d); memcpy(RBASE + %d, &t2, %d);\n'
                  '    CHECK(memcmp(buf, ref, 1024) == 0);\n'
                  '    printf("th.%s %d %d sum=%%016llx\\n", (unsigned long long)sum(buf)); }\n'
                  ) % (start, i2, start, name, i2, sh, ct, ct, ct, off, sz, off + sz, sz,
                       name, start, i2)
    fn('t_%s' % name, b)

w('int main(void) {\n')
for f in funcs:
    w('  %s();\n' % f)
w('  printf("cases done, model mismatches: %lu\\n", fails);\n  return fails != 0;\n}\n')
open('thead_memtest.c', 'w').write(''.join(out))
print(len(funcs), 'functions')
