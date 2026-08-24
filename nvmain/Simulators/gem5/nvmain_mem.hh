/*
 * Copyright (c) 2012-2013 Pennsylvania State University
 * All rights reserved.
 *
 * Redistribution and use in source and binary forms, with or without
 * modification, are permitted provided that the following conditions are
 * met: redistributions of source code must retain the above copyright
 * notice, this list of conditions and the following disclaimer;
 * redistributions in binary form must reproduce the above copyright
 * notice, this list of conditions and the following disclaimer in the
 * documentation and/or other materials provided with the distribution;
 * neither the name of the copyright holders nor the names of its
 * contributors may be used to endorse or promote products derived from
 * this software without specific prior written permission.
 *
 * THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
 * "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
 * LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
 * A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
 * OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
 * SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
 * LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
 * DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
 * THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
 * (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
 * OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
 */

/*
 *  This file is part of NVMain- A cycle accurate timing, bit-accurate
 *  energy simulator for non-volatile memory. Originally developed by
 *  Matt Poremba at the Pennsylvania State University.
 *
 *  Website: http://www.cse.psu.edu/~poremba/nvmain/
 *  Email: mrp5060@psu.edu
 *
 *  ---------------------------------------------------------------------
 *
 *  If you use this software for publishable research, please include
 *  the original NVMain paper in the citation list and mention the use
 *  of NVMain.
 *
 */

#ifndef __MEM_NVMAIN_MEM_HH__
#define __MEM_NVMAIN_MEM_HH__

#include <fstream>
#include <ostream>

#include "NVM/nvmain.h"
#include "base/callback.hh"
#include "include/NVMTypes.h"
#include "include/NVMainRequest.h"
#include "mem/abstract_mem.hh"
#include "mem/tport.hh"
#include "params/NVMainMemory.hh"
#include "sim/eventq.hh"
#include "sim/serialize.hh"
#include "src/Config.h"
#include <list>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include "src/EventQueue.h"
#include "src/NVMObject.h"
#include "src/SimInterface.h"
#include "src/TagGenerator.h"

class NVMainMemory : public gem5::memory::AbstractMemory, public NVM::NVMObject
{
  private:

    class MemoryPort : public gem5::SlavePort
    {
        friend class NVMainMemory;

        NVMainMemory& memory;
        NVMainMemory& forgdb;

      public:

        MemoryPort(const std::string& _name, NVMainMemory& _memory);

      protected:

        gem5::Tick recvAtomic(gem5::PacketPtr pkt);

        void recvFunctional(gem5::PacketPtr pkt);

        bool recvTimingReq(gem5::PacketPtr pkt);

        void recvRetry( );
        void recvRespRetry( );

        gem5::AddrRangeList getAddrRanges() const;

    };

    void tick();
    void SendResponses( );
    gem5::EventWrapper<NVMainMemory, &NVMainMemory::tick> clockEvent;
    gem5::EventWrapper<NVMainMemory, &NVMainMemory::SendResponses> respondEvent;

    void CheckDrainState( );
    void ScheduleResponse( );
    void ScheduleClockEvent( gem5::Tick );
    void SetRequestData(NVM::NVMainRequest *request, gem5::PacketPtr pkt);

    class NVMainStatPrinter // : public Callback
    {
        friend class NVMainMemory;

       public:
        NVMainMemory *memory;
        NVMainMemory *forgdb;

        void process();

        NVM::NVMain *nvmainPtr;
        std::ofstream statStream;
    };

    class NVMainStatReseter // : public Callback
    {
      public:
        void process();

        NVM::NVMain *nvmainPtr;
    };

    struct NVMainMemoryRequest
    {
        gem5::PacketPtr packet;
        NVM::NVMainRequest *request;
        gem5::Tick issueTick;
        bool atomic;
    };

    gem5::DrainManager *drainManager;

    NVM::NVMain *m_nvmainPtr;
    NVM::Stats *m_statsPtr;
    NVM::EventQueue *m_nvmainEventQueue;
    NVM::GlobalEventQueue *m_nvmainGlobalEventQueue;
    NVM::Config *m_nvmainConfig;
    NVM::SimInterface *m_nvmainSimInterface;
    NVM::TagGenerator *m_tagGenerator;
    std::string m_nvmainConfigPath;

    bool m_nacked_requests;
    float m_avgAtomicLatency;
    uint64_t m_numAtomicAccesses;
    NVM::ncycle_t nextEventCycle;

    gem5::Tick clock;
    gem5::Tick lat;
    gem5::Tick lat_var;
    bool nvmain_atomic;

    uint64_t BusWidth;
    uint64_t tBURST;
    uint64_t RATE;

    bool NVMainWarmUp;

