/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/* Runs the exact machine code of chk_memcmp and vot_memcpy taken from the
   CNA images (HLH_mmult_TMR.elf; COAST chk_memcmp is byte-identical) over
   sizes 0..96 plus large ones, every src/dst alignment 0..7, and a
   difference at several positions, and prints every result. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
__asm__(".section .text.cna,\"ax\",@progbits\n.balign 32\n.globl cna_memcmp\ncna_memcmp:\n.incbin \"hlh_chk_memcmp.bin\"\n"
        ".balign 32\n.globl cna_memcpy\ncna_memcpy:\n.incbin \"hlh_vot_memcpy.bin\"\n.text\n");
int cna_memcmp(const void *, const void *, size_t);
void *cna_memcpy(void *, const void *, size_t);
static uint8_t a[2048] __attribute__((aligned(64))), b[2048] __attribute__((aligned(64))), r[2048] __attribute__((aligned(64)));
static void fill(uint8_t *p, size_t n, uint32_t s) { for (size_t i = 0; i < n; i++) { s = s * 1103515245u + 12345u; p[i] = (uint8_t)(s >> 16); } }
static uint64_t h(const uint8_t *p, size_t n) { uint64_t x = 1469598103934665603ull; for (size_t i = 0; i < n; i++) { x ^= p[i]; x *= 1099511628211ull; } return x; }
int main(void) {
    static const size_t big[] = {127, 128, 129, 255, 256, 511, 1000, 1024};
    unsigned long bad = 0, n_cases = 0;
    for (int si = 0; si < 97 + 8; si++) {
        size_t n = si < 97 ? (size_t)si : big[si - 97];
        for (int oa = 0; oa < 8; oa++) for (int ob = 0; ob < 8; ob++) {
            /* memcmp: equal, then one byte differs (first, middle, last), incl. >= 0x80 */
            fill(a, sizeof a, 7 + si); memcpy(b, a, sizeof b);
            int e = cna_memcmp(a + oa, a + oa, n); /* same pointer */
            memcpy(b + ob, a + oa, n);
            int eq = cna_memcmp(a + oa, b + ob, n);
            if (eq != 0 || e != 0) bad++;
            printf("cmp n=%zu oa=%d ob=%d eq=%d", n, oa, ob, eq);
            if (n) { size_t pos[3] = {0, n / 2, n - 1};
                for (int k = 0; k < 3; k++) { uint8_t sv = b[ob + pos[k]]; b[ob + pos[k]] = (uint8_t)(sv ^ (k == 1 ? 0x80 : 0x01));
                    int c = cna_memcmp(a + oa, b + ob, n), ref = memcmp(a + oa, b + ob, n);
                    if ((c < 0) != (ref < 0) || (c > 0) != (ref > 0)) bad++;
                    printf(" d%d=%d", k, c); b[ob + pos[k]] = sv; } }
            printf("\n");
            /* memcpy into a poisoned buffer; hash the whole buffer (guards included) */
            fill(a, sizeof a, 99 + si); memset(r, 0xa5, sizeof r);
            void *ret = cna_memcpy(r + 16 + ob, a + oa, n);
            memset(b, 0xa5, sizeof b); memcpy(b + 16 + ob, a + oa, n);
            if (memcmp(r, b, sizeof r) != 0) bad++;
            printf("cpy n=%zu oa=%d ob=%d ret_ok=%d h=%016llx\n", n, oa, ob, ret == (void *)(r + 16 + ob), (unsigned long long)h(r, sizeof r));
            n_cases++;
        }
    }
    printf("cases=%lu libc-semantics mismatches=%lu\n", n_cases, bad);
    return bad != 0;
}
