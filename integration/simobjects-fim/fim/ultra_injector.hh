/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/*
 * Copyright (C) 2024-2026 HI-REST and the HFIM contributors
 * All rights reserved.
 *
 * UltraInjector: Tier 3 micro-architectural fault injection for O3CPU.
 *
 * Injects faults into internal CPU structures that are invisible at
 * the ISA level: physical register file, rename map, ROB, LSQ,
 * branch predictor, cache tags, TLB entries.
 *
 * These targets model faults in specific SRAM/latch structures inside
 * an out-of-order processor. Results differ from ISA-level injection
 * because they bypass the pipeline's error correction mechanisms.
 *
 * REQUIRES: DerivO3CPU (MinorCPU/SimpleCPU don't have these structures)
 */

#ifndef __FIM_ULTRA_INJECTOR_HH__
#define __FIM_ULTRA_INJECTOR_HH__

#include <string>
#include <fstream>

#include "base/logging.hh"
#include "base/random.hh"
#include "base/trace.hh"
#include "cpu/base.hh"
#include "cpu/o3/cpu.hh"
#include "cpu/o3/regfile.hh"
#include "cpu/o3/rename_map.hh"
#include "mem/cache/base.hh"
#include "mem/cache/tags/base.hh"
#include "sim/cur_tick.hh"

namespace gem5
{

// Forward declarations
namespace o3 { class CPU; }

class UltraInjector
{
  public:
    enum class Target {
        PhysRegFile,      // Target A: direct physical register corruption
        RenameMap,        // Target B: arch-to-phys mapping corruption
        ROB,              // Target C: reorder buffer entry corruption
        LSQ,              // Target D: load/store queue corruption
        BranchPredictor,  // Target E: BHT/BTB/RAS corruption
        CacheTag,         // Target F: cache tag bit corruption
        CoherenceState,   // Target G: MESI/MOESI state corruption
        TLB,              // Target H: TLB entry corruption
    };

    struct InjectionResult {
        bool success;
        std::string target_desc;
        uint64_t original_value;
        uint64_t faulty_value;
        std::string details;
    };

    // --- Physical Register File (Target A) ---
    // Writes directly to PhysRegFile bypassing ThreadContext.
    // No squashFromTC, no pipeline flush. The corrupt value sits in
    // the physical register until it's read by a dependent instruction.
    static InjectionResult injectPhysRegFile(
        o3::CPU *cpu, int phys_reg_idx, uint64_t fault_mask,
        const std::string &fault_model);

    // --- Rename Map (Target B) ---
    // Corrupts the arch-to-phys mapping. After corruption, reading
    // architectural register X returns the value of a different
    // physical register. Can cause two arch regs to alias.
    //
    // Phase-1.3b (audit B5): x0 is refused unless allow_x0 is set --
    // RISC-V hardwires x0 to zero and real rename RAM faults cannot
    // make reads of x0 return nonzero on implementations that bypass
    // the map for the zero register. NOTE: this fault steals a
    // physical register without free-list bookkeeping; the stolen reg
    // may be handed out again by normal rename and the displaced one
    // is never returned. Documented side effect, not an invariant-
    // preserving mutation.
    static InjectionResult injectRenameMap(
        o3::CPU *cpu, int arch_reg_idx, int thread_id = 0,
        bool allow_x0 = false);

    // --- ROB Entry (Target C) ---
    // Phase-1.3b (audit B1): flips the source-readiness bitmap
    // (`readyRegs`) of a random ROB entry, which can let the entry's
    // instruction issue before its operands resolve -- reading stale
    // data in a timing-dependent way. It does NOT corrupt the
    // destination register index. Reported as rob_readybits[...].
    static InjectionResult injectROB(
        o3::CPU *cpu, int thread_id = 0);

    // --- LSQ (Target D) ---
    // Corrupts the oldest pending store's data-source physical
    // register, resolved through the store instruction's own
    // rename-time mapping (renamedSrcIdx), so the corrupted physreg
    // is guaranteed to be the one the store actually reads.
    static InjectionResult injectLSQ(
        o3::CPU *cpu, uint64_t fault_mask, int thread_id = 0);

    // --- Branch Predictor (Target E) ---
    // Phase-1.3b (audit B3): pops 1-3 entries off the RAS, making the
    // next returns mispredict toward stale/empty targets. This is a
    // structural perturbation, not an address bit-flip. Reported as
    // branch_pred.ras_pop.
    static InjectionResult injectBranchPredictor(
        BaseCPU *cpu, const std::string &bp_target);

    // --- Cache Tag (Target F) ---
    // Corrupts tag bits of a valid cache block. The block remains
    // "valid" but now matches a different address -- causing the
    // wrong data to be served on a future access.
    //
    // Phase-1.3b (audit B7): random single-bit flips are bounded by
    // the usable tag width (derived via extractTag() on the widest
    // address); explicit masks wider than that are honoured but
    // warned about (phantom-tag semantics: no real address can ever
    // match).
    static InjectionResult injectCacheTag(
        BaseCache *cache, uint64_t fault_mask);

    // Phase-13f: silicon-faithful tag injection via shadow map.
    // Does NOT mutate blk->_tag; registers a tag fault with the
    // tag-level shadow map, which BaseTags::findBlock consults on
    // the next lookup. Emits parity-style verdict markers
    // (FIM-TAG false_miss / false_hit / latent) for the producer.
    // Phase-1.3b: same width-aware bit bounding as injectCacheTag.
    static InjectionResult injectCacheTagShadow(
        BaseCache *cache, uint64_t fault_mask);

    // --- Coherence State (Target G) ---
    // Corrupts MESI/MOESI coherence bits. Can cause:
    // - Modified->Shared: dirty data silently dropped on eviction
    // - Shared->Modified: stale data treated as authoritative
    // - Valid->Invalid: unnecessary cache miss
    static InjectionResult injectCoherenceState(
        BaseCache *cache);

    // --- TLB Entry (Target H) ---
    // Corrupts a TLB entry's PPN (physical page number). PPN
    // corruption causes silent access to wrong physical memory --
    // the most dangerous TLB fault.
    //
    // Phase-1.3b (audit B4): honours tlb_target ("itlb"/"itb"/"inst"
    // select the ITLB; everything else, including empty, keeps the
    // legacy DTB default). Selection is uniform-random among entries
    // with pte.v set. Flip range is [pageShift, pa_bits) so flips
    // always stay inside mappable physical address space; pa_bits
    // <= 0 falls back to 48 with a warning in the report.
    static InjectionResult injectTLB(
        BaseCPU *cpu, const std::string &tlb_target, int pa_bits);

    // --- Write JSON report ---
    static void writeReport(const std::string &output_file,
                            const InjectionResult &result,
                            uint64_t tick, uint64_t instr_count);
};

} // namespace gem5

#endif // __FIM_ULTRA_INJECTOR_HH__
