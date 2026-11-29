/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/*
 * UltraInjector implementation: Tier 3 micro-architectural fault injection.
 *
 * Each method directly accesses O3CPU internal structures to inject
 * faults that are impossible at the ISA level.
 */

#include "fim/ultra_injector.hh"

#include <iterator>
#include <set>
#include <vector>

#include "arch/riscv/regs/int.hh"
#include "base/intmath.hh"
#include "cpu/o3/cpu.hh"
#include "cpu/o3/dyn_inst.hh"
#include "cpu/o3/iew.hh"
#include "cpu/o3/fetch.hh"
#include "cpu/o3/lsq.hh"
#include "cpu/o3/lsq_unit.hh"
#include "cpu/o3/rob.hh"
#include "cpu/pred/bpred_unit.hh"
#include "cpu/pred/ras.hh"
#include "arch/riscv/tlb.hh"
#include "arch/riscv/pagetable.hh"
#include "debug/FIM.hh"
#include "mem/cache/cache_blk.hh"

namespace gem5
{

/* ================================================================
 * Target A: Physical Register File Injection
 *
 * Key difference from ThreadContext::setReg():
 * - setReg() triggers squashFromTC() which flushes the pipeline
 * - Direct PhysRegFile write does NOT flush -- the corrupt value
 *   sits silently until a dependent instruction reads it
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectPhysRegFile(
    o3::CPU *cpu, int phys_reg_idx, uint64_t fault_mask,
    const std::string &fault_model)
{
    InjectionResult result = {false, "", 0, 0, ""};

    if (!cpu) {
        result.details = "CPU is null";
        return result;
    }

    auto &regFile = cpu->regFile;
    int numIntRegs = regFile.getNumIntRegs();

    // Phase-1.3b (audit B6): only physical registers that currently
    // back architectural state are valid targets. A flip in an
    // unallocated physreg is architecturally invisible and silently
    // inflates the masked rate. Enumerate the mapped set from both
    // the speculative and committed rename maps rather than probing
    // free-list internals (no cheap membership test exists).
    std::set<int> mapped_candidates;
    const int numArchIntRegs =
        static_cast<int>(RiscvISA::intRegClass.numRegs());
    for (int r = 0; r < numArchIntRegs; r++) {
        RegId archReg = RiscvISA::intRegClass[r];
        auto *spec = cpu->renameMap[0].lookup(archReg);
        auto *comm = cpu->commitRenameMap[0].lookup(archReg);
        if (spec) mapped_candidates.insert(spec->index());
        if (comm) mapped_candidates.insert(comm->index());
    }

    if (mapped_candidates.empty()) {
        result.details = "No allocated integer physical registers found";
        return result;
    }

    // An explicit index is honoured only when currently allocated.
    if (phys_reg_idx >= 0 &&
            mapped_candidates.count(phys_reg_idx) == 0) {
        result.details = csprintf(
            "phys_reg_idx %d is not currently allocated", phys_reg_idx);
        return result;
    }
    if (phys_reg_idx < 0) {
        auto it = mapped_candidates.begin();
        std::advance(it,
            random_mt.random<int>(0, mapped_candidates.size() - 1));
        phys_reg_idx = *it;
    }

    if (phys_reg_idx >= (int)numIntRegs) {
        result.details = csprintf("phys_reg_idx %d >= numIntRegs %d",
                                   phys_reg_idx, numIntRegs);
        return result;
    }

    RegVal original = regFile.intRegFile.reg(phys_reg_idx);

    // Apply fault model
    RegVal faulty;
    if (fault_model == "bit_flip") {
        faulty = original ^ fault_mask;
    } else if (fault_model == "stuck_at_0") {
        faulty = original & ~fault_mask;
    } else {
        faulty = original | fault_mask;
    }

    // Write directly -- NO squashFromTC, NO pipeline flush
    regFile.intRegFile.reg(phys_reg_idx) = faulty;

    result.success = true;
    result.target_desc = csprintf("phys_int_reg[%d]", phys_reg_idx);
    result.original_value = original;
    result.faulty_value = faulty;
    result.details = csprintf("Direct PhysRegFile write (no pipeline flush). "
                               "mask=0x%016lx model=%s",
                               fault_mask, fault_model);

    DPRINTF(FIM, "UltraInjector PhysRegFile: reg[%d] 0x%016lx -> 0x%016lx "
            "(no squash)\n", phys_reg_idx, original, faulty);

    return result;
}

/* ================================================================
 * Target B: Rename Map Corruption
 *
 * Corrupts the committed rename map so that an architectural
 * register points to a different physical register. This is
 * incredibly dangerous: subsequent reads of arch reg X silently
 * return the value of a different physical register.
 *
 * Phase-1.3b (audit B5): x0 refused unless explicitly allowed.
 * KNOWN SIDE EFFECTS (documented, not fixed): the stolen physical
 * register is not removed from the free list and may be handed out
 * again by normal rename; the displaced register is never returned.
 * This is a deliberate structural fault, not an invariant-
 * preserving mutation -- downstream analysis must treat post-injection
 * rename state as corrupted-by-design.
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectRenameMap(
    o3::CPU *cpu, int arch_reg_idx, int thread_id, bool allow_x0)
{
    InjectionResult result = {false, "", 0, 0, ""};

    if (!cpu) {
        result.details = "CPU is null";
        return result;
    }

    // Phase-1.3b (audit B5): x0 is hardwired to zero by the ISA.
    // Refuse unless the campaign explicitly opts in via targetName
    // "x0!" (parsed by FIMController::injectUltraFault).
    if (arch_reg_idx == 0 && !allow_x0) {
        result.details = "x0 is hardwired-zero; refusing rename-map "
                         "injection (pass targetName 'x0!' to force)";
        return result;
    }

    // Get the committed rename map for this thread
    auto &renameMap = cpu->commitRenameMap[thread_id];

    // Look up current physical register for this architectural register
    RegId archReg = RiscvISA::intRegClass[arch_reg_idx];
    PhysRegIdPtr currentPhys = renameMap.lookup(archReg);

    if (!currentPhys) {
        result.details = csprintf("No mapping for arch reg %d", arch_reg_idx);
        return result;
    }

    int originalPhysIdx = currentPhys->index();

    // Pick a random different physical register to alias to
    int numIntRegs = cpu->regFile.getNumIntRegs();
    int newPhysIdx;
    do {
        newPhysIdx = random_mt.random<int>(0, numIntRegs - 1);
    } while (newPhysIdx == originalPhysIdx);

    // Corrupt the rename map entry
    // This makes arch_reg_idx point to a different physical register
    PhysRegIdPtr newPhys = &cpu->regFile.intRegIds[newPhysIdx];
    renameMap.setEntry(archReg, newPhys);

    result.success = true;
    result.target_desc = csprintf("rename_map[x%d]", arch_reg_idx);
    result.original_value = originalPhysIdx;
    result.faulty_value = newPhysIdx;
    result.details = csprintf("Arch x%d now aliases phys_reg[%d] instead of "
                               "phys_reg[%d]. Silent data corruption on next read.",
                               arch_reg_idx, newPhysIdx, originalPhysIdx);

    DPRINTF(FIM, "UltraInjector RenameMap: x%d phys[%d] -> phys[%d] "
            "(silent alias)\n", arch_reg_idx, originalPhysIdx, newPhysIdx);

    return result;
}

/* ================================================================
 * Target F: Cache Tag Corruption
 *
 * Flips bits in the tag field of a valid cache block.
 * The block stays "valid" but now its tag matches a different
 * address. Future accesses to the ORIGINAL address will miss,
 * and accesses to the CORRUPTED tag address will falsely hit.
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectCacheTag(BaseCache *cache, uint64_t fault_mask)
{
    InjectionResult result = {false, "", 0, 0, ""};

    if (!cache) {
        result.details = "Cache is null";
        return result;
    }

    BaseTags *tags = cache->getTags();

    // Collect valid blocks
    std::vector<CacheBlk*> validBlocks;
    tags->forEachBlk([&](CacheBlk &blk) {
        if (blk.isValid()) {
            validBlocks.push_back(&blk);
        }
    });

    if (validBlocks.empty()) {
        result.details = "No valid cache blocks";
        return result;
    }

    // Select random valid block
    CacheBlk *blk = validBlocks[
        random_mt.random<int>(0, validBlocks.size() - 1)];

    // Corrupt the tag
    Addr originalTag = blk->getTag();
    Addr faultyTag;

    // Phase-1.3b (audit B7): bound random flips to the usable tag
    // width. The tag only stores address bits above tagShift, and no
    // real access can produce a tag wider than the address space --
    // flipping bits beyond the usable tag width creates phantom tags
    // that can never false-hit, skewing the fault population toward
    // guaranteed misses. tagShift itself is protected; the public
    // extractTag() on the widest possible address yields the max tag,
    // whose bit width IS the usable tag width.
    const int tag_bits =
        gem5::floorLog2(tags->extractTag(~static_cast<Addr>(0))) + 1;
    if (tag_bits <= 0 || tag_bits >= 64) {
        result.details = csprintf(
            "unusable tag geometry: derived tag_bits=%d", tag_bits);
        return result;
    }

    if (fault_mask == 0) {
        int bit = random_mt.random<int>(0, tag_bits - 1);
        fault_mask = uint64_t(1) << bit;
    } else if (fault_mask >> tag_bits) {
        warn("FIM CacheTag: explicit mask 0x%016lx exceeds usable "
             "tag width %d bits; applying unclamped (phantom-tag "
             "semantics)", fault_mask, tag_bits);
    }
    faultyTag = originalTag ^ fault_mask;

    blk->setTag(faultyTag);

    result.success = true;
    result.target_desc = csprintf("cache_tag[set=%d,way=%d]",
                                   blk->getSet(), blk->getWay());
    result.original_value = originalTag;
    result.faulty_value = faultyTag;
    result.details = csprintf("Tag corrupted: 0x%016lx -> 0x%016lx. "
                               "Block at wrong address, will cause false hit or "
                               "silent miss. (usable tag bits: %d)",
                               originalTag, faultyTag, tag_bits);

    DPRINTF(FIM, "UltraInjector CacheTag: set=%d way=%d tag 0x%016lx -> "
            "0x%016lx\n", blk->getSet(), blk->getWay(), originalTag, faultyTag);

    return result;
}

// Phase-13f: silicon-faithful shadow-map variant. Does NOT call
// setTag; registers the fault in BaseTags::fimTagFaultMap so the
// next findBlock applies the parity verdict (false_miss / false_hit
// / latent).
UltraInjector::InjectionResult
UltraInjector::injectCacheTagShadow(BaseCache *cache, uint64_t fault_mask)
{
    InjectionResult result = {false, "", 0, 0, ""};

    if (!cache) {
        result.details = "Cache is null";
        return result;
    }

    BaseTags *tags = cache->getTags();
    if (!tags) {
        result.details = "Cache has no BaseTags";
        return result;
    }

    std::vector<CacheBlk*> validBlocks;
    tags->forEachBlk([&](CacheBlk &blk) {
        if (blk.isValid()) {
            validBlocks.push_back(&blk);
        }
    });

    if (validBlocks.empty()) {
        result.details = "No valid cache blocks";
        return result;
    }

    CacheBlk *blk = validBlocks[
        random_mt.random<int>(0, validBlocks.size() - 1)];

    Addr originalTag = blk->getTag();

    // Phase-1.3b (audit B7): same width-aware bounding as
    // injectCacheTag -- see the rationale there.
    const int tag_bits =
        gem5::floorLog2(tags->extractTag(~static_cast<Addr>(0))) + 1;
    if (tag_bits <= 0 || tag_bits >= 64) {
        result.details = csprintf(
            "unusable tag geometry: derived tag_bits=%d", tag_bits);
        return result;
    }

    if (fault_mask == 0) {
        int bit = random_mt.random<int>(0, tag_bits - 1);
        fault_mask = uint64_t(1) << bit;
    } else if (fault_mask >> tag_bits) {
        warn("FIM CacheTagShadow: explicit mask 0x%016lx exceeds usable "
             "tag width %d bits; applying unclamped (phantom-tag "
             "semantics)", fault_mask, tag_bits);
    }

    // Register WITHOUT setTag - tag stays clean in storage; the
    // shadow map drives the findBlock verdict.
    tags->registerFimTagFault(
        static_cast<uint32_t>(blk->getSet()),
        static_cast<uint32_t>(blk->getWay()),
        fault_mask);

    result.success = true;
    result.target_desc = csprintf("cache_tag_shadow[set=%d,way=%d]",
                                   blk->getSet(), blk->getWay());
    result.original_value = originalTag;
    result.faulty_value = originalTag ^ fault_mask;
    result.details = csprintf(
        "Tag-array shadow fault registered: set=%d way=%d "
        "mask=0x%016lx. Verdict (false_miss / false_hit / latent) "
        "emitted on next findBlock visit.",
        blk->getSet(), blk->getWay(), fault_mask);

    DPRINTF(FIM, "UltraInjector CacheTagShadow: set=%d way=%d "
            "mask=0x%016lx\n", blk->getSet(), blk->getWay(), fault_mask);

    return result;
}

/* ================================================================
 * Target G: Coherence State Corruption
 *
 * Corrupts MESI bits in a cache block. Effects:
 * - Clear DirtyBit: dirty data silently dropped on eviction
 * - Clear WritableBit: writes to owned line trigger bus transaction
 * - Clear ReadableBit: unnecessary invalidation
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectCoherenceState(BaseCache *cache)
{
    InjectionResult result = {false, "", 0, 0, ""};

    if (!cache) {
        result.details = "Cache is null";
        return result;
    }

    BaseTags *tags = cache->getTags();

    // Find dirty blocks (most impactful target)
    std::vector<CacheBlk*> dirtyBlocks;
    tags->forEachBlk([&](CacheBlk &blk) {
        if (blk.isValid() && blk.isSet(CacheBlk::DirtyBit)) {
            dirtyBlocks.push_back(&blk);
        }
    });

    // Fall back to any valid block
    std::vector<CacheBlk*> *targets = &dirtyBlocks;
    std::vector<CacheBlk*> validBlocks;
    if (dirtyBlocks.empty()) {
        tags->forEachBlk([&](CacheBlk &blk) {
            if (blk.isValid()) {
                validBlocks.push_back(&blk);
            }
        });
        targets = &validBlocks;
    }

    if (targets->empty()) {
        result.details = "No valid cache blocks for coherence corruption";
        return result;
    }

    CacheBlk *blk = (*targets)[
        random_mt.random<int>(0, targets->size() - 1)];

    // Choose which coherence bit to corrupt
    int choice = random_mt.random<int>(0, 2);
    std::string bitName;
    unsigned bit;

    switch (choice) {
      case 0:
        bit = CacheBlk::DirtyBit;
        bitName = "DirtyBit";
        break;
      case 1:
        bit = CacheBlk::WritableBit;
        bitName = "WritableBit";
        break;
      default:
        bit = CacheBlk::ReadableBit;
        bitName = "ReadableBit";
        break;
    }

    bool wasSet = blk->isSet(bit);
    if (wasSet) {
        blk->clearCoherenceBits(bit);
    } else {
        blk->setCoherenceBits(bit);
    }

    result.success = true;
    result.target_desc = csprintf("coherence[set=%d,way=%d].%s",
                                   blk->getSet(), blk->getWay(),
                                   bitName);
    result.original_value = wasSet ? 1 : 0;
    result.faulty_value = wasSet ? 0 : 1;
    result.details = csprintf("%s %s -> %s. %s",
                               bitName,
                               wasSet ? "set" : "clear",
                               wasSet ? "clear" : "set",
                               wasSet && bit == CacheBlk::DirtyBit ?
                               "DANGER: dirty data will be silently dropped on eviction" :
                               "May cause unnecessary bus transactions");

    DPRINTF(FIM, "UltraInjector Coherence: set=%d way=%d %s %d -> %d\n",
            blk->getSet(), blk->getWay(), bitName,
            wasSet ? 1 : 0, wasSet ? 0 : 1);

    return result;
}

/* ================================================================
 * Target C: ROB Entry Corruption (ready-bits flip)
 *
 * Phase-1.3b (audit B1): this target flips the source-readiness
 * bitmap (`readyRegs`) of a random in-flight instruction. An entry
 * whose readiness bits are forced may issue BEFORE its operands
 * resolve, reading stale physical register contents in a
 * timing-dependent way. It does NOT corrupt the destination
 * register index -- earlier docblocks claimed so and were wrong.
 * Reported as rob_readybits[...].
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectROB(o3::CPU *cpu, int thread_id)
{
    InjectionResult result = {false, "", 0, 0, ""};
    if (!cpu) { result.details = "CPU is null"; return result; }

    auto &rob = cpu->rob;
    auto &instList = rob.instList[thread_id];

    if (instList.empty()) {
        result.details = "ROB instList is empty";
        return result;
    }

    // Pick a random instruction from the ROB
    int robSize = instList.size();
    int targetIdx = random_mt.random<int>(0, robSize - 1);
    auto it = instList.begin();
    std::advance(it, targetIdx);
    auto &inst = *it;

    if (!inst || inst->numDestRegs() == 0) {
        result.details = "Selected ROB entry has no dest regs";
        return result;
    }

    // Corrupt the instruction's readyRegs to force premature execution
    uint8_t original = inst->readyRegs;
    inst->readyRegs = original ^ 0xFF;

    result = {true,
              csprintf("rob_readybits[tid=%d,idx=%d/%d]",
                       thread_id, targetIdx, robSize),
              original, (uint64_t)(original ^ 0xFF),
              csprintf("ROB entry %d/%d readyRegs flipped. destReg=%s",
                       targetIdx, robSize,
                       inst->destRegIdx(0).className())};
    DPRINTF(FIM, "UltraInjector ROB: entry %d/%d readyRegs 0x%02x -> 0x%02x\n",
            targetIdx, robSize, original, original ^ 0xFF);
    return result;
}

/* ================================================================
 * Target D: LSQ Store Data Corruption
 *
 * Accesses the store queue directly, takes the oldest pending
 * store (CircularQueue::front() == head on this tree), and corrupts
 * the physical register holding its DATA source -- i.e. what the
 * store will actually write to memory.
 *
 * Phase-1.3b (audit B2): resolved through the store instruction's
 * rename-time mapping (renamedSrcIdx) rather than a fresh
 * commitRenameMap lookup.
 *
 * Phase-14c fix: on RISC-V stores, srcRegIdx(0)/renamedSrcIdx(0)
 * is Rs1, the ADDRESS BASE register (sort_pri=2 in operands.isa),
 * NOT the data register. The data source is Rs2 (sort_pri=3) at
 * index 1. The old code corrupted the address base, making stores
 * write to wrong addresses instead of writing wrong data -- an
 * addressing fault masquerading as a data fault.
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectLSQ(o3::CPU *cpu, uint64_t fault_mask, int thread_id)
{
    InjectionResult result = {false, "", 0, 0, ""};
    if (!cpu) { result.details = "CPU is null"; return result; }

    auto &lsqUnit = cpu->iew.ldstQueue.thread[thread_id];
    auto &storeQueue = lsqUnit.storeQueue;

    if (storeQueue.empty()) {
        result.details = "Store queue is empty";
        return result;
    }

    // Get the oldest store's instruction (head of the circular queue)
    auto &sqEntry = storeQueue.front();
    auto inst = sqEntry.instruction();
    if (!inst) { result.details = "SQ front has no instruction"; return result; }

    // Phase-14c: corrupt the DATA source register (srcIdx(1) on RISC-V).
    // All RISC-V stores (SB/SH/SW/SD, FSW/FSD) encode:
    //   srcRegIdx(0) = Rs1 (address base, sort_pri=2)
    //   srcRegIdx(1) = Rs2 / FP source (data, sort_pri=3)
    // Guard numSrcRegs() >= 2 to reject degenerate pseudo-stores.
    const int data_idx = 1;
    if (inst->numSrcRegs() > data_idx) {
        const RegId &dataReg = inst->srcRegIdx(data_idx);
        PhysRegIdPtr physData = inst->renamedSrcIdx(data_idx);
        if (physData) {
            RegVal original = cpu->regFile.getReg(physData);
            RegVal faulty = original ^ fault_mask;
            cpu->regFile.setReg(physData, faulty);

            result = {true,
                      csprintf("lsq_store_data[tid=%d,data_reg=%s,phys=%d]",
                               thread_id, dataReg.className(), physData->index()),
                      original, faulty,
                      csprintf("Store DATA phys_reg[%d] (%s) corrupted: "
                               "0x%016lx -> 0x%016lx",
                               physData->index(), dataReg.className(),
                               original, faulty)};
            DPRINTF(FIM, "UltraInjector LSQ: store DATA phys[%d] (%s) "
                    "0x%016lx -> 0x%016lx\n",
                    physData->index(), dataReg.className(),
                    original, faulty);
            return result;
        }
    }

    result.details = "Could not find store data source register to corrupt";
    return result;
}

/* ================================================================
 * Target E: Branch Predictor RAS Corruption (pop variant)
 *
 * Phase-1.3b (audit B3): this target POPS 1-3 entries off the RAS.
 * The next returns mispredict toward stale/empty targets -- a
 * structural perturbation of the return-stack contents, NOT a
 * bit-flip of a predicted target address. Reported as
 * branch_pred.ras_pop so downstream analysis can distinguish it
 * from address-corruption fault models.
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectBranchPredictor(BaseCPU *cpu, const std::string &bp_target)
{
    InjectionResult result = {false, "", 0, 0, ""};
    auto *o3cpu = dynamic_cast<o3::CPU*>(cpu);
    if (!o3cpu) {
        result.details = "Branch predictor injection requires DerivO3CPU";
        return result;
    }

    auto *branchPred = o3cpu->fetch.branchPred;
    if (!branchPred) {
        result.details = "Branch predictor is null";
        return result;
    }

    // Access the RAS for thread 0
    if (branchPred->RAS.empty()) {
        result.details = "No RAS configured";
        return result;
    }

    auto &ras = branchPred->RAS[0];
    if (ras.empty()) {
        result.details = "RAS is empty -- no return addresses to corrupt";
        return result;
    }

    // Corrupt RAS by popping valid entries - next return uses stale/wrong address
    const PCStateBase *topPC = ras.top();
    Addr originalAddr = topPC ? topPC->instAddr() : 0;

    // Pop multiple entries to deeply corrupt the return prediction
    int popsNeeded = random_mt.random<int>(1, 3);
    for (int i = 0; i < popsNeeded && !ras.empty(); i++) {
        ras.pop();
    }

    const PCStateBase *newTop = ras.empty() ? nullptr : ras.top();
    Addr newAddr = newTop ? newTop->instAddr() : 0;

    result = {true, "branch_pred.ras_pop",
              originalAddr, newAddr,
              csprintf("RAS popped %d entries: 0x%016lx -> 0x%016lx. "
                       "Next %d returns will mispredict.",
                       popsNeeded, originalAddr, newAddr, popsNeeded)};
    DPRINTF(FIM, "UltraInjector BPred: RAS popped %d, top 0x%016lx -> 0x%016lx\n",
            popsNeeded, originalAddr, newAddr);
    return result;
}

/* ================================================================
 * Target H: TLB PPN Corruption
 *
 * Accesses the TLB's internal entry vector, picks a random VALID
 * entry, and flips a bit in its physical page number within the
 * real physical address width. This causes subsequent accesses to
 * that virtual page to silently go to the wrong physical memory.
 *
 * Phase-1.3b (audit B4) fixes:
 *  - tlb_target is honoured: "itlb"/"itb"/"inst" select the ITLB;
 *    everything else (including empty) keeps the legacy DTB default.
 *  - Selection is uniform-random among ALL entries with pte.v set;
 *    the old first-hit scan biased against paddr==0 mappings.
 *  - Flip range is [pageShift, pa_bits): flips stay inside mappable
 *    PA space instead of creating unreachable pages (abort/hang).
 * ================================================================ */

UltraInjector::InjectionResult
UltraInjector::injectTLB(BaseCPU *cpu, const std::string &tlb_target,
                         int pa_bits)
{
    InjectionResult result = {false, "", 0, 0, ""};

    ThreadContext *tc = cpu->getContext(0);
    if (!tc) { result.details = "ThreadContext is null"; return result; }

    auto *mmu = tc->getMMUPtr();
    if (!mmu) { result.details = "MMU is null"; return result; }

    bool use_itlb = (tlb_target == "itlb" || tlb_target == "itb" ||
                     tlb_target == "inst");
    RiscvISA::TLB *target_tlb = static_cast<RiscvISA::TLB*>(
        use_itlb ? mmu->itb : mmu->dtb);
    if (!target_tlb) {
        result.details = csprintf("%s is null",
                                  use_itlb ? "ITB" : "DTB");
        return result;
    }
    const char *which = use_itlb ? "itlb" : "dtlb";

    // Access the internal TLB entry vector
    auto &tlbEntries = target_tlb->tlb;
    if (tlbEntries.empty()) {
        result.details = csprintf("%s has no entries", which);
        return result;
    }

    // Valid entries are those actually installed in the TLB's lookup
    // trie. Phase-14a lesson: pte.v alone does NOT work in gem5 SE mode
    // -- TlbEntry objects inserted by the SE page-table path carry a
    // zeroed PTE but a live trieHandle, which is the same validity
    // marker tlb.cc itself uses (flush/evict paths).
    std::vector<size_t> validIdxs;
    for (size_t i = 0; i < tlbEntries.size(); i++) {
        if (tlbEntries[i].trieHandle || tlbEntries[i].pte.v) {
            validIdxs.push_back(i);
        }
    }

    if (validIdxs.empty()) {
        // Phase-1.3b live finding: gem5 SE-mode RISC-V never populates
        // this TLB -- TLB::translate() delegates straight to
        // Process::pTable->translate() (tlb.cc), so no entry is ever
        // inserted and there is nothing to corrupt. TLB fault studies
        // need an FS/virtual-memory workload class.
        result.details = csprintf(
            "%s has no installed entries -- SE-mode RISC-V bypasses "
            "the TLB entirely (Process::pTable::translate); TLB "
            "injection requires an FS-mode workload",
            which);
        return result;
    }

    RiscvISA::TlbEntry *target =
        &tlbEntries[validIdxs[
            random_mt.random<int>(0, validIdxs.size() - 1)]];
    int targetIdx = static_cast<int>(target - &tlbEntries[0]);

    // Page-offset bits never participate in a PPN flip.
    const int pageShift = 12;  // Sv39 base page
    if (pa_bits <= 0) {
        pa_bits = 48;  // conservative Sv39 fallback; flagged in report
    }

    Addr originalPaddr = target->paddr;
    int bit = random_mt.random<int>(pageShift, pa_bits - 1);
    target->paddr = originalPaddr ^ (Addr(1) << bit);

    result = {true,
              csprintf("%s[idx=%d,vpn=0x%lx]", which, targetIdx,
                       target->vaddr),
              originalPaddr, target->paddr,
              csprintf("%s PPN bit %d flipped: 0x%016lx -> 0x%016lx. "
                       "VPN 0x%lx now maps to wrong physical page.",
                       which, bit, originalPaddr, target->paddr,
                       target->vaddr)};
    DPRINTF(FIM, "UltraInjector TLB[%s]: idx=%d vpn=0x%lx paddr "
            "0x%016lx -> 0x%016lx\n",
            which, targetIdx, target->vaddr, originalPaddr,
            target->paddr);
    return result;
}

/* ================================================================
 * JSON Report
 * ================================================================ */

void
UltraInjector::writeReport(const std::string &output_file,
                            const InjectionResult &result,
                            uint64_t tick, uint64_t instr_count)
{
    if (output_file.empty())
        return;

    std::ofstream out(output_file);
    if (!out.is_open())
        return;

    out << "{\n"
        << "  \"injector\": \"ultra\",\n"
        << "  \"success\": " << (result.success ? "true" : "false") << ",\n"
        << "  \"target\": \"" << result.target_desc << "\",\n"
        << "  \"original_value\": \"0x"
            << csprintf("%016lx", result.original_value) << "\",\n"
        << "  \"faulty_value\": \"0x"
            << csprintf("%016lx", result.faulty_value) << "\",\n"
        << "  \"details\": \"" << result.details << "\",\n"
        << "  \"tick\": " << tick << ",\n"
        << "  \"instruction_count\": " << instr_count << "\n"
        << "}\n";

    out.close();
}

} // namespace gem5
