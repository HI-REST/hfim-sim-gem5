/*
 * Copyright (C) 2024 HI-REST and the HFIM contributors
 * SPDX-License-Identifier: MIT
 *
 * FIMController: gem5 SimObject for fault injection in SE mode.
 *
 * Monitors committed instructions via CPU probe points and injects
 * register, cache, or memory faults at a specified instruction count.
 */

#ifndef __FIM_FIM_CONTROLLER_HH__
#define __FIM_FIM_CONTROLLER_HH__

#include <string>
#include <unordered_map>

#include "base/statistics.hh"
#include "cpu/base.hh"
#include "arch/riscv/regs/int.hh"
#include "arch/riscv/regs/float.hh"
#include "mem/abstract_mem.hh"
#include "mem/cache/base.hh"
#include "mem/cache/tags/base.hh"
#include "params/FIMController.hh"
#include "sim/probe/probe.hh"

namespace gem5
{

// Forward-declare so fim_controller.hh stays light. The
// full RubySystem.hh + AbstractController.hh pull a lot; .cc gets
// them.
namespace ruby { class RubySystem; }

class FIMController : public ProbeListenerObject
{
  public:
    PARAMS(FIMController);
    FIMController(const Params &p);
    ~FIMController() override = default;

    void init() override;
    void regProbeListeners() override;
    void startup() override;

  private:
    /* ---- Connections ---- */
    BaseCPU *cpu;
    BaseCache *targetCache;
    // The CPU's data cache (full system): a state dump reads an
    // observable variable's bytes from its valid lines, as a load would.
    BaseCache *observeCache;
    memory::AbstractMemory *mem;
    // Ruby: optional. NULL when fim_inject.py builds a
    // classic-cache system. Non-NULL when fim_inject_ruby.py wires
    // a RubySystem - in which case ruby_* targets are reachable.
    ruby::RubySystem *rubySystem;
    Addr rubyTargetAddr;
    // Explicit cache set/way (-1 = random valid block)
    const int cacheSet;
    const int cacheWay;
    // explicit line by physical address (0 = unused) and byte (-1 = random)
    const Addr cacheAddr;
    const int cacheByte;
    // valid line to pick, modulo the valid count (-1 = random)
    const int cacheValidPick;

    /* ---- Fault parameters ---- */
    const std::string faultType;
    const std::string targetName;
    uint64_t faultMask;
    // Where faultMask came from. "explicit" when the
    // Python launcher passed a nonzero --fault-mask (the faultlist's
    // bit_position), "rng_fallback" when the constructor drew one from
    // a stream seeded by injectAtInstruction. Emitted in injection_report.json
    // so injections.csv and the report can never silently disagree.
    std::string maskSource;
    const std::string faultModel;
    const uint64_t injectAtInstruction;
    const uint64_t warmupInstructions;
    // Bytes a memory fault reads and writes; 0 = legacy (8 targeted,
    // 1 random-DRAM). memoryFaultBytes() resolves it.
    const int faultSize;
    /* ---- DRAM fault parameters ---- */
    const std::string dramErrorModel;
    const int dramMultiBitCount;
    const int dramRowSize;
    const bool dramEccEnabled;
    // Seed of the DRAM draws; 0 = injectAtInstruction.
    const uint64_t dramSeed;
    // Cache ECC opt-in. Default off (Param default = false), so a cache
    // campaign without ECC runs exactly as without the ECC model.
    const bool cacheEccEnabled;
    const std::string cacheEccScope;
    // Check-bit injection flag, forwarded to BaseCache's
    // registerFimEccFault as is_check_bit.
    const bool checkBitFault;
    // Per-level ECC policy. Empty = inherit cacheEccEnabled.
    const std::string cacheEccPolicy;

    const bool enabled;
    const bool permanentFault;
    const std::string outputFile;

    /* ---- State dump config ---- */
    const std::string stateDumpFile;
    std::vector<uint64_t> observableAddrs;
    std::vector<uint64_t> observableSizes;
    std::vector<std::string> observableNames;
    const bool dumpRegisters;
    const bool dumpCacheDirty;

    /* ---- Computation-window probes (fim_init / fim_exit anchors) ----
     * When fimInitAddr / fimExitAddr are non-zero, FIMController installs
     * a RetiredInstsPC probe that snapshots committedInsts on the first
     * commit at each address. The values are emitted in the injection
     * report so the Python campaign layer can bound random injection
     * draws to [fim_init_icount, fim_exit_icount] - i.e. the workload's
     * actual computation window, excluding loader + libc init + atexit.
     *
     * Sentinel UINT64_MAX = "never observed" (workload crashed, symbol
     * absent, or addr param left at default 0). Python falls back to
     * stats.txt::numInsts with a warning when this happens. */
    const Addr fimInitAddr;
    const Addr fimExitAddr;
    uint64_t fimInitIcount;
    uint64_t fimExitIcount;
    // a0 at the first commit of fim_exit: the image's exit code
    // (0 = ran to the end, 1 = the benchmark detected an error). Read
    // after that instruction commits; HFIM's fim_exit starts with a
    // branch on a0, which leaves it unchanged.
    const bool windowOpenAtStart;
    bool fimExitA0Valid;
    int64_t fimExitA0;
    static constexpr uint64_t ICOUNT_UNSET = UINT64_MAX;

