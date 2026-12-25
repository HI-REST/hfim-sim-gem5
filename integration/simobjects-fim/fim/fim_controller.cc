/*
 * Copyright (C) 2024 HI-REST and the HFIM contributors
 * SPDX-License-Identifier: MIT
 *
 * FIMController implementation: fault injection via gem5 SimObject.
 *
 * Listens to CPU ppRetiredInsts probe point to count committed
 * instructions. At the target instruction count, injects a fault
 * into the specified target (register, cache block, or memory byte).
 */

#include "fim/fim_controller.hh"
#include "Simulators/gem5/nvmain_mem.hh" // nvm_tags

#include <algorithm>
#include <cstring>
#include <fstream>
#include <iterator>
#include <map>
#include <set>

#include "base/bitfield.hh"
#include "base/logging.hh"
#include "base/random.hh"
#include "base/intmath.hh"
#include "base/trace.hh"
#include "cpu/minor/cpu.hh"
#include "cpu/thread_context.hh"
#include "arch/riscv/regs/int.hh"
#include "arch/riscv/regs/float.hh"
#include "debug/FIM.hh"
#include "fim/fim_cache_access.hh"
#include "fim/ultra_injector.hh"
#include <set>
#include "mem/packet.hh"
#include "mem/port_proxy.hh"
#include "sim/byteswap.hh"
#include "sim/sim_exit.hh"
#include "mem/request.hh"
#include "mem/se_translating_port_proxy.hh"
#include "mem/page_table.hh"
#include "sim/process.hh"
#include "sim/core.hh"
#include "sim/cur_tick.hh"
#include "sim/full_system.hh"
// Ruby coherence: needed by injectRubyControllerFault to
// enumerate controllers + call functionalRead/Write.
#include "mem/ruby/system/RubySystem.hh"
#include "mem/ruby/slicc_interface/AbstractController.hh"

