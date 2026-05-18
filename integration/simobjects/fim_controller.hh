/*
 * Copyright (C) 2024 HI-REST and the HFIM contributors
 * All rights reserved.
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
    memory::AbstractMemory *mem;

    /* ---- Fault parameters ---- */
    const std::string faultType;
    const std::string targetName;
    uint64_t faultMask;
    const std::string faultModel;
    const uint64_t injectAtInstruction;
    const uint64_t warmupInstructions;
    /* ---- DRAM fault parameters ---- */
    const std::string dramErrorModel;
    const int dramMultiBitCount;
    const int dramRowSize;
    const bool dramEccEnabled;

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

    /* ---- Runtime state ---- */
    uint64_t committedInsts;
    bool injected;
    bool warmupComplete;

    /* ---- Probe listener callback ---- */
    void onInstCommit(const uint64_t &val);

    /* ---- Injection methods ---- */
    void injectFault();
    void injectRegisterFault();
    void injectCacheFault();
    void injectMemoryFault();
    void injectUltraFault();  // Tier 3: micro-architectural targets

    /* ---- Fault model application ---- */
    uint64_t applyFaultModel(uint64_t original, uint64_t mask) const;
    uint8_t applyFaultModelByte(uint8_t original, uint8_t mask) const;

    /* ---- DRAM fault injection ---- */
    void injectDramFault();
    bool eccDetects(int flipped_bits) const;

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