    // FIM phase-14c INC-1/2: NVM-resident tag store (see NVMainMemory.py).
    // Implementation note: NVM::CacheBank was evaluated first but is
    // unusable from outside NVMain's hierarchy -- FindSet() indexes
    // cacheEntry[addr.GetRow()] with a *translated DRAM row number*,
    // which cannot be bounded by an external caller (live SIGSEGV,
    // CacheBank.cpp:134). The store below models the same thing with
    // exact LRU semantics at line granularity.
    //
    // INC-2: per-line coherence state. The directory observes request
    // types, so a faithful shadow derives: read fill -> S, any write
    // touch -> M (dirty). E is not derivable without protocol snooping
    // and is deferred to INC-3 (trusted lookup).
    static constexpr uint8_t TAG_S = 1;
    static constexpr uint8_t TAG_M = 2;
    uint64_t tagStoreCapacity;
    std::unordered_map<uint64_t, uint8_t> tagStoreLines; // line -> TAG_S/TAG_M
    std::list<uint64_t> tagStoreLru;                     // front = LRU
    // Phase-14c INC-3: monotonically increasing sequence stamped on every
    // shadow access. Structural insight (post-review): shadow-M is set BY
    // an arriving writeback, so every shadow-M line's writeback is in the
    // past -- no M-picker can find a pending one. The causally sound
    // target is the NEWEST S line: its install was the read-fill of a
    // line the program is still writing, so its first dirty writeback is
    // still ahead. tagLastSeq feeds that picker.
    std::unordered_map<uint64_t, uint64_t> tagLastSeq;
    uint64_t tagSeqCounter = 0;
    // Phase-14c INC-3 drop mode: when armed, the NEXT arriving dirty
    // writeback is functionally suppressed (lost dirty data -> real SDC
    // downstream). Line-agnostic by design: under tiny-cache thrash the
    // victims span the whole run, so "which line" is unknowable at the
    // injection instant -- but "will another dirty writeback occur" is
    // guaranteed under pressure. The dropped line is recorded at drop
    // time (inc3DroppedLine / inc3DroppedValid) for reports.
    bool inc3Armed = false;
    gem5::PacketPtr inc3DropPkt = nullptr;
    uint64_t inc3DroppedLine = 0;
    bool inc3DroppedValid = false;
    uint64_t tagHits, tagMisses, tagInstalls;
    uint64_t tagEvictions, tagDirtyEvictions;
    uint64_t tagInstallS, tagInstallM, tagUpgradesSM;
    std::vector<uint64_t> tagWearPerSet;   // installs per set bucket
    uint64_t tagStoreSets;                 // wear-bucket count (default 64)
    bool tagStoreDumped;
    std::string tagStoreOutputPath;
    void RecordTagAccess(gem5::PacketPtr pkt);
    void DumpTagStore(bool mark_final = true);
    void WriteTagStats(const std::string &path);

    // FIM phase-14c: nvm_tags fault target (public API; the rest of
    // the tag store stays private).
    // Picks a uniformly random resident line and toggles its S<->M
    // state (M->S silently drops dirty semantics; S->M fabricates a
    // dirty line). Returns false when no lines are resident.
    // Encodings for reports: (line << 2) | state.
  public:
    bool NvmTagResidentCount(uint64_t &count);
    bool NvmTagFaultInject(uint64_t &origEnc, uint64_t &newEnc);
    // Deterministic variant: line chosen by hashing (seed, mask) over a
    // SORTED resident-line snapshot -- unordered_map iteration order is
    // implementation-defined and would break replay reproducibility.
    bool NvmTagFaultInjectDeterministic(uint64_t seed, uint64_t mask,
                                        uint64_t &origEnc, uint64_t &newEnc);
    // INC-3 (functional gate): true when this WRITE must NOT reach the
    // backing store because the (possibly faulted) shadow state says the
    // line is clean -- a real lost dirty writeback. Reads always pass.
    bool NvmTagShouldDropWrite(gem5::PacketPtr pkt);

  private:
    uint64_t tagFaultsInjected;
    uint64_t tagLostWritebacks;
    // Lines corrupted by an nvm_tags injection. ONLY these are eligible
    // for INC-3 writeback drops: benign S-state lines whose first dir-
    // visible event is a writeback (Ruby upgraded them internally) must
    // pass through untouched, otherwise every dirty eviction in the
    // machine gets dropped and the run corrupts itself (seen live).
    std::unordered_set<uint64_t> tagFaultedLines;

    NVMainStatPrinter statPrinter;
    NVMainStatReseter statReseter;
    gem5::Tick lastWakeup;

    uint64_t m_requests_outstanding;

  public:

    typedef gem5::NVMainMemoryParams Params;
    NVMainMemory(const Params *p);
    virtual ~NVMainMemory();

    gem5::Port& getPort(const std::string& if_name,
                           gem5::PortID idx = gem5::InvalidPortID);
    void init();
    void startup();
    void wakeup();

    const Params *params() const {
        return dynamic_cast<const Params *>(&_params);
    }

    bool RequestComplete(NVM::NVMainRequest *req);

    void Cycle(NVM::ncycle_t) {}

    gem5::DrainState drain() override;

    void serialize(gem5::CheckpointOut &cp) const override;
    void unserialize(gem5::CheckpointIn &cp) override;

    MemoryPort port;
    static NVMainMemory *masterInstance;
    // Phase-14a G3: the old `otherInstance` single pointer was write-only
    // (set once per non-master instance, never read) and lossy with >=3
    // instances -- each newcomer overwrote the last. allInstances below is
    // the authoritative registry; the retry path at nvmain_mem.cc iterates
    // it. otherInstance is removed.
    std::vector<NVMainMemory *> allInstances;
    bool retryRead, retryWrite, retryResp;
    std::deque<gem5::PacketPtr> responseQueue;
    std::vector<gem5::PacketPtr> pendingDelete;
    std::map<NVM::NVMainRequest *, NVMainMemoryRequest *> m_request_map;

  protected:

    gem5::Tick doAtomicAccess(gem5::PacketPtr pkt);
    void doFunctionalAccess(gem5::PacketPtr pkt);
    void recvRetry();
};

#endif