namespace gem5
{

/* ================================================================
 * RISC-V register name → index mapping tables.
 *
 * ABI names map to architectural register indices (0-31).
 * Both integer and floating-point registers supported.
 * ================================================================ */

const std::unordered_map<std::string, RegIndex>
FIMController::intRegMap = {
    {"zero", 0}, {"ra", 1},  {"sp", 2},   {"gp", 3},
    {"tp", 4},   {"t0", 5},  {"t1", 6},   {"t2", 7},
    {"s0", 8},   {"fp", 8},  {"s1", 9},
    {"a0", 10},  {"a1", 11}, {"a2", 12},  {"a3", 13},
    {"a4", 14},  {"a5", 15}, {"a6", 16},  {"a7", 17},
    {"s2", 18},  {"s3", 19}, {"s4", 20},  {"s5", 21},
    {"s6", 22},  {"s7", 23}, {"s8", 24},  {"s9", 25},
    {"s10", 26}, {"s11", 27},
    {"t3", 28},  {"t4", 29}, {"t5", 30},  {"t6", 31},
    // x-number aliases
    {"x0", 0},   {"x1", 1},  {"x2", 2},   {"x3", 3},
    {"x4", 4},   {"x5", 5},  {"x6", 6},   {"x7", 7},
    {"x8", 8},   {"x9", 9},  {"x10", 10}, {"x11", 11},
    {"x12", 12}, {"x13", 13},{"x14", 14}, {"x15", 15},
    {"x16", 16}, {"x17", 17},{"x18", 18}, {"x19", 19},
    {"x20", 20}, {"x21", 21},{"x22", 22}, {"x23", 23},
    {"x24", 24}, {"x25", 25},{"x26", 26}, {"x27", 27},
    {"x28", 28}, {"x29", 29},{"x30", 30}, {"x31", 31},
};

const std::unordered_map<std::string, RegIndex>
FIMController::floatRegMap = {
    {"ft0", 0},  {"ft1", 1},  {"ft2", 2},   {"ft3", 3},
    {"ft4", 4},  {"ft5", 5},  {"ft6", 6},   {"ft7", 7},
    {"fs0", 8},  {"fs1", 9},
    {"fa0", 10}, {"fa1", 11}, {"fa2", 12},  {"fa3", 13},
    {"fa4", 14}, {"fa5", 15}, {"fa6", 16},  {"fa7", 17},
    {"fs2", 18}, {"fs3", 19}, {"fs4", 20},  {"fs5", 21},
    {"fs6", 22}, {"fs7", 23}, {"fs8", 24},  {"fs9", 25},
    {"fs10", 26},{"fs11", 27},
    {"ft8", 28}, {"ft9", 29}, {"ft10", 30}, {"ft11", 31},
    // f-number aliases
    {"f0", 0},   {"f1", 1},  {"f2", 2},   {"f3", 3},
    {"f4", 4},   {"f5", 5},  {"f6", 6},   {"f7", 7},
    {"f8", 8},   {"f9", 9},  {"f10", 10}, {"f11", 11},
    {"f12", 12}, {"f13", 13},{"f14", 14}, {"f15", 15},
    {"f16", 16}, {"f17", 17},{"f18", 18}, {"f19", 19},
    {"f20", 20}, {"f21", 21},{"f22", 22}, {"f23", 23},
    {"f24", 24}, {"f25", 25},{"f26", 26}, {"f27", 27},
    {"f28", 28}, {"f29", 29},{"f30", 30}, {"f31", 31},
};

/* ================================================================
 * Constructor
 * ================================================================ */

FIMController::FIMController(const Params &p)
    : ProbeListenerObject(p),
      cpu(p.cpu),
      targetCache(p.target_cache),
      observeCache(p.observe_cache),
      mem(p.memory),
      rubySystem(p.ruby_system),
      rubyTargetAddr(p.ruby_target_addr),
      cacheSet(p.cache_set),
      cacheWay(p.cache_way),
      cacheAddr(p.cache_addr),
      cacheByte(p.cache_byte),
      cacheValidPick(p.cache_valid_pick),
      faultType(p.fault_type),
      targetName(p.target_name),
      faultMask(p.fault_mask),
      faultModel(p.fault_model),
      injectAtInstruction(p.inject_at_instruction),
      warmupInstructions(p.warmup_instructions),
      faultSize(p.fault_size),
      dramErrorModel(p.dram_error_model),
      dramMultiBitCount(p.dram_multi_bit_count),
      dramRowSize(p.dram_row_size),
      dramEccEnabled(p.dram_ecc_enabled),
      dramSeed(p.dram_seed),
      cacheEccEnabled(p.cache_ecc_enabled),
      cacheEccScope(p.cache_ecc_scope),
      checkBitFault(p.check_bit_fault),
      cacheEccPolicy(p.cache_ecc_policy),
      enabled(p.enabled),
      permanentFault(p.fault_persistence == "permanent"),
      outputFile(p.output_file),
      stateDumpFile(p.state_dump_file),
      observableAddrs(p.observable_addrs),
      observableSizes(p.observable_sizes),
      observableNames(p.observable_names),
      dumpRegisters(p.dump_registers),
      dumpCacheDirty(p.dump_cache_dirty),
      fimInitAddr(p.fim_init_addr),
      fimExitAddr(p.fim_exit_addr),
      fimInitIcount(ICOUNT_UNSET),
      fimExitIcount(ICOUNT_UNSET),
      windowOpenAtStart(p.window_open_at_start),
      fimExitA0Valid(false),
      fimExitA0(0),
      exitAtPc(p.exit_at_pc),
      exitAtPcDone(false),
      windowClosed(false),
      stateDumped(false),
      faultBlk(nullptr),
      faultBlkAddr(0),
      faultOffset(-1),
      faultByte(0),
      faultDirtyAtInj(false),
      faultLineWritten(false),
      faultLineListener(nullptr),
      committedInsts(0),
      injected(false),
      ultraAttempted(false),
      injectAttempted(false),
      warmupComplete(warmupInstructions == 0),
      stats(this)
{
    fatal_if(p.poke_pcs.size() != p.poke_addrs.size() ||
             p.poke_pcs.size() != p.poke_values.size() ||
             p.poke_pcs.size() != p.poke_sizes.size(),
             "FIMController: poke_pcs, poke_addrs, poke_values and "
             "poke_sizes must have the same length");
    for (size_t i = 0; i < p.poke_pcs.size(); ++i) {
        fatal_if(p.poke_sizes[i] < 1 || p.poke_sizes[i] > 8,
                 "FIMController: poke size %d is not 1..8",
                 (int)p.poke_sizes[i]);
        pokes.push_back({p.poke_pcs[i], p.poke_addrs[i], p.poke_values[i],
                         p.poke_sizes[i]});
    }

    // Initialize permanent fault state
    permanentFaultState.active = false;
    permanentFaultState.isFloat = false;
    permanentFaultState.regIndex = 0;

    // Generate random single-bit mask if none specified.
    //
    // The launcher is expected to pass the faultlist's mask; when it does
    // not, the bit here is not the bit_position the faultlist reports, so
    // say so and stamp the report. The draw has its own generator, seeded
    // per injection: every gem5 process starts random_mt from the same
    // seed, which gave every injection of a campaign the same bit.
    maskSource = "explicit";
    if (faultMask == 0) {
        maskSource = "rng_fallback";
        Random maskRng(static_cast<uint32_t>(injectAtInstruction));
        if (faultType == "register") {
            int bit = maskRng.random<int>(0, REGISTER_WIDTH_BITS - 1);
            faultMask = uint64_t(1) << bit;
        } else if (faultType == "memory" && faultSize >= 1 && faultSize <= 8) {
            // A sized memory fault draws inside its bytes. Without
            // --fault-size the legacy one-byte domain stays, so an older
            // launcher draws the bit it always drew (an invalid size is
            // refused in init(), and never shifts past 63 here).
            int bit = maskRng.random<int>(0, 8 * faultSize - 1);
            faultMask = uint64_t(1) << bit;
        } else {
            int bit = maskRng.random<int>(0, BYTE_WIDTH_BITS - 1);
            faultMask = uint64_t(1) << bit;
        }
        warn("FIMController: fault_mask=0 for fault_type=%s; drew "
             "0x%016lx from a stream seeded by inject_at_instruction. "
             "Pass --fault-mask from the faultlist to choose the bit "
             "(injection_report.json carries mask_source=rng_fallback).",
             faultType, faultMask);
        DPRINTF(FIM, "Generated random fault mask: 0x%016lx\n", faultMask);
    }
}

/* ================================================================
 * Initialization
 * ================================================================ */

void
FIMController::init()
{
    ProbeListenerObject::init();

    fatal_if(!cpu, "FIMController requires a CPU connection");

    if (faultType == "cache") {
        fatal_if(!targetCache,
            "FIMController: cache injection requires target_cache");
    }

    if (faultType == "memory") {
        fatal_if(!mem,
            "FIMController: memory injection requires memory connection");
        // A memory fault is the faultSize bytes at its address: the mask
        // must lie inside them, or the write would change bytes the
        // campaign never named (or, truncated, change nothing).
        fatal_if(faultSize != 0 && faultSize != 1 && faultSize != 2 &&
                 faultSize != 4 && faultSize != 8,
            "FIMController: fault_size must be 1, 2, 4 or 8, got %d",
            faultSize);
        const int bytes = memoryFaultBytes();
        fatal_if(bytes < 8 && (faultMask >> (8 * bytes)) != 0,
            "FIMController: fault_mask 0x%016lx has bits outside the "
            "%d-byte memory fault", faultMask, bytes);
    }

    // Validate fault_type
    // Validate fault_type (Tier 3 ultra + Tier 4 Ruby coherence)
    static const std::set<std::string> validTypes = {
        "register", "cache", "memory", "dram",
        "phys_reg", "rename_map", "rob", "lsq",
        "branch_pred", "cache_tag", "cache_tag_parity",
        "coherence", "tlb",
        // Ruby coherence subsystem targets. Reach the
        // SLICC-generated AbstractController state via
        // injectRubyControllerFault. Requires a gem5.opt built with
        // --protocol=MESI_Two_Level.
        "ruby_mshr", "ruby_tbe", "ruby_directory", "ruby_message_buffer",
        "nvm_tags", // NVM-resident tag store fault target
    };
    fatal_if(validTypes.find(faultType) == validTypes.end(),
        "FIMController: invalid fault_type '%s'", faultType.c_str());

    // Validate fault_model
    fatal_if(faultModel != "bit_flip" && faultModel != "stuck_at_0" &&
             faultModel != "stuck_at_1",
        "FIMController: invalid fault_model '%s' "
        "(expected: bit_flip, stuck_at_0, stuck_at_1)", faultModel.c_str());

    // Validate register name for register injection
    if (faultType == "register") {
        bool isIntReg = intRegMap.count(targetName) > 0;
        bool isFloatReg = floatRegMap.count(targetName) > 0;
        fatal_if(!isIntReg && !isFloatReg,
            "FIMController: unknown register name '%s'", targetName.c_str());
    }

    DPRINTF(FIM, "FIMController initialized: type=%s target=%s "
            "model=%s mask=0x%016lx inject_at=%lu warmup=%lu enabled=%d\n",
            faultType, targetName, faultModel, faultMask,
            injectAtInstruction, warmupInstructions, enabled);
}

/* ================================================================
 * Probe point registration
 *
 * ppRetiredInsts is a PMU probe point on BaseCPU that fires on
 * every committed instruction. The payload is uint64_t (unused
 * here - we just count events).
 * ================================================================ */

void
FIMController::regProbeListeners()
{
    // Injection probe - only install when fault injection is enabled.
    // Observation-only mode (golden runs) skips this so the hot path
    // stays minimal.
    if (enabled) {
        listeners.push_back(
            new ProbeListenerArg<FIMController, uint64_t>(
                this, "RetiredInsts", &FIMController::onInstCommit));

        DPRINTF(FIM, "Registered RetiredInsts probe listener on CPU %s\n",
                cpu->name());
    }

    // PC probe is independent of `enabled`. Golden runs
    // (enabled=False) still need fim_init / fim_exit committedInsts
    // snapshots so the campaign layer can bound random draws.
    // Install whenever at least one anchor address is configured.
    if (fimInitAddr != 0 || fimExitAddr != 0 || exitAtPc != 0 ||
            !pokes.empty()) {
        listeners.push_back(
            new ProbeListenerArg<FIMController, Addr>(
                this, "RetiredInstsPC", &FIMController::onInstCommitPC));
        DPRINTF(FIM,
                "Registered RetiredInstsPC probe (fim_init=0x%016lx, "
                "fim_exit=0x%016lx) on CPU %s\n",
                fimInitAddr, fimExitAddr, cpu->name());
    }
}

void
FIMController::startup()
{
    ProbeListenerObject::startup();

    if (enabled) {
        inform("FIMController: armed for %s injection at instruction %lu "
               "(target=%s, model=%s, mask=0x%016lx)",
               faultType, injectAtInstruction, targetName,
               faultModel, faultMask);
    }

    if (windowOpenAtStart && fimInitIcount == ICOUNT_UNSET) {
        fimInitIcount = 0;
        inform("FIMController: the run starts inside the window "
               "(fim_init_icount = 0)");
    }

    // Register exit callback for state dump
    if (!stateDumpFile.empty()) {
        registerExitCallback([this]() { dumpStateOnce(); });
        DPRINTF(FIM, "Registered exit callback for state dump: %s\n",
                stateDumpFile.c_str());
    }

    // At simulation end, flush the target cache so any
    // FIM ECC fault record still resident (line was never read OR
    // never evicted during workload runtime) hits the eviction hook
    // and surfaces latent_clean / latent_dirty. Without this, small
    // workloads (fibonacci, mmult) that exit before the cache LRU
    // evicts the corrupted line produce no observable verdict at all,
    // even though the model is correctly engaged.
    if (faultType == "cache" && targetCache) {
        registerExitCallback([this]() {
            inform("FIM-ECC end-of-sim drain of fault map");
            targetCache->fimDrainEccFaults();
        });
    }

    // Parallel drain for the tag-array shadow map. Same
    // rationale - workloads that exit before touching the corrupted
    // cache set produce zero verdict markers; drain at exit so any
    // unconsumed tag fault surfaces as latent_unconsumed.
    if (faultType == "cache_tag_parity" && targetCache) {
        registerExitCallback([this]() {
            inform("FIM-TAG end-of-sim drain of tag fault map");
            BaseTags *tags = targetCache->getTags();
            if (tags) {
                tags->fimDrainTagFaults();
            }
        });
    }
}

/* ================================================================
 * Instruction commit callback
 *
 * Called on every committed instruction via ppRetiredInsts probe.
 * Handles warmup phase, then triggers injection at the target count.
 * ================================================================ */

void
FIMController::onInstCommit(const uint64_t &val)
{
    // The window ended at the exit marker (exitAtPc); the instructions
    // MinorCPU retires after it in the same commit group are outside it.
    if (windowClosed)
        return;

    // Reapply permanent fault on every instruction commit
    if (injected && permanentFault && permanentFaultState.active) {
        reapplyPermanentFault();
        return;
    }

    if (injected)
        return;

    // committedInsts is the ABSOLUTE retired-instruction count, the
    // same clock the Python faultlist draws inject_at from (golden trace
    // icounts) and the same number injections.csv prints. Warmup only
    // GATES injection; it never rebases the clock (rebasing would land
    // every injection warmup_instructions later than the CSV says, or
    // never on a short benchmark).
    committedInsts++;
    if (!warmupComplete) {
        if (committedInsts >= warmupInstructions) {
            warmupComplete = true;
            DPRINTF(FIM, "Warmup complete after %lu instructions\n",
                    warmupInstructions);
        } else {
            return;
        }
    }

    if (committedInsts >= injectAtInstruction && !injectAttempted) {
        injectAttempted = true;
        DPRINTF(FIM, "Injection trigger at instruction %lu (target=%lu)\n",
                committedInsts, injectAtInstruction);
        injectFault();
    }
}

/* ================================================================
 * PC commit callback - computation-window probes
 *
 * Called on every committed instruction WITH ITS PC via the
 * RetiredInstsPC probe point. Snapshots committedInsts the first
 * time the PC equals fimInitAddr / fimExitAddr.
 *
 * Invariants (documented):
 *   - First-hit wins. If fim_init is called twice (which the SE
 *     stubs disallow but defensive code is cheap), only the first
 *     icount is recorded - keeps the bound monotonic.
 *   - This handler is a fast path. The PC match + ICOUNT_UNSET check
 *     short-circuits on every other instruction, so the cost is one
 *     compare per commit when the snapshot is already taken.
 *   - Reads BaseCPU::baseStats.numInsts.value() (gem5's stock commit
 *     counter) at probe time, not FIMController::committedInsts:
 *     that counter is only mutated inside onInstCommit, which is
 *     gated on enabled=true and not installed for golden runs
 *     (enabled=false), so it would read 0 there. For the same reason
 *     this handler has no warmup guard (warmupComplete never flips in
 *     golden mode). Reading the CPU stat decouples the observability
 *     path from the injection state machine.
 * ================================================================ */

void
FIMController::onInstCommitPC(const Addr &pc)
{
    // No `if (!warmupComplete) return;` guard here.
    // warmupComplete is only flipped inside onInstCommit, which is
    // not installed for golden runs. The PC probe is observability-
    // only - it must fire regardless of injection state.

    const uint64_t now = cpu->baseStats.numInsts.value();

    if (fimInitAddr != 0 && pc == fimInitAddr &&
            fimInitIcount == ICOUNT_UNSET) {
        fimInitIcount = now;
        DPRINTF(FIM, "fim_init observed at numInsts=%lu (pc=0x%016lx)\n",
                fimInitIcount, pc);
    }
    if (fimExitAddr != 0 && pc == fimExitAddr &&
            fimExitIcount == ICOUNT_UNSET) {
        fimExitIcount = now;
        fimExitA0 = static_cast<int64_t>(
            cpu->getContext(0)->getReg(RiscvISA::intRegClass[10]));
        fimExitA0Valid = true;
        DPRINTF(FIM, "fim_exit observed at numInsts=%lu (pc=0x%016lx, "
                "a0=%ld)\n", fimExitIcount, pc, fimExitA0);
    }
    for (const Poke &poke : pokes) {
        if (pc == poke.pc)
            applyPoke(poke);
    }
    if (exitAtPc != 0 && pc == exitAtPc && !exitAtPcDone) {
        exitAtPcDone = true;
        // Close the window here, inside the commit group: exitSimLoopNow
        // only queues the exit, and a multi-issue CPU may retire
        // another instruction first. No fault lands after this commit and
        // the state is captured now, so a later commit cannot change it.
        windowClosed = true;
        dumpStateOnce();
        inform("FIMController: exit_at_pc 0x%lx committed at numInsts=%lu",
               pc, now);
        exitSimLoopNow("fim_exit_at_pc");
    }
}

void
FIMController::dumpStateOnce()
{
    if (stateDumped || stateDumpFile.empty())
        return;
    stateDumped = true;
    dumpState();
}

/* A data update of the target cache (gem5's "Data Update" probe: a
 * store, an atomic, a fill, a writeback into the line, an invalidation).
 * Installed once a cache fault is written. Any update of the flipped line
 * before the window closes means the flipped byte may have been
 * overwritten (a store of the same value leaves no trace in the byte),
 * so the fault is no longer reported resident: a latent class needs the
 * evidence that the line was left untouched. This is the cache ECC
 * shadow map's write-scrub rule (BaseCache::handleFimEccWriteScrub). */
void
FIMController::onCacheDataUpdate(const BaseCache::DataUpdate &update)
{
    noteWriteToFaultLine(update.addr, targetCache->getBlockSize());
}

/* A write of [addr, addr + size) while the window is open. If it touches
 * the flipped line, the flip may be gone. Every writer the controller
 * cannot see through the cache's probe reports here too: a --poke is a
 * functional write (BaseCache::functionalAccess writes the block without
 * updateBlockData, so no Data Update fires). */
void
FIMController::noteWriteToFaultLine(Addr addr, uint64_t size)
{
    if (windowClosed || !faultBlk || size == 0)
        return;
    const Addr lineEnd = faultBlkAddr + targetCache->getBlockSize();
    if (addr < lineEnd && addr + size > faultBlkAddr)
        faultLineWritten = true;
}

namespace
{

class CacheDataUpdateListener
    : public ProbeListenerArgBase<BaseCache::DataUpdate>
{
  public:
    CacheDataUpdateListener(FIMController *fim, ProbeManager *pm)
        : ProbeListenerArgBase<BaseCache::DataUpdate>(pm, "Data Update"),
          fim(fim)
    {}
    void
    notify(const BaseCache::DataUpdate &update) override
    {
        fim->onCacheDataUpdate(update);
    }

  private:
    FIMController *fim;
};

} // anonymous namespace

void
FIMController::applyPoke(const Poke &poke)
{
    // Through the CPU's own functional port: the write lands in whichever
    // cache holds the line (and memory), so no stale copy is left behind.
    // The address is physical (no translation).
    ThreadContext *tc = cpu->getContext(0);
    PortProxy proxy(tc, cpu->system->cacheLineSize());
    uint64_t le = htole(poke.value);
    proxy.writeBlob(poke.addr, &le, poke.size);
    noteWriteToFaultLine(poke.addr, poke.size);
}

/* ================================================================
 * Fault injection dispatch
 * ================================================================ */

void
FIMController::injectFault()
{
    if (faultType == "register") {
        injectRegisterFault();
    } else if (faultType == "cache") {
        injectCacheFault();
    } else if (faultType == "memory") {
        injectMemoryFault();
    } else if (faultType == "dram") {
        injectDramFault();
    } else if (faultType == "nvm_tags") {
        injectNvmTags();
    } else if (faultType == "phys_reg" || faultType == "rename_map" ||
               faultType == "cache_tag" || faultType == "cache_tag_parity" ||
               faultType == "coherence" ||
               faultType == "rob" || faultType == "lsq" ||
               faultType == "branch_pred" || faultType == "tlb") {
        injectUltraFault();
    } else if (faultType == "ruby_mshr" || faultType == "ruby_tbe" ||
               faultType == "ruby_directory" ||
               faultType == "ruby_message_buffer") {
        injectRubyControllerFault();
    }
}

/* ================================================================
 * Ruby coherence subsystem injection
 *
 * Maps the four ruby_* target types onto AbstractController's
 * existing public functional* hooks, which SLICC autogen wires for
 * us:
 *   - ruby_mshr / ruby_tbe:
 *       AbstractController::functionalRead(addr, pkt) ->
 *         (autogen) looks up TBE for addr in m_TBEs_ptr,
 *         returns (*tbe).m_DataBlk if in-flight, else cache line.
 *       FlipByte. Then functionalWrite(addr, pkt) writes back.
 *       The "MSHR" naming follows the classic-cache vocabulary;
 *       in Ruby MESI_Two_Level the structurally-equivalent state
 *       lives in the TBE table.
 *   - ruby_directory:
 *       Walk every controller whose machineID type is
 *       MachineType_Directory; same functionalRead/Write path on
 *       the directory state.
 *   - ruby_message_buffer:
 *       AbstractController::functionalWriteBuffers(pkt) ->
 *         (autogen) walks every MessageBuffer the controller owns
 *         and rewrites any in-flight message whose address matches.
 *
 * rubyTargetAddr (Param ruby_target_addr) names the address whose
 * in-flight state we want to flip - in coherence_pingpong this is
 * the shared volatile uint64_t. When zero, we pick the first
 * registered controller and walk its functionalWriteBuffers
 * without an address constraint.
 * ================================================================ */

void
FIMController::injectRubyControllerFault()
{
    fatal_if(rubySystem == nullptr,
        "FIMController: ruby_* target '%s' selected but "
        "ruby_system Param is NULL. fim_inject_ruby.py must "
        "wire system.fault_injector.ruby_system = system.ruby.",
        faultType.c_str());

    const auto &ctrls = rubySystem->getControllers();
    fatal_if(ctrls.empty(),
        "FIMController: RubySystem has no registered controllers. "
        "Did Ruby.create_system() run before construction?");

    // Allocate a one-block scratch buffer for functionalRead/Write.
    // Ruby block size is whatever RubySystem reports.
    const uint32_t block_bytes = ruby::RubySystem::getBlockSizeBytes();
    std::vector<uint8_t> buf(block_bytes, 0);

    // Build the address we're going to inject on. Zero is a sentinel
    // meaning "no benchmark-side target picked"; we refuse rather
    // than crashing on a zero-address Packet (Ruby's directory has
    // no mapping at 0 when mem_range starts at 0x80000000).
    Addr addr = rubyTargetAddr;
    fatal_if(addr == 0,
        "FIMController: ruby_* target '%s' requires "
        "ruby_target_addr to be set to the benchmark address whose "
        "TBE/MessageBuffer state to flip (e.g. pingpong_var). "
        "Pass it via fim_inject_ruby.py --ruby-target-addr 0x... .",
        faultType.c_str());

    // The Python side resolves ruby_target_addr from the ELF symbol table,
    // i.e. a VIRTUAL address, but Ruby controllers are keyed by PHYSICAL
    // block address. Under SE mode the process page table maps VAs to
    // whatever physical pages gem5 handed out (VA 0x80000000 -> PA 0x0
    // in the 2-hart run), so probing by VA hits the wrong physical
    // line. Translate through the process
    // page table, exactly as the memory injector and the observable
    // dump do via SETranslatingPortProxy. Full-system (identity or
    // MMU-managed) is not a supported Ruby target yet; refuse rather
    // than guess.
    {
        ThreadContext *tc = cpu->getContext(0);
        Process *proc = tc ? tc->getProcessPtr() : nullptr;
        fatal_if(proc == nullptr,
            "FIMController: ruby_* injection needs an SE-mode process "
            "page table to translate ruby_target_addr=0x%lx", addr);
        Addr paddr = 0;
        if (!proc->pTable->translate(addr, paddr)) {
            warn("FIMController: ruby_* target VA 0x%lx is not mapped in "
                 "the process page table at instruction %lu; injection "
                 "NOT performed, report not written.", addr, committedInsts);
            return;
        }
        DPRINTF(FIM, "Ruby target VA 0x%lx -> PA 0x%lx\n", addr, paddr);
        addr = paddr;
    }

    // Build a Packet for functionalRead/Write. Block-aligned per
    // gem5's functional access contract.
    Addr block_addr = addr & ~(static_cast<Addr>(block_bytes) - 1);
    RequestPtr req = std::make_shared<Request>(
        block_addr, block_bytes, 0, Request::funcRequestorId);

    PacketPtr read_pkt = new Packet(req, MemCmd::ReadReq);
    read_pkt->dataStatic(buf.data());

    bool found_state = false;
    ruby::AbstractController *chosen = nullptr;

    // Pick the controller. ruby_directory restricts to directory
    // machines; the cache-side fault types (ruby_tbe / ruby_mshr /
    // ruby_message_buffer) must SKIP directory machines: TBE/MSHR
    // transaction state lives in the L1/L2 controllers, and
    // getControllers() lists the Directory first, so an
    // accept-anything loop would land every cache-side injection on
    // the Directory's stale memory-side copy (original_value 0x0 on
    // every row).
    // MachineType enum values differ per protocol; string-compare the
    // machineID type name to stay protocol-portable.
    std::vector<ruby::AbstractController *> candidates;
    for (auto *ctrl : ctrls) {
        if (ctrl == nullptr) continue;
        std::stringstream ss;
        ss << ctrl->getMachineID();
        const bool is_dir =
            ss.str().find("Directory") != std::string::npos;
        if (faultType == "ruby_directory") {
            if (!is_dir) continue;
        } else if (is_dir) {
            continue;
        }
        candidates.push_back(ctrl);
    }
    fatal_if(candidates.empty(),
        "FIMController: no matching controller for fault_type '%s' "
        "in a %zu-controller RubySystem.",
        faultType.c_str(), ctrls.size());

    if (faultType == "ruby_tbe" || faultType == "ruby_mshr") {
        // The SLICC-autogen functionalRead on a cache-side
        // controller dereferences getCacheEntry(addr) unconditionally
        // when no TBE exists, and segfaults when the line is not
        // resident. getAccessPermission() is the
        // protocol-portable predicate: every autogen null-checks both
        // the TBE table and the cache entry before answering, and
        // returns NotPresent when neither holds the block. Walk the
        // cache-side candidates and take the first holder.
        for (auto *ctrl : candidates) {
            const auto perm = ctrl->getAccessPermission(block_addr);
            // NotPresent: no TBE and no entry (functionalRead would
            // segfault). Invalid: an entry exists but the line is in I
            // (a stale copy the protocol will never read again); the
            // 2-hart handoff campaign showed every pick landing on
            // L1Cache-0's stale copy while L1Cache-1 owned the line,
            // 36/36 masked. Only a readable/writable/busy holder counts.
            if (perm != ruby::AccessPermission_NotPresent &&
                perm != ruby::AccessPermission_Invalid) {
                chosen = ctrl;
                break;
            }
        }
        if (chosen == nullptr) {
            warn("FIMController: %s at addr=0x%lx: no cache-side "
                 "controller holds block 0x%lx (no TBE, not resident) "
                 "at instruction %lu. No state to flip; injection NOT "
                 "performed, report not written.",
                 faultType.c_str(), addr, block_addr, committedInsts);
            delete read_pkt;
            return;
        }
    } else {
        chosen = candidates.front();
    }

    // For ruby_message_buffer we use functionalWriteBuffers directly;
    // the buffer walk needs the packet to carry a write command and
    // the new (flipped) data. For mshr/tbe/directory we first
    // functionalRead the address then write back the flipped block.
    uint64_t original_word = 0;
    uint64_t faulty_word = 0;

    if (faultType == "ruby_message_buffer") {
        // Walk in-flight message buffers. Without a real address +
        // current-payload read, this is most-honest as a "scribble
        // a fresh byte through the buffers" - the autogen's
        // functionalWrite returns count of buffers that took the
        // write, so we can report whether any in-flight message
        // matched our target_addr.
        PacketPtr wr_pkt = new Packet(req, MemCmd::WriteReq);
        // Use buf as-is (zeroed) with one bit set as the fault mask.
        // Seeded per injection, as in injectCacheFault.
        random_mt.init(static_cast<uint32_t>(injectAtInstruction));
        int byte_off = random_mt.random<int>(0, block_bytes - 1);
        buf[byte_off] = static_cast<uint8_t>(faultMask & 0xff);
        wr_pkt->dataStatic(buf.data());
        int writes = chosen->functionalWriteBuffers(wr_pkt);
        found_state = (writes > 0);
        original_word = 0;
        faulty_word = buf[byte_off];
        delete wr_pkt;
        delete read_pkt;
    } else {
        // mshr / tbe / directory: read, flip, write. Single chosen
        // controller (first eligible non-Directory for cache-side
        // types; the Directory for ruby_directory). A holder-walk
        // across controllers was attempted to reach at-rest lines that
        // reside in a level other than `chosen`, but the SLICC-autogen
        // functionalRead dereferences unconditionally and segfaults
        // when a controller has no mapping for block_addr - so the
        // walk is unsafe without a per-protocol "holds this block?"
        // predicate. Deferred to the metadata-injector follow-on; today
        // only the chosen controller is probed (pre-existing contract).
        chosen->functionalRead(block_addr, read_pkt);
        int byte_off = (addr - block_addr) & (block_bytes - 1);
        uint8_t original_byte = buf[byte_off];
        original_word = original_byte;
        uint8_t flipped = applyFaultModelByte(
            original_byte, static_cast<uint8_t>(faultMask & 0xff));
        buf[byte_off] = flipped;
        faulty_word = flipped;

        PacketPtr wr_pkt = new Packet(req, MemCmd::WriteReq);
        wr_pkt->dataStatic(buf.data());
        int writes = chosen->functionalWrite(block_addr, wr_pkt);
        found_state = (writes > 0);
        delete wr_pkt;
        delete read_pkt;
    }

    if (found_state) {
        injected = true;
        stats.faultsInjected++;
        stats.instrAtInjection = committedInsts;
        stats.tickAtInjection = curTick();

        std::stringstream desc;
        desc << faultType << "@" << std::hex << addr
             << " (controller " << chosen->getMachineID() << ")";
        writeReport(desc.str(), original_word, faulty_word);

        DPRINTF(FIM,
            "Ruby injection: type=%s addr=0x%lx ctrl=%s "
            "original=0x%lx faulty=0x%lx\n",
            faultType.c_str(), addr,
            desc.str().c_str(), original_word, faulty_word);
    } else {
        warn("FIMController: ruby_* injection at addr=0x%lx hit "
             "no live state on controller. Injection counted as a "
             "miss; report not written.",
             addr);
    }
}

/* ================================================================
 * Register fault injection
 *
 * Reads the target register via ThreadContext, applies the fault
 * model (XOR / AND-NOT / OR), and writes back. For O3CPU this
 * triggers squashFromTC() for pipeline consistency.
 * ================================================================ */

void
FIMController::injectRegisterFault()
{
    ThreadContext *tc = cpu->getContext(0);

    auto intIt = intRegMap.find(targetName);
    auto floatIt = floatRegMap.find(targetName);

    if (intIt != intRegMap.end()) {
        // Integer register injection
        RegId regId = RiscvISA::intRegClass[intIt->second];
        RegVal original = tc->getReg(regId);
        RegVal faulty = applyFaultModel(original, faultMask);
        tc->setReg(regId, faulty);

        DPRINTF(FIM, "Register injection: %s (int x%d) "
                "original=0x%016lx faulty=0x%016lx mask=0x%016lx "
                "model=%s inst=%lu\n",
                targetName, intIt->second, original, faulty,
                faultMask, faultModel, committedInsts);

        injected = true;
        stats.faultsInjected++;
        stats.instrAtInjection = committedInsts;
        stats.tickAtInjection = curTick();

        // Store for permanent fault reapplication
        if (permanentFault) {
            permanentFaultState.targetType = "register";
            permanentFaultState.targetName = targetName;
            permanentFaultState.mask = faultMask;
            permanentFaultState.regIndex = intIt->second;
            permanentFaultState.isFloat = false;
            permanentFaultState.active = true;
        }

        writeReport(targetName, original, faulty);

    } else if (floatIt != floatRegMap.end()) {
        // Float register injection
        RegId regId = RiscvISA::floatRegClass[floatIt->second];
        RegVal original = tc->getReg(regId);
        RegVal faulty = applyFaultModel(original, faultMask);
        tc->setReg(regId, faulty);

        DPRINTF(FIM, "Register injection: %s (float f%d) "
                "original=0x%016lx faulty=0x%016lx mask=0x%016lx "
                "model=%s inst=%lu\n",
                targetName, floatIt->second, original, faulty,
                faultMask, faultModel, committedInsts);

        injected = true;
        stats.faultsInjected++;
        stats.instrAtInjection = committedInsts;
        stats.tickAtInjection = curTick();

        // Store for permanent fault reapplication
        if (permanentFault) {
            permanentFaultState.targetType = "register";
            permanentFaultState.targetName = targetName;
            permanentFaultState.mask = faultMask;
            permanentFaultState.regIndex = floatIt->second;
            permanentFaultState.isFloat = true;
            permanentFaultState.active = true;
        }

        writeReport(targetName, original, faulty);
    }
}

/* ================================================================
 * Cache fault injection
 *
 * Iterates over cache blocks to find valid entries, selects one
 * at random, and corrupts a random byte within the block.
 * ================================================================ */

void
FIMController::injectCacheFault()
{
    // Access cache tags via getTags() (requires BaseCache patch,
    // see fim_cache_access.hh for details)
    BaseTags *cacheTags = targetCache->getTags();
    unsigned blkSize = targetCache->getBlockSize();

    // Whatever is left to draw (the line, the byte) comes from a stream
    // seeded per injection, as the memory fallback's is: random_mt starts
    // from the same seed in every gem5 process, so without this every
    // injection of a campaign picked the same few cells.
    random_mt.init(static_cast<uint32_t>(injectAtInstruction));

    CacheBlk *targetBlk = nullptr;
    // Lines valid at the injection, when the line was picked among them.
    size_t validCount = 0, lineCount = 0;
    if (cacheAddr != 0) {
        // The line holding this physical address, if the cache has it.
        targetBlk = cacheTags->findBlock(cacheAddr, false);
        if (targetBlk == nullptr || !targetBlk->isValid()) {
            warn("FIMController: cache holds no line for address %#x at "
                 "instruction %lu; injection NOT performed.",
                 cacheAddr, committedInsts);
            return;
        }
    } else if (cacheSet >= 0 && cacheWay >= 0) {
        // Explicit slot. The Python side validated the
        // range against the cache geometry; a slot out of range writes no
        // report, so the row is an infrastructure failure.
        auto *entry = cacheTags->findBlockBySetAndWay(cacheSet, cacheWay);
        targetBlk = static_cast<CacheBlk *>(entry);
        if (targetBlk == nullptr) {
            warn("FIMController: requested cache slot set=%d way=%d is "
                 "out of range at instruction %lu; injection NOT performed.",
                 cacheSet, cacheWay, committedInsts);
            return;
        }
        if (!targetBlk->isValid()) {
            // The upset hits a line that holds nothing: its valid bit is
            // clear, nothing reads the cell, and the next fill overwrites
            // it. The fault happened and has no effect, so it is reported
            // and the run is classified by its output.
            int offset = (cacheByte >= 0 && (unsigned)cacheByte < blkSize)
                ? cacheByte : random_mt.random<int>(0, blkSize - 1);
            uint8_t original = targetBlk->data ? targetBlk->data[offset] : 0;
            uint8_t faulty = applyFaultModelByte(
                original, static_cast<uint8_t>(faultMask & 0xFF));
            inform("FIM cache flip in an invalid line set=%d way=%d "
                   "offset=%d inst=%d", cacheSet, cacheWay, offset,
                   committedInsts);
            injected = true;
            stats.faultsInjected++;
            stats.instrAtInjection = committedInsts;
            stats.tickAtInjection = curTick();
            writeReport("cache[set=" + std::to_string(cacheSet) +
                        ",way=" + std::to_string(cacheWay) +
                        ",off=" + std::to_string(offset) + ",invalid]",
                        original, faulty);
            return;
        }
    } else {
        // Collect pointers to all valid blocks
        std::vector<CacheBlk*> validBlocks;
        cacheTags->forEachBlk([&](CacheBlk &blk) {
            lineCount++;
            if (blk.isValid()) {
                validBlocks.push_back(&blk);
            }
        });

        if (validBlocks.empty()) {
            warn("FIMController: no valid cache blocks found for injection");
            return;
        }

        // The campaign's pick, else a draw. forEachBlk walks the array in
        // the same order every time, so the pick names the same line for
        // the same cache state.
        validCount = validBlocks.size();
        size_t idx = cacheValidPick >= 0
            ? static_cast<size_t>(cacheValidPick) % validCount
            : static_cast<size_t>(
                  random_mt.random<int>(0, validCount - 1));
        targetBlk = validBlocks[idx];
        inform("FIM cache valid-line pick %d of %d valid lines inst=%d",
               (int)idx, (int)validCount, committedInsts);
    }

    if (!targetBlk->data) {
        warn("FIMController: selected cache block has no data array");
        return;
    }

    // Byte offset within the block: the one asked for, else random
    int offset = (cacheByte >= 0 && (unsigned)cacheByte < blkSize)
        ? cacheByte : random_mt.random<int>(0, blkSize - 1);

    uint8_t original = targetBlk->data[offset];
    const uint8_t rawMask = static_cast<uint8_t>(faultMask & 0xFF);
    uint8_t mask = rawMask;
    if (rawMask == 0) {
        warn("FIMController: fault mask 0x%016lx has no bit in the byte "
             "of a cache fault; injection NOT performed.", faultMask);
        return;
    }

    // The shadow map only knows XOR, so fold the fault MODEL into the
    // mask the shadow map applies. bit_flip keeps the raw mask;
    // stuck_at_0 clears only the masked bits that are currently 1;
    // stuck_at_1 sets only the masked bits that are currently 0. The
    // report's faulty value is then original ^ mask, exactly the byte
    // the ECC decode will present.
    //
    // A check-bit fault keeps the raw mask under every model. The model
    // does not store the check bits, so their value is unknown, and the
    // data byte says nothing about them: a stuck-at there counts as one
    // that changes every bit of the mask.
    if (!checkBitFault) {
        mask = static_cast<uint8_t>(
            original ^ applyFaultModelByte(original, rawMask));
    }
    if (mask == 0) {
        // A stuck-at whose bits already hold the value. The fault happened
        // and has no effect, as on a register, a memory word or an invalid
        // line: report it, leave the array and the shadow map alone.
        inform("FIM cache %s without effect set=%d way=%d offset=%d "
               "original=0x%02x inst=%d", faultModel,
               targetBlk->getSet(), targetBlk->getWay(), offset,
               (unsigned)original, committedInsts);
        injected = true;
        stats.faultsInjected++;
        stats.instrAtInjection = committedInsts;
        stats.tickAtInjection = curTick();
        writeReport("cache[set=" + std::to_string(targetBlk->getSet()) +
                    ",way=" + std::to_string(targetBlk->getWay()) +
                    ",off=" + std::to_string(offset) +
                    (validCount
                        ? ",valid=" + std::to_string(validCount) + "/" +
                          std::to_string(lineCount)
                        : std::string()) + "]",
                    original, original);
        return;
    }

    // No ECC on the array (the default, and the XuanTie C906 L1): the
    // upset is in the SRAM cell, so flip the byte in blk->data itself.
    // Every later read of that byte sees it; a write to that byte
    // overwrites it, a write to any other byte of the line leaves it; a
    // clean eviction drops it; a dirty writeback carries it to the next
    // level. Policy "none" is a level without ECC, also when
    // cache_ecc_enabled protects another one.
    const bool eccOff = !checkBitFault &&
        (cacheEccPolicy == "none" ||
         (cacheEccPolicy.empty() && !cacheEccEnabled));
    if (eccOff) {
        Addr blkAddr = targetCache->fimGetBlockAddr(targetBlk);
        bool dirtyAtInj = targetBlk->isSet(CacheBlk::DirtyBit);
        targetBlk->data[offset] ^= mask;
        faultBlk = targetBlk;
        faultBlkAddr = blkAddr;
        faultOffset = offset;
        faultByte = targetBlk->data[offset];
        faultDirtyAtInj = dirtyAtInj;
        faultLineWritten = false;
        if (!faultLineListener) {
            faultLineListener = new CacheDataUpdateListener(
                this, targetCache->getProbeManager());
        }
        inform("FIM cache in-place flip blkAddr=%#x set=%d way=%d "
               "offset=%d original=%#04x mask=%#04x dirty=%d inst=%d",
               blkAddr, targetBlk->getSet(), targetBlk->getWay(), offset,
               (unsigned)original, (unsigned)mask, (int)dirtyAtInj,
               committedInsts);
        injected = true;
        stats.faultsInjected++;
        stats.instrAtInjection = committedInsts;
        stats.tickAtInjection = curTick();
        writeReport("cache[set=" + std::to_string(targetBlk->getSet()) +
                    ",way=" + std::to_string(targetBlk->getWay()) +
                    ",off=" + std::to_string(offset) +
                    (validCount
                        ? ",valid=" + std::to_string(validCount) + "/" +
                          std::to_string(lineCount)
                        : std::string()) + "]",
                    original, (uint64_t)(original ^ mask));
        return;
    }

    // Shadow-map injection. The byte is NOT written to
    // blk->data here. We register a fault record with BaseCache; the
    // ECC decode oracle runs at the NEXT read on this block in
    // satisfyRequest(), and the eviction hooks in invalidateBlock /
    // writebackBlk surface latent_clean / latent_dirty when the line
    // leaves without ever being read.
    //
    // An in-place write undone at once by a synchronous ECC oracle
    // would be a counter, not a model: undone inside the same C++
    // frame, no other SimObject would ever observe the corruption.
    Addr blkAddr = targetCache->fimGetBlockAddr(targetBlk);
    bool dirtyAtInj = targetBlk->isSet(CacheBlk::DirtyBit);
    targetCache->registerFimEccFault(blkAddr, (unsigned)offset, mask,
                                     /*is_check_bit=*/checkBitFault,
                                     dirtyAtInj,
                                     cacheEccEnabled,
                                     cacheEccScope,
                                     cacheEccPolicy);

    DPRINTF(FIM, "Cache injection (13b shadow-map): set=%d way=%d "
            "offset=%d original=0x%02x mask=0x%02x dirty=%d "
            "ecc_enabled=%d scope=%s inst=%lu\n",
            targetBlk->getSet(), targetBlk->getWay(), offset,
            original, mask, (int)dirtyAtInj, (int)cacheEccEnabled,
            cacheEccScope.c_str(), committedInsts);

    injected = true;
    stats.faultsInjected++;
    stats.instrAtInjection = committedInsts;
    stats.tickAtInjection = curTick();

    // The writeReport here records the INJECTION event. ECC outcomes
    // (corrected / detected / latent_clean / latent_dirty) are
    // surfaced by BaseCache via its own inform()/DPRINTF channel and
    // parsed by the producer downstream.
    writeReport("cache[set=" + std::to_string(targetBlk->getSet()) +
                ",way=" + std::to_string(targetBlk->getWay()) +
                ",off=" + std::to_string(offset) + "]",
                original, (uint64_t)(original ^ mask));
}

/* ================================================================
 * Memory fault injection
 *
 * Two modes, selected by the `targetName` parameter:
 *
 *   1. **Targeted mode** (default): targetName is parsed as
 *      a hex address (e.g. "0x7de68") - the VIRTUAL address of a known
 *      observable variable in the simulated process. We use
 *      SETranslatingPortProxy to walk the page table and corrupt that
 *      exact byte. A random DRAM byte would leave almost every memory
 *      campaign 100% masked regardless of seed.
 *
 *   2. **Random-DRAM fallback**: when targetName is empty, the original
 *      behaviour - pick a uniformly random byte in the full DRAM range
 *      via AbstractMemory::functionalAccess and corrupt it. Useful for
 *      "SEU anywhere in DRAM, what's the masked rate?" experiments.
 *      Python-side faultlist validation (`_validate_faultspec_target`)
 *      rejects garbage strings before they ever reach here, so anything
 *      non-empty that lands in this function is guaranteed to parse.
 * ================================================================ */

void
FIMController::injectMemoryFault()
{
    // Targeted-mode dispatch via SETranslatingPortProxy.
    // targetName is the hex address chosen by the Python faultlist
    // generator (typically an offset inside an observable variable like
    // `volatile uint64_t result[N]`).
    if (!targetName.empty()) {
        Addr target = 0;
        try {
            // stoull handles "0x"/"0X" prefix automatically with base=0.
            target = static_cast<Addr>(std::stoull(targetName, nullptr, 0));
        } catch (const std::exception &e) {
            warn("FIMController: cannot parse memory targetName '%s' as "
                 "an address (%s); skipping injection",
                 targetName.c_str(), e.what());
            return;
        }

        ThreadContext *tc = cpu->getContext(0);
        SETranslatingPortProxy virt_mem(tc, SETranslatingPortProxy::Always);

        // Read-modify-write exactly the bytes of the fault: faultSize
        // (the campaign's memory_access_size), little-endian. Without
        // --fault-size the legacy 8-byte word is kept, so a launcher that
        // predates it gets the behavior it was written against.
        const int bytes = memoryFaultBytes();
        uint8_t buf[8] = {0};
        virt_mem.readBlob(target, buf, bytes);
        uint64_t original = 0;
        for (int i = 0; i < bytes; i++) original |= ((uint64_t)buf[i]) << (i * 8);

        uint64_t faulty = applyFaultModel(original, faultMask);

        for (int i = 0; i < bytes; i++) buf[i] = (uint8_t)((faulty >> (i * 8)) & 0xFF);
        virt_mem.writeBlob(target, buf, bytes);

        DPRINTF(FIM, "Memory injection (targeted): vaddr=0x%016lx "
                "bytes=%d original=0x%016lx faulty=0x%016lx mask=0x%016lx "
                "model=%s inst=%lu\n",
                target, bytes, original, faulty, faultMask,
                faultModel, committedInsts);

        injected = true;
        stats.faultsInjected++;
        stats.instrAtInjection = committedInsts;
        stats.tickAtInjection = curTick();

        writeReport("mem[0x" + csprintf("%016lx", target) + "]",
                    original, faulty);
        return;
    }

    // Random-DRAM fallback - kept for backward compatibility with any
    // workflow that wants "anywhere-in-DRAM" semantics.
    // Re-seed random_mt with the per-injection
    // anchor (injectAtInstruction) so different rows in a single
    // campaign pick distinct addresses. Without this, every gem5
    // subprocess starts with the same seed and every random-DRAM
    // injection lands on the identical byte - making the
    // "anywhere-in-DRAM" semantics a lie. The campaign-layer
    // faultlist already varies inject_at_instr per row using the
    // Python PRNG seeded by fim.yaml, so this gives us per-row
    // address variation without exposing a new CLI flag.
    random_mt.init(static_cast<uint32_t>(injectAtInstruction));

    AddrRange range = mem->getAddrRange();
    Addr start = range.start();
    Addr size = range.size();

    if (size == 0) {
        warn("FIMController: memory range is empty, cannot inject");
        return;
    }

    // A word of the fault's bytes, aligned to them, anywhere in the range.
    // pad is how far the first aligned address lies past start; the count
    // is taken from size, never from an end minus an address, so a range
    // too short to hold one whole aligned word holds none instead of
    // wrapping to a huge count.
    const int bytes = memoryFaultBytes();
    const Addr width = static_cast<Addr>(bytes);
    const Addr pad = (width - start % width) % width;
    const Addr words = size > pad ? (size - pad) / width : 0;
    if (words == 0) {
        warn("FIMController: memory range holds no %d-byte word, cannot "
             "inject", bytes);
        return;
    }
    Addr target = start + pad + random_mt.random<Addr>(0, words - 1) * width;

    uint8_t buf[8] = {0};
    auto req = std::make_shared<Request>(target, bytes, 0, Request::funcRequestorId);
    PacketPtr pkt = new Packet(req, MemCmd::ReadReq);
    pkt->dataStatic(buf);
    mem->functionalAccess(pkt);

    uint64_t original = 0;
    for (int i = 0; i < bytes; i++) original |= ((uint64_t)buf[i]) << (i * 8);
    uint64_t faulty = applyFaultModel(original, faultMask);
    for (int i = 0; i < bytes; i++) buf[i] = (uint8_t)((faulty >> (i * 8)) & 0xFF);

    // Write back the corrupted word
    pkt->cmd = MemCmd::WriteReq;
    mem->functionalAccess(pkt);
    delete pkt;

    DPRINTF(FIM, "Memory injection (random fallback): paddr=0x%016lx "
            "bytes=%d original=0x%016lx faulty=0x%016lx mask=0x%016lx "
            "model=%s inst=%lu\n",
            target, bytes, original, faulty, faultMask, faultModel,
            committedInsts);

    injected = true;
    stats.faultsInjected++;
    stats.instrAtInjection = committedInsts;
    stats.tickAtInjection = curTick();

    writeReport("mem[0x" + csprintf("%016lx", target) + "]",
                original, faulty);
}

/* ================================================================
 * NVM-resident tag store fault target ("nvm_tags")
 *
 * Requires the memory handle to be an NVMainMemory with its
 * tag store enabled (fim_inject_ruby.py wires system.mem_ctrls[0]).
 * Toggles a random resident line's S<->M state; the effect surfaces
 * downstream as a dirty_eviction delta vs the unfaulted baseline
 * (M->S drops a writeback) or a fabricated writeback (S->M).
 * Report encodes (line << 2) | state for original and faulty.
 * ================================================================ */

void
FIMController::injectNvmTags()
{
    auto *nvm = dynamic_cast<NVMainMemory *>(mem);
    fatal_if(!nvm, "nvm_tags injection requires --mem-type=NVMainMemory "
                   "(fim_inject_ruby.py wires it from system.mem_ctrls)");

    uint64_t origEnc = 0, newEnc = 0;
    if (!nvm->NvmTagFaultInjectDeterministic(
                committedInsts ? committedInsts : 1,
                faultMask ? faultMask : 1,
                origEnc, newEnc)) {
        warn("FIMController: nvm_tags injection found no resident "
             "lines (empty tag store)");
        return;
    }

    injected = true;
    stats.faultsInjected++;
    stats.instrAtInjection = committedInsts;
    stats.tickAtInjection = curTick();

    const uint64_t line = origEnc >> 2;
    const char *stateName = [](uint64_t st) {
        return st == 2 ? "M" : "S";
    }(origEnc & 3);
    const char *newStateName = [](uint64_t st) {
        return st == 2 ? "M" : "S";
    }(newEnc & 3);

    std::stringstream desc;
    desc << "nvm_tags[line=" << csprintf("%012llx", line)
         << ";" << stateName << "->" << newStateName << "]";
    writeReport(desc.str(), origEnc, newEnc);

    DPRINTF(FIM, "nvm_tags: line %#llx %s -> %s\n",
            (unsigned long long)line, stateName, newStateName);
}

/* ================================================================
 * Fault model application
 * ================================================================ */

uint64_t
FIMController::applyFaultModel(uint64_t original, uint64_t mask) const
{
    if (faultModel == "bit_flip") {
        return original ^ mask;
    } else if (faultModel == "stuck_at_0") {
        return original & ~mask;
    } else {
        // stuck_at_1
        return original | mask;
    }
}

int
FIMController::memoryFaultBytes() const
{
    if (faultSize > 0)
        return faultSize;
    return targetName.empty() ? 1 : 8;
}

uint8_t
FIMController::applyFaultModelByte(uint8_t original, uint8_t mask) const
{
    if (faultModel == "bit_flip") {
        return original ^ mask;
    } else if (faultModel == "stuck_at_0") {
        return original & ~mask;
    } else {
        // stuck_at_1
        return original | mask;
    }
}

/* ================================================================
 * JSON injection report
 * ================================================================ */

void
FIMController::writeReport(const std::string &targetDesc,
                           uint64_t original, uint64_t faulty) const
{
    if (outputFile.empty())
        return;

    std::ofstream out(outputFile);
    if (!out.is_open()) {
        warn("FIMController: cannot open output file '%s'", outputFile);
        return;
    }

    out << "{\n"
        << "  \"fault_type\": \"" << faultType << "\",\n"
        << "  \"target\": \"" << targetDesc << "\",\n"
        << "  \"fault_model\": \"" << faultModel << "\",\n"
        << "  \"fault_mask\": \"0x"
            << csprintf("%016lx", faultMask) << "\",\n"
        << "  \"mask_source\": \"" << maskSource << "\",\n"
        << "  \"original_value\": \"0x"
            << csprintf("%016lx", original) << "\",\n"
        << "  \"faulty_value\": \"0x"
            << csprintf("%016lx", faulty) << "\",\n";
    // A memory fault states the bytes it read and wrote, so the launcher
    // can tell an injector that honors --fault-size from one that does not.
    if (faultType == "memory")
        out << "  \"fault_size\": " << memoryFaultBytes() << ",\n";
    out << "  \"instruction_count\": " << committedInsts << ",\n"
        << "  \"tick\": " << curTick() << ",\n"
        << "  \"warmup_instructions\": " << warmupInstructions << ",\n"
        << "  \"inject_at_instruction\": " << injectAtInstruction << ",\n"
        // Computation-window anchors. -1 (printed as a giant
        // unsigned via UINT64_MAX) means "never observed" - Python uses
        // this as the sentinel and falls back to stats.txt::numInsts.
        // We emit them always, even when fimInit/ExitAddr were 0, so
        // the JSON schema is stable across with/without-probe runs.
        << "  \"fim_init_icount\": " << fimInitIcount << ",\n"
        << "  \"fim_exit_icount\": " << fimExitIcount << "\n"
        << "}\n";

    out.close();

    DPRINTF(FIM, "Injection report written to %s\n", outputFile);
}

/* ================================================================
 * Tier 3: Ultra Injector dispatch
 *
 * Routes to the appropriate UltraInjector method based on faultType.
 * Requires DerivO3CPU for pipeline-internal targets (phys_reg,
 * rename_map, rob, lsq, branch_pred). Cache/TLB targets work
 * with any CPU model.
 * ================================================================ */

void
FIMController::injectUltraFault()
{
    UltraInjector::InjectionResult result;

    // One attempt per run. The commit-probe keeps firing
    // after a failed injection (committedInsts stays >= target and
    // `injected` is only set on success), so without this guard every
    // remaining instruction re-scans micro-arch state and re-warns --
    // an O(n) retry storm (seen with the TLB target).
    if (ultraAttempted) {
        return;
    }
    ultraAttempted = true;

    // Whatever the target draws (the register, the line, the bit) comes
    // from a stream seeded per injection, as in injectCacheFault:
    // random_mt starts from the same seed in every gem5 process.
    random_mt.init(static_cast<uint32_t>(injectAtInstruction));

    // Derive the physical-address width for targets whose
    // sane flip range depends on it (TLB PPNs). Cache-tag targets
    // self-derive their width via extractTag(). Falls back to 48 bits
    // when no memory handle exists (flagged in reports).
    int pa_bits = 48;
    if (mem) {
        pa_bits = floorLog2(mem->getAddrRange().size());
    }

    if (faultType == "phys_reg") {
        auto *o3cpu = dynamic_cast<o3::CPU*>(cpu);
        fatal_if(!o3cpu, "phys_reg injection requires DerivO3CPU");
        result = UltraInjector::injectPhysRegFile(
            o3cpu, -1, faultMask, faultModel);

    } else if (faultType == "rename_map") {
        auto *o3cpu = dynamic_cast<o3::CPU*>(cpu);
        fatal_if(!o3cpu, "rename_map injection requires DerivO3CPU");
        // TargetName "x0!" is the explicit
        // opt-in that allows corrupting x0's mapping; plain "x0" (and
        // the random draw, which now starts at x1) refuses.
        bool allow_x0 = false;
        std::string reg_name = targetName;
        if (!reg_name.empty() && reg_name.back() == '!') {
            allow_x0 = true;
            reg_name.pop_back();
        }
        auto it = intRegMap.find(reg_name);
        int archIdx = (it != intRegMap.end()) ? it->second :
                      random_mt.random<int>(1, 31);
        result = UltraInjector::injectRenameMap(
            o3cpu, archIdx, /*thread_id=*/0, allow_x0);

    } else if (faultType == "cache_tag") {
        fatal_if(!targetCache, "cache_tag injection requires target_cache");
        result = UltraInjector::injectCacheTag(targetCache, faultMask);

    } else if (faultType == "cache_tag_parity") {
        // Silicon-faithful tag-array parity injection.
        // Registers a shadow-map entry; BaseTags::findBlock applies
        // the parity verdict on the next lookup.
        fatal_if(!targetCache, "cache_tag_parity requires target_cache");
        result = UltraInjector::injectCacheTagShadow(targetCache,
                                                     faultMask);

    } else if (faultType == "coherence") {
        fatal_if(!targetCache, "coherence injection requires target_cache");
        result = UltraInjector::injectCoherenceState(targetCache);

    } else if (faultType == "rob") {
        auto *o3cpu = dynamic_cast<o3::CPU*>(cpu);
        fatal_if(!o3cpu, "rob injection requires DerivO3CPU");
        result = UltraInjector::injectROB(o3cpu);

    } else if (faultType == "lsq") {
        auto *o3cpu = dynamic_cast<o3::CPU*>(cpu);
        fatal_if(!o3cpu, "lsq injection requires DerivO3CPU");
        result = UltraInjector::injectLSQ(o3cpu, faultMask);

    } else if (faultType == "branch_pred") {
        result = UltraInjector::injectBranchPredictor(cpu, targetName);

    } else if (faultType == "tlb") {
        result = UltraInjector::injectTLB(cpu, targetName, pa_bits);
    }

    if (result.success) {
        injected = true;
        stats.faultsInjected++;
        stats.instrAtInjection = committedInsts;
        stats.tickAtInjection = curTick();

        writeReport(result.target_desc,
                    result.original_value, result.faulty_value);

        DPRINTF(FIM, "UltraInjector: %s -- %s\n",
                result.target_desc, result.details);
    } else {
        warn("UltraInjector failed: %s", result.details);
    }
}

/* ================================================================
 * DRAM fault injection
 *
 * Models DRAM-specific error patterns:
 * - single_bit: Standard SEU (same as memory but at DRAM level)
 * - multi_bit: Multi-Bit Upset (MBU) - adjacent cells affected
 * - row: Row hammer - corrupt entire DRAM row
 * - retention: Data retention error - random bits decay
 *
 * ECC (SECDED per 64-bit word, off by default): a word with 1 wrong bit is
 * corrected and not written; 2 are written and reported as detected; 3 or
 * more are written and reported as silent. The draws are the same with it
 * on or off.
 * ================================================================ */

void
FIMController::injectDramFault()
{
    fatal_if(!mem, "FIMController: DRAM injection requires memory connection");

    AddrRange range = mem->getAddrRange();
    Addr start = range.start();
    Addr size = range.size();

    if (size == 0) {
        warn("FIMController: memory range is empty, cannot inject DRAM fault");
        return;
    }

    // The address and the bits come from random_mt, which starts from the
    // same seed in every gem5 process: seed it per injection, from the
    // campaign's dram_seed, else from the injection instant as the memory
    // fallback does. Without it every injection drew the same address.
    random_mt.init(static_cast<uint32_t>(
        dramSeed != 0 ? dramSeed : injectAtInstruction));

    // Select random target address
    Addr target = start + random_mt.random<Addr>(0, size - 1);

    std::string model = dramErrorModel;
    if (model == "none") model = "single_bit";

    int bitsFlipped = 0;

    // Without ECC the changed byte is written at once. With ECC nothing is
    // written yet: the bits that change are collected per 64-bit word (word
    // address -> changed bits), and the code decides below, once the whole
    // upset is known. A bit hit twice is back at its value, and a bit that
    // decays to the 0 it already held does not change.
    std::map<Addr, uint64_t> eccWords;
    auto writeByte = [&](PacketPtr pkt, Addr addr, uint8_t before,
                         uint8_t after) {
        if (dramEccEnabled) {
            eccWords[addr & ~static_cast<Addr>(7)] ^=
                static_cast<uint64_t>(before ^ after) << (8 * (addr & 7));
            return;
        }
        pkt->cmd = MemCmd::WriteReq;
        mem->functionalAccess(pkt);
    };

    if (model == "single_bit") {
        // Standard single-bit upset
        uint8_t buf[1];
        auto req = std::make_shared<Request>(target, 1, 0, Request::funcRequestorId);
        PacketPtr pkt = new Packet(req, MemCmd::ReadReq);
        pkt->dataStatic(buf);
        mem->functionalAccess(pkt);

        uint8_t original = buf[0];
        int bit = random_mt.random<int>(0, 7);
        buf[0] = original ^ (1 << bit);
        bitsFlipped = 1;

        writeByte(pkt, target, original, buf[0]);
        delete pkt;

        DPRINTF(FIM, "DRAM single-bit: addr=0x%016lx byte 0x%02x->0x%02x bit=%d\n",
                target, original, buf[0], bit);

    } else if (model == "multi_bit") {
        // Multi-Bit Upset: flip N adjacent bits in same byte
        uint8_t buf[1];
        auto req = std::make_shared<Request>(target, 1, 0, Request::funcRequestorId);
        PacketPtr pkt = new Packet(req, MemCmd::ReadReq);
        pkt->dataStatic(buf);
        mem->functionalAccess(pkt);

        uint8_t original = buf[0];
        uint8_t mask = 0;
        int startBit = random_mt.random<int>(0, 8 - dramMultiBitCount);
        for (int i = 0; i < dramMultiBitCount; i++) {
            mask |= (1 << (startBit + i));
        }
        buf[0] = original ^ mask;
        bitsFlipped = dramMultiBitCount;

        writeByte(pkt, target, original, buf[0]);
        delete pkt;

        DPRINTF(FIM, "DRAM MBU(%d): addr=0x%016lx byte 0x%02x->0x%02x mask=0x%02x\n",
                dramMultiBitCount, target, original, buf[0], mask);

    } else if (model == "row") {
        // Row hammer: corrupt multiple bytes in a DRAM row
        Addr rowStart = (target / dramRowSize) * dramRowSize;
        int corruptCount = random_mt.random<int>(1, 8);

        for (int c = 0; c < corruptCount; c++) {
            Addr addr = rowStart + random_mt.random<Addr>(0, dramRowSize - 1);
            if (addr < start || addr >= start + size) continue;

            uint8_t buf[1];
            auto req = std::make_shared<Request>(addr, 1, 0, Request::funcRequestorId);
            PacketPtr pkt = new Packet(req, MemCmd::ReadReq);
            pkt->dataStatic(buf);
            mem->functionalAccess(pkt);

            int bit = random_mt.random<int>(0, 7);
            const uint8_t before = buf[0];
            buf[0] ^= (1 << bit);
            bitsFlipped++;

            writeByte(pkt, addr, before, buf[0]);
            delete pkt;
        }

        DPRINTF(FIM, "DRAM row hammer: row=0x%016lx, %d bytes corrupted\n",
                rowStart, corruptCount);

    } else if (model == "retention") {
        // Retention error: random bits decay to 0
        uint8_t buf[1];
        auto req = std::make_shared<Request>(target, 1, 0, Request::funcRequestorId);
        PacketPtr pkt = new Packet(req, MemCmd::ReadReq);
        pkt->dataStatic(buf);
        mem->functionalAccess(pkt);

        uint8_t original = buf[0];
        // Retention: random bits stuck at 0 (charge leakage)
        int bit = random_mt.random<int>(0, 7);
        buf[0] = original & ~(1 << bit);
        bitsFlipped = (original != buf[0]) ? 1 : 0;

        writeByte(pkt, target, original, buf[0]);
        delete pkt;

        DPRINTF(FIM, "DRAM retention: addr=0x%016lx byte 0x%02x->0x%02x (bit %d decayed)\n",
                target, original, buf[0], bit);
    }

    // SECDED over each 64-bit word: 1 changed bit is corrected on every
    // read, so the word is left alone; 2 are written and the controller
    // would flag a read of them; 3 or more are written and go unnoticed.
    if (dramEccEnabled) {
        bitsFlipped = 0;
        bool written = false;
        for (const auto &entry : eccWords) {
            const Addr wordAddr = entry.first;
            const uint64_t changed = entry.second;
            if (changed == 0)
                continue;
            const int bits = popCount(changed);
            bitsFlipped += bits;
            const char *verdict = bits == 1 ? "corrected" :
                                  bits == 2 ? "detected" : "silent";
            // hfim reads this line; its text is part of the contract.
            inform("FIM-DRAM-ECC %s bits=%d addr=0x%x",
                   verdict, bits, wordAddr);
            if (bits == 1)
                continue;
            written = true;
            for (int i = 0; i < 8; i++) {
                const uint8_t mask =
                    static_cast<uint8_t>((changed >> (8 * i)) & 0xFF);
                if (mask == 0)
                    continue;
                uint8_t buf[1];
                auto req = std::make_shared<Request>(
                    wordAddr + i, 1, 0, Request::funcRequestorId);
                PacketPtr pkt = new Packet(req, MemCmd::ReadReq);
                pkt->dataStatic(buf);
                mem->functionalAccess(pkt);
                buf[0] ^= mask;
                pkt->cmd = MemCmd::WriteReq;
                mem->functionalAccess(pkt);
                delete pkt;
            }
        }
        if (bitsFlipped > 0 && !written) {
            injected = true;
            stats.faultsInjected++;
            stats.instrAtInjection = committedInsts;
            stats.tickAtInjection = curTick();
            writeReport(csprintf("dram_ecc_corrected[0x%016lx]", target), 0, 0);
            return;
        }
    }

    injected = true;
    stats.faultsInjected++;
    stats.instrAtInjection = committedInsts;
    stats.tickAtInjection = curTick();

    writeReport(csprintf("dram[0x%016lx,model=%s,bits=%d]", target, model, bitsFlipped),
                0, bitsFlipped);
}

/* ================================================================
 * Permanent fault reapplication
 *
 * For permanent (stuck-at) faults, the mask is reapplied on every
 * instruction commit. This models manufacturing defects or aging
 * where a bit is permanently stuck.
 * ================================================================ */

void
FIMController::reapplyPermanentFault()
{
    if (!permanentFaultState.active)
        return;

    if (permanentFaultState.targetType == "register") {
        ThreadContext *tc = cpu->getContext(0);
        RegId regId = permanentFaultState.isFloat
            ? RiscvISA::floatRegClass[permanentFaultState.regIndex]
            : RiscvISA::intRegClass[permanentFaultState.regIndex];

        RegVal current = tc->getReg(regId);
        RegVal forced = applyFaultModel(current, permanentFaultState.mask);

        if (current != forced) {
            tc->setReg(regId, forced);
            DPRINTF(FIM, "Permanent fault reapplied: %s 0x%016lx -> 0x%016lx\n",
                    permanentFaultState.targetName, current, forced);
        }
    }
    // Cache and memory permanent faults would need additional state
    // tracking (block address, memory offset) - future extension
}

/* ================================================================
 * Post-execution state dump
 *
 * Writes a JSON file with observable state: registers, memory
 * variables, and optionally dirty cache lines. Used for
 * professional SDC classification beyond UART comparison.
 * ================================================================ */

/* Overwrite buf with the bytes of [addr, addr+size) that the cache
 * holds in a valid line, as a load hitting that line would read them. */
static void
readThroughCache(BaseCache *cache, Addr addr, uint8_t *buf, uint64_t size)
{
    const Addr blkSize = cache->getBlockSize();
    BaseTags *tags = cache->getTags();
    uint64_t done = 0;
    while (done < size) {
        const Addr a = addr + done;
        const Addr blkAddr = a & ~(blkSize - 1);
        const Addr offset = a - blkAddr;
        const uint64_t n = std::min<uint64_t>(blkSize - offset, size - done);
        CacheBlk *blk = tags->findBlock(blkAddr, false);
        if (blk && blk->isValid() && blk->data)
            std::memcpy(buf + done, blk->data + offset, n);
        done += n;
    }
}

/* Replace buf, read from physical [addr, addr+size), with what loads of
 * the program would return: the L1D's bytes where it holds the line, and
 * a wrong byte that the cache ECC of the faulted level does not see. */
void
FIMController::readAsLoads(Addr addr, uint8_t *buf, uint64_t size) const
{
    // A line the L1D holds hides the faulted copy in the L2.
    if (faultType == "cache" && targetCache && targetName == "l2")
        targetCache->fimShowUnseenError(addr, buf, size);
    if (observeCache)
        readThroughCache(observeCache, addr, buf, size);
    if (faultType == "cache" && targetCache && targetName == "l1d")
        targetCache->fimShowUnseenError(addr, buf, size);
}

void
FIMController::dumpState() const
{
    if (stateDumpFile.empty())
        return;

    std::ofstream out(stateDumpFile);
    if (!out.is_open()) {
        warn("FIMController: cannot open state dump file '%s'",
             stateDumpFile.c_str());
        return;
    }

    ThreadContext *tc = cpu->getContext(0);

    out << "{\n";

    // Computation-window anchors. Emitted at the top of
    // the dump so the Python golden-loader can read them without
    // parsing the (potentially huge) registers/variables sections.
    // UINT64_MAX sentinel = probe never fired (workload crashed or
    // anchor address not configured).
    out << "  \"fim_init_icount\": " << fimInitIcount << ",\n";
    out << "  \"fim_exit_icount\": " << fimExitIcount << ",\n";
    // Emit gem5's stock commit counter, not the
    // injection-gated FIMController::committedInsts (which stays
    // at 0 in golden mode for the same enabled-gating reason that
    // broke the PC probe - see onInstCommitPC docblock).
    out << "  \"total_committed_insts\": "
        << cpu->baseStats.numInsts.value() << ",\n";
    // The image's exit code: a0 at fim_exit (null when fim_exit was
    // never reached).
    if (fimExitA0Valid)
        out << "  \"fim_exit_a0\": " << fimExitA0 << ",\n";
    else
        out << "  \"fim_exit_a0\": null,\n";
    // An in-place cache flip: whether the flipped bit is still in the
    // array at the end of the run (same line, same tag, byte unchanged
    // since the flip), and whether that line is dirty.
    if (faultBlk) {
        bool resident = !faultLineWritten && faultBlk->isValid() &&
            targetCache->fimGetBlockAddr(faultBlk) == faultBlkAddr &&
            faultBlk->data && faultBlk->data[faultOffset] == faultByte;
        bool dirty = resident && faultBlk->isSet(CacheBlk::DirtyBit);
        out << "  \"cache_fault\": {\"addr\": \"0x"
            << csprintf("%016lx", faultBlkAddr + faultOffset)
            << "\", \"set\": " << faultBlk->getSet()
            << ", \"way\": " << faultBlk->getWay()
            << ", \"dirty_at_injection\": "
            << (faultDirtyAtInj ? "true" : "false")
            << ", \"line_written\": "
            << (faultLineWritten ? "true" : "false")
            << ", \"resident\": " << (resident ? "true" : "false")
            << ", \"dirty\": " << (dirty ? "true" : "false") << "},\n";
    }

    // Dump integer registers
    if (dumpRegisters) {
        out << "  \"registers\": {\n";
        out << "    \"integer\": {\n";
        for (int i = 0; i < 32; i++) {
            RegId regId = RiscvISA::intRegClass[i];
            RegVal val = tc->getReg(regId);
            out << "      \"x" << i << "\": "
                << "\"0x" << csprintf("%016lx", val) << "\"";
            if (i < 31) out << ",";
            out << "\n";
        }
        out << "    },\n";

        out << "    \"float\": {\n";
        for (int i = 0; i < 32; i++) {
            RegId regId = RiscvISA::floatRegClass[i];
            RegVal val = tc->getReg(regId);
            out << "      \"f" << i << "\": "
                << "\"0x" << csprintf("%016lx", val) << "\"";
            if (i < 31) out << ",";
            out << "\n";
        }
        out << "    }\n";
        out << "  },\n";
    }

    // Dump observable variables (memory regions)
    if (!observableAddrs.empty() && (mem || FullSystem)) {
        out << "  \"variables\": {\n";
        for (size_t v = 0; v < observableAddrs.size(); v++) {
            Addr addr = observableAddrs[v];
            uint64_t size = (v < observableSizes.size()) ?
                            observableSizes[v] : 8;
            std::string name = (v < observableNames.size()) ?
                               observableNames[v] :
                               csprintf("var_%d", v);

            out << "    \"" << name << "\": {\n";
            out << "      \"address\": \"0x"
                << csprintf("%016lx", addr) << "\",\n";
            out << "      \"size\": " << size << ",\n";
            out << "      \"data\": [";

            // Read memory via the SE-mode translating port proxy. The
            // observable_vars CLI gives us VIRTUAL addresses (resolved from
            // the ELF symbol table on the host). The simulated process
            // accesses memory through page tables, so functionalAccess()
            // on the raw vaddr would read at the wrong physical location
            // and return zeros. SETranslatingPortProxy walks the page
            // table just like a CPU load would, which is what we want.
            std::vector<uint8_t> buf(size);
            if (FullSystem) {
                // Full system (the D1 board, bare metal, no translation):
                // the address is physical. Read through the CPU's own
                // data port, as a load would: the L1D answers for the
                // lines it holds (a dirty line's bytes are the ones the
                // program wrote, not memory's stale copy), memory for
                // the rest.
                PortProxy phys(tc, cpu->system->cacheLineSize());
                phys.readBlob(addr, buf.data(), size);
                // A functional read of a CLEAN line is answered by the
                // memory below it (BaseCache::functionalAccess forwards
                // it and the memory overwrites the bytes), which hides an
                // upset in that line. A load reads the line: take the
                // bytes of every valid L1D line the variable spans.
                readAsLoads(addr, buf.data(), size);
                // A committed store can still be waiting for either
                // a cache or uncached memory. Overlay the observed
                // thread's pending bytes without advancing the clock.
                if (const auto *minor = dynamic_cast<const MinorCPU *>(cpu))
                    minor->forwardBufferedStores(tc->threadId(), addr,
                        buf.data(), size);
            } else {
                SETranslatingPortProxy virt_mem(
                    tc, SETranslatingPortProxy::Always);
                virt_mem.readBlob(addr, buf.data(), size);
                // The same for the physical bytes of each page.
                EmulationPageTable *table = tc->getProcessPtr()->pTable;
                const Addr page = table->pageSize();
                for (uint64_t done = 0; done < size;) {
                    const Addr va = addr + done;
                    const uint64_t n =
                        std::min<uint64_t>(page - va % page, size - done);
                    Addr pa;
                    if (table->translate(va, pa))
                        readAsLoads(pa, buf.data() + done, n);
                    done += n;
                }
            }

            for (uint64_t i = 0; i < size; i++) {
                out << (int)buf[i];
                if (i < size - 1) out << ", ";
                // Line break every 32 bytes for readability
                if (i > 0 && i % 32 == 31 && i < size - 1)
                    out << "\n               ";
            }
            out << "]\n";
            out << "    }";
            if (v < observableAddrs.size() - 1) out << ",";
            out << "\n";
        }
        out << "  },\n";
    }

    // Dump dirty cache lines
    if (dumpCacheDirty && targetCache) {
        BaseTags *cacheTags = targetCache->getTags();
        out << "  \"cache_dirty\": [\n";
        bool first = true;
        cacheTags->forEachBlk([&](CacheBlk &blk) {
            if (blk.isValid() && blk.isSet(CacheBlk::DirtyBit) && blk.data) {
                if (!first) out << ",\n";
                first = false;
                unsigned blkSize = targetCache->getBlockSize();
                out << "    {\"tag\": \"0x"
                    << csprintf("%016lx", blk.getTag())
                    << "\", \"set\": " << blk.getSet()
                    << ", \"way\": " << blk.getWay()
                    << ", \"data\": [";
                for (unsigned i = 0; i < blkSize; i++) {
                    out << (int)blk.data[i];
                    if (i < blkSize - 1) out << ", ";
                }
                out << "]}";
            }
        });
        out << "\n  ],\n";
    }

    // Metadata
    out << "  \"metadata\": {\n";
    out << "    \"tick\": " << curTick() << ",\n";
    // Stock CPU counter, not the injection-gated one.
    out << "    \"committed_instructions\": "
        << cpu->baseStats.numInsts.value() << ",\n";
    out << "    \"fault_injected\": " << (injected ? "true" : "false") << "\n";
    out << "  }\n";
    out << "}\n";

    out.close();
    DPRINTF(FIM, "State dump written to %s\n", stateDumpFile.c_str());
}

/* ================================================================
 * Statistics
 * ================================================================ */

FIMController::FIMStats::FIMStats(FIMController *parent)
    : statistics::Group(parent),
      ADD_STAT(faultsInjected, statistics::units::Count::get(),
               "Number of faults injected"),
      ADD_STAT(instrAtInjection, statistics::units::Count::get(),
               "Instruction count at injection"),
      ADD_STAT(tickAtInjection, statistics::units::Tick::get(),
               "Simulation tick at injection")
{
}

} // namespace gem5