    /* ---- Run control on committed PCs ---- */
    const Addr exitAtPc;
    bool exitAtPcDone;
    // Latched at the first commit of exitAtPc: the window is over, so no
    // fault lands and nothing is observed after it. MinorCPU retires a
    // whole commit group before the queued exit event ends the run, and
    // the state dump is taken at the marker for the same reason.
    bool windowClosed;
    bool stateDumped;
    struct Poke { Addr pc; Addr addr; uint64_t value; uint8_t size; };
    std::vector<Poke> pokes;
    void applyPoke(const Poke &poke);

    /* ---- The in-place cache flip, kept to tell at the end of the run
     * whether the flipped bit is still in the array (a latent fault) ---- */
    CacheBlk *faultBlk;
    Addr faultBlkAddr;
    int faultOffset;
    uint8_t faultByte;
    bool faultDirtyAtInj;
    // The flipped line's data changed after the flip (a store anywhere
    // in it, a fill or an invalidation; the cache's "Data Update" probe;
    // a --poke into it):
    // the flip may have been overwritten, so it is not reported resident.
    bool faultLineWritten;
    ProbeListener *faultLineListener;
    void noteWriteToFaultLine(Addr addr, uint64_t size);
  public:
    void onCacheDataUpdate(const BaseCache::DataUpdate &update);
  private:

    /* ---- Runtime state ---- */
    uint64_t committedInsts;
    bool injected;
    // Guards against the commit-probe retry storm after a
    // failed ultra injection (see injectUltraFault docblock).
    bool ultraAttempted;
    // Single-shot trigger. A failed attempt (no valid block, no holder,
    // slot not valid) leaves `injected` false; without this flag
    // onInstCommit would retry on EVERY later instruction, so the fault
    // would land at a later instant than injections.csv documents (or
    // warn once per instruction). One attempt at the requested instant;
    // a miss is a miss.
    bool injectAttempted;
    bool warmupComplete;

    /* ---- Probe listener callbacks ---- */
    void onInstCommit(const uint64_t &val);
    void onInstCommitPC(const Addr &pc);

    /* ---- Injection methods ---- */
    void injectFault();
    void injectRegisterFault();
    void injectCacheFault();
    void injectMemoryFault();
    void injectUltraFault();  // Tier 3: micro-architectural targets
    // Fault the NVM-resident tag store (the shadow in nvmain_mem).
    void injectNvmTags();
    // Ruby coherence: MSHR / TBE / directory / message-buffer.
    // Uses RubySystem::getControllers() + AbstractController's existing
    // functionalRead/Write public hooks. SLICC autogen already wires
    // those to walk TBE m_DataBlk + MessageBuffer payloads.
    void injectRubyControllerFault();

    /* ---- Fault model application ---- */
    uint64_t applyFaultModel(uint64_t original, uint64_t mask) const;
    uint8_t applyFaultModelByte(uint8_t original, uint8_t mask) const;
    // Bytes a memory fault reads and writes: faultSize, or the legacy
    // width (8 at a named target, 1 with the random-DRAM fallback).
    int memoryFaultBytes() const;

    /* ---- DRAM fault injection ---- */
    void injectDramFault();

    /* ---- Permanent fault reapplication ---- */
    void reapplyPermanentFault();

    /* ---- Permanent fault state (stored after first injection) ---- */
    struct PermanentFaultInfo {
        std::string targetType;    // "register", "cache", "memory"
        std::string targetName;    // register name or cache level
        uint64_t mask;             // fault mask
        RegIndex regIndex;         // for register faults
        bool isFloat;              // float vs int register
        bool active;
    } permanentFaultState;

    /* ---- Register name mapping ---- */
    static const std::unordered_map<std::string, RegIndex> intRegMap;
    static const std::unordered_map<std::string, RegIndex> floatRegMap;

    /* ---- Output ---- */
    void writeReport(const std::string &targetDesc,
                     uint64_t original, uint64_t faulty) const;
    void dumpState() const;
    void readAsLoads(Addr addr, uint8_t *buf, uint64_t size) const;
    void dumpStateOnce();

    /* ---- Statistics ---- */
    struct FIMStats : public statistics::Group
    {
        FIMStats(FIMController *parent);

        statistics::Scalar faultsInjected;
        statistics::Scalar instrAtInjection;
        statistics::Scalar tickAtInjection;
    } stats;

    /* ---- Constants ---- */
    static constexpr int REGISTER_WIDTH_BITS = 64;
    static constexpr int BYTE_WIDTH_BITS = 8;
};

} // namespace gem5

#endif // __FIM_FIM_CONTROLLER_HH__
