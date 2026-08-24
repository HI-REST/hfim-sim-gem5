/*
 * Copyright (c) 2012-2014 Pennsylvania State University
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

#include "Simulators/gem5/nvmain_mem.hh"
#include "SimInterface/Gem5Interface/Gem5Interface.h"
#include "Utils/HookFactory.h"

// FIM phase-14c INC-1
#include <algorithm>
#include "base/logging.hh"
#include "sim/sim_exit.hh"

#include "base/random.hh"
#include "base/statistics.hh"
#include "debug/NVMain.hh"
#include "debug/NVMainMin.hh"
//#include "config/the_isa.hh"
#include "base/trace.hh"

#if TU_DORTMUND
#include "nvmain_write_pmu.hh"
#include "nvmain_read_pmu.hh"
#endif

using namespace NVM;
using namespace gem5;
using namespace gem5::memory;


// This members are singleton values used to hold the main instance of
// NVMain and it's wake/sleep (i.e., timing/atomic) status. These are
// needed since NVMain assumes a contiguous address range while gem5
// ISAs generally do not. The multiple instances allow for the gem5
// AddrRanges to be used normally while this class remapped to NVMains
// contiguous region.
NVMainMemory *NVMainMemory::masterInstance = NULL;

NVMainMemory::NVMainMemory(const Params *p)
    : AbstractMemory(*p), clockEvent(this), respondEvent(this),
      drainManager(NULL), lat(p->atomic_latency),
      lat_var(p->atomic_variance), nvmain_atomic(p->atomic_mode),
      NVMainWarmUp(p->NVMainWarmUp), port(name() + ".port", *this)
{
    char *cfgparams;
    char *cfgvalues;
    char *cparam, *cvalue;

    char *saveptr1, *saveptr2;

    nextEventCycle = 0;

    m_nvmainPtr = NULL;
    m_nacked_requests = false;

    // FIM phase-14c INC-1/2: NVM-resident tag store.
    tagHits = tagMisses = tagInstalls = 0;
    tagEvictions = tagDirtyEvictions = 0;
    tagInstallS = tagInstallM = tagUpgradesSM = 0;
    tagFaultsInjected = 0;
    tagLostWritebacks = 0;
    tagStoreDumped = false;
    {
        const uint64_t ways = std::max<uint64_t>(1,
            (uint64_t)p->tag_store_ways);
        uint64_t lines = std::max<uint64_t>(ways,
            (uint64_t)p->tag_store_lines);
        lines -= lines % ways;              // whole ways only
        tagStoreCapacity = lines;
        // Wear buckets: endurance proxy for NVM tag cells. Fixed logical
        // split of the line space, independent of LRU capacity.
        tagStoreSets = 64;
        tagWearPerSet.assign(tagStoreSets, 0);
    }

    m_nvmainConfigPath = p->config;

    m_nvmainConfig = new Config();

    m_nvmainConfig->Read(m_nvmainConfigPath);
    std::cout << "NVMainControl: Reading NVMain config file: "
              << m_nvmainConfigPath << "." << std::endl;

    clock = clockPeriod();

    m_avgAtomicLatency = 100.0f;
    m_numAtomicAccesses = 0;

    retryRead = false;
    retryWrite = false;
    retryResp = false;
    m_requests_outstanding = 0;

    /*
     * Modified by Tao @ 01/22/2013
     * multiple parameters can be manually specified
     * please separate the parameters by comma ","
     * For example,
     *    configparams = tRCD,tCAS,tRP
     *    configvalues = 8,8,8
     */
    cfgparams = (char *)p->configparams.c_str();
    cfgvalues = (char *)p->configvalues.c_str();

    for (cparam = strtok_r(cfgparams, ",", &saveptr1),
        cvalue = strtok_r(cfgvalues, ",", &saveptr2);
         (cparam && cvalue); cparam = strtok_r(NULL, ",", &saveptr1),
        cvalue = strtok_r(NULL, ",", &saveptr2)) {
        std::cout << "NVMain: Overriding parameter `" << cparam << "' with `"
                  << cvalue << "'" << std::endl;
        m_nvmainConfig->SetValue(cparam, cvalue);
    }

    BusWidth = m_nvmainConfig->GetValue("BusWidth");
    tBURST = m_nvmainConfig->GetValue("tBURST");
    RATE = m_nvmainConfig->GetValue("RATE");

    lastWakeup = curTick();
}

NVMainMemory::~NVMainMemory() {
    // FIM phase-14c INC-1: safety net -- gem5 SE teardown is known to
    // segfault before exit callbacks run (see fim_inject.py notes), so
    // flush the tag-store counters here too. DumpTagStore is idempotent.
    DumpTagStore();
    std::cout << "NVMain dtor called" << std::endl;
}

void NVMainMemory::init() {
    if (!port.isConnected()) {
        fatal("NVMainMemory %s is unconnected!\n", name());
    } else {
        port.sendRangeChange();
    }

    if (masterInstance == NULL) {
        masterInstance = this;

        m_nvmainPtr = new NVM::NVMain();
        m_statsPtr = new NVM::Stats();
        m_nvmainSimInterface = new NVM::Gem5Interface();
        m_nvmainEventQueue = new NVM::EventQueue();
        m_nvmainGlobalEventQueue = new NVM::GlobalEventQueue();
        m_tagGenerator = new NVM::TagGenerator(1000);

        m_nvmainConfig->SetSimInterface(m_nvmainSimInterface);

        statPrinter.nvmainPtr = m_nvmainPtr;
        statReseter.nvmainPtr = m_nvmainPtr;

        if (m_nvmainConfig->KeyExists("StatsFile")) {
            statPrinter.statStream.open(
                m_nvmainConfig->GetString("StatsFile").c_str(),
                std::ofstream::out | std::ofstream::app);
        }

        statPrinter.memory = this;
        statPrinter.forgdb = this;

        //registerExitCallback( &statPrinter );
        gem5::statistics::registerDumpCallback( [this](){ statPrinter.process(); } );
        gem5::statistics::registerResetCallback( [this](){ statReseter.process(); } );

        SetEventQueue(m_nvmainEventQueue);
        SetStats(m_statsPtr);
        SetTagGenerator(m_tagGenerator);

        m_nvmainGlobalEventQueue->SetFrequency(
            m_nvmainConfig->GetEnergy("CPUFreq") * 1000000.0);
        SetGlobalEventQueue(m_nvmainGlobalEventQueue);

        // TODO: Confirm global event queue frequency is the same as this SimObject's clock.

        /*  Add any specified hooks */
        std::vector<std::string> &hookList = m_nvmainConfig->GetHooks();

        for (size_t i = 0; i < hookList.size(); i++) {
            std::cout << "Creating hook " << hookList[i] << std::endl;

            NVMObject *hook = HookFactory::CreateHook(hookList[i]);

            if (hook != NULL) {
                AddHook(hook);
                hook->SetParent(this);
                hook->Init(m_nvmainConfig);
            } else {
                std::cout << "Warning: Could not create a hook named `"
                          << hookList[i] << "'." << std::endl;
            }
        }

        /* Setup child and parent modules. */
        AddChild(m_nvmainPtr);
        m_nvmainPtr->SetParent(this);
        m_nvmainGlobalEventQueue->AddSystem(m_nvmainPtr, m_nvmainConfig);
        m_nvmainPtr->SetConfig(m_nvmainConfig);

        masterInstance->allInstances.push_back(this);
    } else {
        // Phase-14a G3: allInstances is the authoritative multi-instance
        // registry (the retry path iterates it). The old single
        // otherInstance pointer was write-only and lossy; removed.
        masterInstance->allInstances.push_back(this);
    }
}

void NVMainMemory::startup() {
    DPRINTF(NVMain, "NVMainMemory: startup() called.\n");
    DPRINTF(NVMainMin, "NVMainMemory: startup() called.\n");

    /*
     *  Schedule the initial event. Needed for warmup and timing mode.
     *  If we are in atomic/fast-forward, wakeup will be disabled upon
     *  the first atomic request receieved in recvAtomic().
     */
    if (!masterInstance->clockEvent.scheduled())
        schedule(masterInstance->clockEvent, curTick() + clock);

    lastWakeup = curTick();

    // FIM phase-14c INC-1: dump tag-store counters when the simulation
    // exits. Output path precedence: explicit Param, else next to the
    // NVMain StatsFile (which fim_system._build_mem_ctrl already points
    // into gem5's outdir), else CWD.
    if (tagStoreCapacity > 0 && this == masterInstance) {
        std::string outPath = params()->tag_store_output;
        if (outPath.empty()) {
            std::string statsFile;
            m_nvmainConfig->GetString("StatsFile", statsFile);
            const size_t slash = statsFile.find_last_of('/');
            outPath = (slash == std::string::npos)
                ? "tagstore_stats.json"
                : statsFile.substr(0, slash + 1) + "tagstore_stats.json";
        }
        tagStoreOutputPath = outPath;
        registerExitCallback([this]() { DumpTagStore(); });
    }
}

/* FIM phase-14c INC-1 ----------------------------------------------
 * Mirror one directory-level access into the NVM-resident tag store.
 * Line-granular; data payload is not stored (tag occupancy is what
 * matters for wear/fault studies). Counters are pure observation --
 * no timing or functional behaviour changes.                       */
void
NVMainMemory::RecordTagAccess(gem5::PacketPtr pkt)
{
    if (tagStoreCapacity == 0) return;
    if (!pkt->isRead() && !pkt->isWrite()) return;

    const uint64_t line = pkt->getAddr() >> 6;
    const bool isWrite = pkt->isWrite();

    const bool doomed = (inc3Armed && inc3DropPkt == nullptr && isWrite);
    if (doomed) {
        inc3DropPkt = pkt;
        // Single-shot: one corrupted metadata entry loses ONE dirty
        // writeback. Staying armed after capture drops EVERY later
        // writeback (verified live: 34 drops per injection), which
        // models a wedged controller, not a metadata bit fault.
        inc3Armed = false;
    }

    auto it = tagStoreLines.find(line);
    if (it != tagStoreLines.end()) {
        tagHits++;
        // touch recency
        tagStoreLru.remove(line);
        tagStoreLru.push_back(line);
        tagLastSeq[line] = ++tagSeqCounter;
        if (isWrite && !doomed && it->second == TAG_S) {
            it->second = TAG_M;          // S -> M upgrade
            tagUpgradesSM++;
        }
        return;
    }
    if (doomed) inc3DroppedLine = line;

    tagMisses++;

    if (tagStoreLines.size() >= tagStoreCapacity) {
        // exact LRU eviction; an M victim is a dirty writeback to media
        const uint64_t victim = tagStoreLru.front();
        tagStoreLru.pop_front();
        auto vIt = tagStoreLines.find(victim);
        if (vIt != tagStoreLines.end() && vIt->second == TAG_M)
            tagDirtyEvictions++;
        tagStoreLines.erase(victim);
        tagLastSeq.erase(victim);
        tagEvictions++;
    }

    // Read fill arrives clean (S). A write miss implies the line was
    // fetched for modification -> M from birth.
    tagStoreLines[line] = isWrite ? TAG_M : TAG_S;
    tagStoreLru.push_back(line);
    tagLastSeq[line] = ++tagSeqCounter;
    tagInstalls++;
    if (isWrite) tagInstallM++; else tagInstallS++;
    // Endurance proxy: every install programs tag cells once.
    const uint64_t setBucket = line % tagStoreSets;
    tagWearPerSet[setBucket]++;
    // Survive killed/timeout runs: periodic flush (idempotent file).
    if (((tagHits + tagMisses) & 0xFFFF) == 0 && !tagStoreOutputPath.empty())
        WriteTagStats(tagStoreOutputPath);
}

bool
NVMainMemory::NvmTagShouldDropWrite(gem5::PacketPtr pkt)
{
    // Legacy per-line predicate retained for ABI compat; the active
    // INC-3 path uses inc3DropPkt matching in RequestComplete.
    (void)pkt;
    return false;
}

bool
NVMainMemory::NvmTagResidentCount(uint64_t &count)
{
    if (tagStoreCapacity == 0) return false;
    count = tagStoreLines.size();
    return count > 0;
}

bool
NVMainMemory::NvmTagFaultInject(uint64_t &origEnc, uint64_t &newEnc)
{
    if (tagStoreLines.empty()) return false;

    auto it = tagStoreLines.begin();
    std::advance(it, random_mt.random<int>(0, tagStoreLines.size() - 1));
    const uint64_t line = it->first;
    const uint8_t origState = it->second;

    // Toggle S<->M. M->S is the interesting direction: the shadow now
    // treats an originally-dirty line as clean, so its next eviction
    // skips the writeback -- observable as a dirty_eviction delta vs
    // the unfaulted baseline.
    const uint8_t newState = (origState == TAG_M) ? TAG_S : TAG_M;
    it->second = newState;
    tagFaultsInjected++;
    tagFaultedLines.insert(line);

    origEnc = (line << 2) | origState;
    newEnc  = (line << 2) | newState;
    return true;
}
bool
NVMainMemory::NvmTagFaultInjectDeterministic(uint64_t seed, uint64_t mask,
                                             uint64_t &origEnc,
                                             uint64_t &newEnc)
{
    if (tagStoreLines.empty()) return false;

    std::vector<uint64_t> lines;
    lines.reserve(tagStoreLines.size());
    for (auto &kv : tagStoreLines) lines.push_back(kv.first);
    std::sort(lines.begin(), lines.end());

    uint64_t h = seed * 0x9E3779B97F4A7C15ULL ^ mask * 0xC2B2AE3D27D4EB4FULL
                 ^ lines.size() * 0x165667B19E3779F9ULL;
    h ^= h >> 30; h *= 0xBF58476D1CE4E5B9ULL;
    h ^= h >> 27; h *= 0x94D049BB133111EBULL;
    h ^= h >> 31;

    // Polarity (doc inverted per structural insight):
    //   mask LSB == 0 -> ARM-DROP on the NEWEST S-resident line. Its
    //     install was the read-fill of a still-being-written line, so its
    //     first dirty writeback is in the future; the RequestComplete
    //     gate suppresses it and the workload consumes stale data (real
    //     architectural SDC, not statistics).
    //   mask LSB == 1 -> legacy statistical mode: toggle a random
    //     resident line's state (observation only).
    const bool armDrop = ((mask & 1) == 0);

    if (armDrop) {
        // Arm "drop next dirty writeback". No line prediction needed:
        // under tiny-cache pressure another victim is imminent, and its
        // identity becomes known at capture time (RecordTagAccess).
        inc3Armed = true;
        inc3DropPkt = nullptr;
        inc3DroppedValid = false;
        origEnc = TAG_S;               // arming event encoding
        newEnc  = TAG_M;
        tagFaultsInjected++;
        return true;
    }

    // statistical mode
    const uint64_t line = lines[h % lines.size()];
    auto it = tagStoreLines.find(line);
    const uint8_t origState = it->second;
    const uint8_t newState = (origState == TAG_M) ? TAG_S : TAG_M;
    it->second = newState;
    tagFaultsInjected++;
    origEnc = (line << 2) | origState;
    newEnc  = (line << 2) | newState;
    return true;
}


void
NVMainMemory::DumpTagStore(bool mark_final)
{
    if (tagStoreCapacity == 0 || (mark_final && tagStoreDumped)) return;
    if (mark_final) tagStoreDumped = true;

    WriteTagStats(tagStoreOutputPath);
}

void
NVMainMemory::WriteTagStats(const std::string &path)
{
    std::ofstream out(path.c_str());
    if (!out.is_open()) {
        warn("NVMainMemory: cannot write tag store stats to %s",
             path.c_str());
        return;
    }

    out << "{\n"
        << "  \"tag_store\": {\n"
        << "    \"hits\": " << tagHits << ",\n"
        << "    \"misses\": " << tagMisses << ",\n"
        << "    \"installations\": " << tagInstalls << ",\n"
        << "    \"evictions\": " << tagEvictions << ",\n"
        << "    \"dirty_evictions\": " << tagDirtyEvictions << ",\n"
        << "    \"installs_S\": " << tagInstallS << ",\n"
        << "    \"installs_M\": " << tagInstallM << ",\n"
        << "    \"upgrades_S_to_M\": " << tagUpgradesSM << ",\n"
        << "    \"resident_lines\": " << tagStoreLines.size() << ",\n"
        << "    \"capacity_lines\": " << tagStoreCapacity << ",\n"
        << "    \"occupancy\": "
            << (tagStoreCapacity ? (double)tagStoreLines.size() / tagStoreCapacity : 0.0) << ",\n"
        << "    \"state_model\": \"S_on_read_fill_M_on_write\",\n"
        << "    \"tag_faults_injected\": " << tagFaultsInjected << ",\n"
        << "    \"tag_lost_writebacks\": " << tagLostWritebacks << ",\n"
        << "    \"wear_per_set\": [";
    for (size_t w = 0; w < tagWearPerSet.size(); ++w) {
        out << tagWearPerSet[w];
        if (w + 1 < tagWearPerSet.size()) out << ", ";
    }
    out << "]\n"
        << "  }\n"
        << "}\n";
}

void NVMainMemory::wakeup() {
    DPRINTF(NVMain, "NVMainMemory: wakeup() called.\n");
    DPRINTF(NVMainMin, "NVMainMemory: wakeup() called.\n");

    schedule(masterInstance->clockEvent, clockEdge());

    lastWakeup = curTick();
}


Port &
NVMainMemory::getPort(const std::string& if_name, PortID idx)
{
    if (if_name != "port") {
        return AbstractMemory::getPort(if_name, idx);
    } else {
        return port;
    }
}

void NVMainMemory::NVMainStatPrinter::process() {
    assert(nvmainPtr != NULL);

    assert(curTick() >= memory->lastWakeup);
    Tick stepCycles = (curTick() - memory->lastWakeup) / memory->clock;

    memory->m_nvmainGlobalEventQueue->Cycle(stepCycles);

    nvmainPtr->CalculateStats();
    std::ostream &refStream = (statStream.is_open()) ? statStream : std::cout;
    nvmainPtr->GetStats()->PrintAll(refStream);

    #if TU_DORTMUND
    delete nvmainPtr;
    nvmainPtr = nullptr;
    #endif
}

void NVMainMemory::NVMainStatReseter::process() {
    assert(nvmainPtr != NULL);

    nvmainPtr->ResetStats();
    nvmainPtr->GetStats()->ResetAll();
}

NVMainMemory::MemoryPort::MemoryPort(const std::string &_name,
                                     NVMainMemory &_memory)
    : SlavePort(_name, &_memory), memory(_memory), forgdb(_memory) {}

AddrRangeList NVMainMemory::MemoryPort::getAddrRanges() const {
    AddrRangeList ranges;
    ranges.push_back(memory.getAddrRange());
    return ranges;
}

void NVMainMemory::SetRequestData(NVMainRequest *request, PacketPtr pkt) {
    uint8_t *hostAddr;

    request->data.SetSize(pkt->getSize());
    request->oldData.SetSize(pkt->getSize());

    if (pkt->isRead())
    {

        // Request *dataReq = new Request(pkt->getAddr(), pkt->getSize(), 0, Request::funcRequestorId);
        std::shared_ptr<Request> dataReq = std::shared_ptr<Request>(new Request(
            pkt->getAddr(), pkt->getSize(), 0, Request::funcRequestorId));
        Packet *dataPkt = new Packet(dataReq, MemCmd::ReadReq);
        dataPkt->allocate();
        doFunctionalAccess(dataPkt);

        hostAddr = new uint8_t[pkt->getSize()];
        memcpy(hostAddr, dataPkt->getPtr<uint8_t>(), pkt->getSize());

        for (int i = 0; i < pkt->getSize(); i++) {
            request->oldData.SetByte(i, *(hostAddr + i));
            request->data.SetByte(i, *(hostAddr + i));
        }

        delete dataPkt;
        //delete dataReq;
        delete [] hostAddr;
    }
    else
    {
        //Request *dataReq = new Request(pkt->getAddr(), pkt->getSize(), 0, Request::funcRequestorId);
        std::shared_ptr<Request> dataReq = std::shared_ptr<Request>(new Request(
            pkt->getAddr(), pkt->getSize(), 0, Request::funcRequestorId));
        Packet *dataPkt = new Packet(dataReq, MemCmd::ReadReq);
        dataPkt->allocate();
        doFunctionalAccess(dataPkt);

        uint8_t *hostAddrT = new uint8_t[pkt->getSize()];
        memcpy(hostAddrT, dataPkt->getPtr<uint8_t>(), pkt->getSize());

        hostAddr = new uint8_t[pkt->getSize()];
        memcpy(hostAddr, pkt->getPtr<uint8_t>(), pkt->getSize());

        for (int i = 0; i < pkt->getSize(); i++) {
            request->oldData.SetByte(i, *(hostAddrT + i));
            request->data.SetByte(i, *(hostAddr + i));
        }

        delete dataPkt;
        // delete dataReq;
        delete[] hostAddrT;
        delete[] hostAddr;
    }
}

Tick NVMainMemory::MemoryPort::recvAtomic(PacketPtr pkt) {
    if (pkt->cacheResponding()) return 0;

    /*
     * calculate the latency. Now it is only random number
     */
    Tick latency = memory.lat;

    if (memory.lat_var != 0)
        latency += random_mt.random<Tick>(0, memory.lat_var);

    // FIM phase-14c INC-1: observe atomic-mode traffic too.
    memory.RecordTagAccess(pkt);

    /*
     *  if NVMain also needs the packet to warm up the inline cache, create the request
     */
    if (memory.NVMainWarmUp) {
        NVMainRequest *request = new NVMainRequest();

        memory.SetRequestData(request, pkt);

        if (!pkt->isRead() && !pkt->isWrite()) {
            // if it is neither read nor write, just return
            // well, speed may suffer a little bit...
            return latency;
        }

        #if TU_DORTMUND
        if(pkt->isWrite()){
            if(Nvmain_Write_PMU::instance != 0){
                Nvmain_Write_PMU::instance->triggerWrite();
            }
        }
        if(pkt->isRead()){
            if(Nvmain_Read_PMU::instance != 0){
                Nvmain_Read_PMU::instance->triggerRead();
            }
        }
        #endif

        /* initialize the request so that NVMain can correctly serve it */
        request->access = UNKNOWN_ACCESS;
        request->address.SetPhysicalAddress(pkt->req->getPaddr());
        request->status = MEM_REQUEST_INCOMPLETE;
        request->type = (pkt->isRead()) ? READ : WRITE;
        request->owner = (NVMObject *)&memory;
        if(pkt->req->hasPC()) request->programCounter = pkt->req->getPC();
        if(pkt->req->hasContextId()) request->threadId = pkt->req->contextId();

        /*
         * Issue the request to NVMain as an atomic request
         */
        memory.masterInstance->m_nvmainPtr->IssueAtomic(request);

        delete request;
    }

    /*
     * do the memory access to get the read data and change the response tag
     */
    memory.access(pkt);

    return latency;
}

void NVMainMemory::MemoryPort::recvFunctional(PacketPtr pkt) {
    pkt->pushLabel(memory.name());

    memory.doFunctionalAccess(pkt);

    for (std::deque<PacketPtr>::iterator i = memory.responseQueue.begin();
         i != memory.responseQueue.end(); ++i)
        pkt->trySatisfyFunctional(*i);

    pkt->popLabel();
}

bool NVMainMemory::MemoryPort::recvTimingReq(PacketPtr pkt) {
    /* added by Tao @ 01/24/2013, just copy the code from SimpleMemory */
    /// @todo temporary hack to deal with memory corruption issues until
    /// 4-phase transactions are complete
    for (int x = 0; x < memory.pendingDelete.size(); x++)
        delete memory.pendingDelete[x];
    memory.pendingDelete.clear();

    if (pkt->cacheResponding()) {
        memory.pendingDelete.push_back(pkt);
        return true;
    }

    if (!pkt->isRead() && !pkt->isWrite()) {
        DPRINTF(NVMain, "NVMainMemory: Received a packet that is neither read nor write.\n");
        DPRINTF(NVMainMin, "NVMainMemory: Received a packet that is neither read nor write.\n");

        bool needsResponse = pkt->needsResponse();

        memory.access(pkt);
        if (needsResponse) {
            assert(pkt->isResponse());

            pkt->headerDelay = pkt->payloadDelay = 0;

            memory.responseQueue.push_back(pkt);

            memory.ScheduleResponse();
        } else {
            memory.pendingDelete.push_back(pkt);
        }

        return true;
    }

    #if TU_DORTMUND
    if(pkt->isWrite()){
            if(Nvmain_Write_PMU::instance != 0){
                Nvmain_Write_PMU::instance->triggerWrite();
            }
        }
    if(pkt->isRead()){
            if(Nvmain_Read_PMU::instance != 0){
                Nvmain_Read_PMU::instance->triggerRead();
            }
        }
    #endif

    if (memory.retryRead || memory.retryWrite) {
        DPRINTF(NVMain,
                "nvmain_mem.cc: Received request while waiting for retry!\n");
        DPRINTF(NVMainMin,
                "nvmain_mem.cc: Received request while waiting for retry!\n");
        return false;
    }

    // Bus latency is modeled in NVMain.
    pkt->headerDelay = pkt->payloadDelay = 0;

    NVMainRequest *request = new NVMainRequest();

    bool canQueue, enqueued = false;

    memory.SetRequestData(request, pkt);

    /*
     *  NVMain expects linear addresses, so hack: If we are not the master
     *  instance, assume there are two channels because 3GB-4GB is skipped
     *  in X86 and subtract 1GB.
     *
     *  TODO: Have each channel communicate it's address range to determine
     *  this fix up value.
     */
    uint64_t addressFixUp = 0;

/**
 * // BUG:
 * THE_ISA, X86_ISA and ARM_ISA do not seem to be defined anymore (As the header
 * file, which is not present with new Gem5 was commented out). This seems
 * to be the case since Stefan combined the most recent version of Gem5 with
 * the most recent version of NVMain2.0. Double checked it: Gem5 does not
 * provide those ISA information anymore (before it also used them in multiple
 * cases, not anymore) but the most recent version of NVMain2.0 still requires
 * them. It was used for a bugfix within NVMain2.0. However: Last NVMain2.0 commit was in
 * Aug. 2018. Therefore this may be outdated and the bugfix may not be required anymore.
 * Unsure how to verify. How to proceed?
 */

/* FIM phase-14a: implements the TODO above instead of guessing per-ISA
 * constants. Each instance already knows the address range gem5 assigned
 * it, so the offset that makes NVMain see device-relative addresses is
 * simply that range's base.
 *
 * This subsumes both hardcoded cases: on ARM, where main memory starts at
 * 0x8000_0000, start() returns exactly the old constant. On x86 and
 * RISC-V it returns the right value rather than one borrowed from another
 * memory map.
 *
 * The old code was wrong for RISC-V. gem5 places SE-mode physical
 * addresses near zero and Ruby.py builds its ranges from 0x0, so
 * `paddr - 0x8000_0000` underflowed: a request for 0x440 reached NVMain
 * as 0xffffffff80000440 (verified against nvmain.nvt, 2026-07-31). The
 * decode still produced a bank, which is why this went unnoticed.
 *
 * It was also wrong for any configuration with more than one instance:
 * the master/non-master split applied a different constant to each,
 * whereas interleaved ranges need each instance offset by its own base.
 */
    addressFixUp = memory.getAddrRange().start();

    request->access = UNKNOWN_ACCESS;
    request->address.SetPhysicalAddress(pkt->req->getPaddr() - addressFixUp);
    request->status = MEM_REQUEST_INCOMPLETE;
    request->type = (pkt->isRead()) ? READ : WRITE;
    request->owner = (NVMObject *)&memory;

    if(pkt->req->hasPC()) request->programCounter = pkt->req->getPC();
    if(pkt->req->hasContextId()) request->threadId = pkt->req->contextId();

    /* Call hooks here manually, since there is no one else to do it. */
    std::vector<NVMObject *>& preHooks  = memory.masterInstance->GetHooks( NVMHOOK_PREISSUE );
    std::vector<NVMObject *>& postHooks = memory.masterInstance->GetHooks( NVMHOOK_POSTISSUE );
    std::vector<NVMObject *>::iterator it;

    canQueue = memory.masterInstance->GetChild()->IsIssuable(request);

    if (canQueue) {
        /* Call pre-issue hooks */
        for (it = preHooks.begin(); it != preHooks.end(); it++) {
            (*it)->SetParent(memory.masterInstance);
            (*it)->IssueCommand(request);
        }

        enqueued = memory.masterInstance->GetChild()->IssueCommand(request);
        assert(enqueued == true);

        NVMainMemoryRequest *memRequest = new NVMainMemoryRequest;

        memRequest->request = request;
        memRequest->packet = pkt;
        memRequest->issueTick = curTick();
        memRequest->atomic = false;

        DPRINTF(NVMain, "nvmain_mem.cc: Enqueued Mem request for 0x%x of type %s\n", request->address.GetPhysicalAddress( ), ((pkt->isRead()) ? "READ" : "WRITE") );

        /* See if we need to reschedule the wakeup event sooner. */
        ncycle_t nextEvent = memory.masterInstance->m_nvmainGlobalEventQueue->GetNextEvent(NULL);
        DPRINTF(NVMain, "NVMainMemory: Next event after issue is %d\n", nextEvent);
        if( nextEvent < memory.nextEventCycle && masterInstance->clockEvent.scheduled() )
        {
            ncycle_t currentCycle = memory.masterInstance->m_nvmainGlobalEventQueue->GetCurrentCycle();

            // assert(nextEvent >= currentCycle);
            ncycle_t stepCycles;
            if (nextEvent > currentCycle)
                stepCycles = nextEvent - currentCycle;
            else
                stepCycles = 1;

            Tick nextWake = curTick() + memory.clock * static_cast<Tick>(stepCycles);

            DPRINTF(NVMain, "NVMainMemory: Next event: %d CurrentCycle: %d\n", nextEvent, currentCycle);
            DPRINTF(NVMain, "NVMainMemory: Rescheduled wake at %d after %d cycles\n", nextWake, stepCycles);

            memory.nextEventCycle = nextEvent;
            memory.ScheduleClockEvent(nextWake);
        } else if (!masterInstance->clockEvent.scheduled()) {
            ncycle_t currentCycle = memory.masterInstance->m_nvmainGlobalEventQueue->GetCurrentCycle();

            // assert(nextEvent >= currentCycle);
            ncycle_t stepCycles = nextEvent - currentCycle;
            if (stepCycles == 0 || nextEvent < currentCycle) {
		 stepCycles = 1;
	     }

            Tick nextWake = curTick() + memory.clock * static_cast<Tick>(stepCycles);

            memory.nextEventCycle = nextEvent;
            memory.ScheduleClockEvent(nextWake);
        }

        memory.masterInstance->m_request_map.insert(std::pair<NVMainRequest *, NVMainMemoryRequest *>(request, memRequest));
        memory.m_requests_outstanding++;

        // FIM phase-14c: record exactly once per ACCEPTED issue (post-
        // IsIssuable, so queue-full retries no longer double-count), but
        // BEFORE the synchronous write early-response below: the INC-3
        // drop latch captures its victim packet inside RecordTagAccess,
        // and RequestComplete performs the matching check. Capture must
        // precede check or the drop can never fire on the write path.
        memory.RecordTagAccess(pkt);

        /*
         *  It seems gem5 will block until the packet gets a response, so create
         * a copy of the request, so the memory controller has it, then delete
         * the original copy to respond to the packet.
         */
        if (request->type == WRITE) {
            NVMainMemoryRequest *requestCopy = new NVMainMemoryRequest();

            requestCopy->request = new NVMainRequest();
            *(requestCopy->request) = *request;
            requestCopy->packet = pkt;
            requestCopy->issueTick = curTick();
            requestCopy->atomic = false;

            memRequest->packet = NULL;

            memory.masterInstance->m_request_map.insert(std::pair<NVMainRequest *, NVMainMemoryRequest *>(requestCopy->request, requestCopy));
            memory.m_requests_outstanding++;

            memory.RequestComplete(requestCopy->request);
        }

        /* Call post-issue hooks. */
        if (request != NULL) {
            for (it = postHooks.begin(); it != postHooks.end(); it++) {
                (*it)->SetParent(&memory);
                (*it)->IssueCommand(request);
            }
        }
    } else {
        DPRINTF(
            NVMain,
            "nvmain_mem.cc: Can not enqueue Mem request for 0x%x of type %s\n",
            request->address.GetPhysicalAddress(),
            ((pkt->isRead()) ? "READ" : "WRITE"));
        DPRINTF(
            NVMainMin,
            "nvmain_mem.cc: Can not enqueue Mem request for 0x%x of type %s\n",
            request->address.GetPhysicalAddress(),
            ((pkt->isRead()) ? "READ" : "WRITE"));

        if (pkt->isRead()) {
            memory.retryRead = true;
        } else {
            memory.retryWrite = true;
        }

        delete request;
        request = NULL;
    }

    return enqueued;
}

Tick NVMainMemory::doAtomicAccess(PacketPtr pkt) {
    access(pkt);
    return static_cast<Tick>(m_avgAtomicLatency);
}

void NVMainMemory::doFunctionalAccess(PacketPtr pkt) {
	functionalAccess(pkt);
}

DrainState NVMainMemory::drain() {
    if (!masterInstance->m_request_map.empty()) {
        return DrainState::Draining;
    } else {
        return DrainState::Drained;
    }
}

void NVMainMemory::MemoryPort::recvRespRetry() {
	memory.recvRetry();
}

void NVMainMemory::MemoryPort::recvRetry() {
	memory.recvRetry();
}

void NVMainMemory::recvRetry() {
    DPRINTF(NVMain, "NVMainMemory: recvRetry() called.\n");
    DPRINTF(NVMainMin, "NVMainMemory: recvRetry() called.\n");

    retryResp = false;
    SendResponses();
}

bool NVMainMemory::RequestComplete(NVM::NVMainRequest *req) {
    bool isRead = (req->type == READ || req->type == READ_PRECHARGE);
    bool isWrite = (req->type == WRITE || req->type == WRITE_PRECHARGE);

    /* Ignore bus read/write requests generated by the banks. */
    if (req->type == BUS_WRITE || req->type == BUS_READ) {
        delete req;
        return true;
    }

    NVMainMemoryRequest *memRequest;
    std::map<NVMainRequest *, NVMainMemoryRequest *>::iterator iter;

    // Find the mem request pointer in the map.
    assert(masterInstance->m_request_map.count(req) != 0);
    iter = masterInstance->m_request_map.find(req);
    memRequest = iter->second;

    if (!memRequest->atomic) {
        bool respond = false;

        NVMainMemory *ownerInstance = dynamic_cast<NVMainMemory *>(req->owner);
        assert(ownerInstance != NULL);

        if (memRequest->packet) {
            respond = memRequest->packet->needsResponse();
            // FIM phase-14c INC-3: functional writeback gate. A faulted
            // shadow state (M flipped to S) makes this dirty writeback
            // "redundantly eliminated" -- the backing store keeps the
            // OLD bytes, so every later read of that line returns stale
            // data. Genuine architectural corruption, not statistics.
            //
            // Implementation subtlety: AbstractMemory::access() also
            // MUTATES the packet (converts WriteReq -> response), so we
            // cannot simply skip it -- that asserts in sendResp. The
            // correct drop is: snapshot the old bytes, run the normal
            // lifecycle, then functionally restore the old bytes.
            const bool inc3_drop =
                (ownerInstance->inc3DropPkt == memRequest->packet)
                && ownerInstance->inc3DropPkt != nullptr;
            if (inc3_drop) ownerInstance->inc3DropPkt = nullptr;

            if (inc3_drop) {
                const Addr da = memRequest->packet->getAddr();
                const unsigned dsz = memRequest->packet->getSize();
                panic_if(dsz > 64,
                         "INC-3 drop: packet size %u exceeds snapshot "
                         "buffer", dsz);
                ownerInstance->tagLostWritebacks++;
                uint8_t stale[64];
                auto snap_req = std::make_shared<Request>(
                    da, dsz, 0, Request::funcRequestorId);
                Packet snap(snap_req, MemCmd::ReadReq);
                snap.dataStatic(stale);
                ownerInstance->functionalAccess(&snap);
                DPRINTF(NVMain,
                    "nvmain_mem.cc: INC-3 dropping writeback to %#x "
                    "(faulted tag says clean)\n", da);
                ownerInstance->access(memRequest->packet);
                auto rst_req = std::make_shared<Request>(
                    da, dsz, 0, Request::funcRequestorId);
                Packet rst(rst_req, MemCmd::WriteReq);
                rst.dataStatic(stale);
                ownerInstance->functionalAccess(&rst);
                ownerInstance->inc3DroppedValid = true;
            } else {
                ownerInstance->access(memRequest->packet);
            }
        }

        for (auto retryIter = masterInstance->allInstances.begin();
             retryIter != masterInstance->allInstances.end(); retryIter++) {
            if ((*retryIter)->retryRead && (isRead || isWrite)) {
                (*retryIter)->retryRead = false;
                (*retryIter)->port.sendRetryReq();
            }
            if ((*retryIter)->retryWrite && (isRead || isWrite)) {
                (*retryIter)->retryWrite = false;
                (*retryIter)->port.sendRetryReq();
            }
        }

        DPRINTF(NVMain, "Completed Mem request for 0x%x of type %s\n", req->address.GetPhysicalAddress( ), (isRead ? "READ" : "WRITE"));

        if (respond) {
            ownerInstance->responseQueue.push_back(memRequest->packet);
            ownerInstance->ScheduleResponse();

            delete req;
            delete memRequest;
        } else {
            if (memRequest->packet)
                ownerInstance->pendingDelete.push_back(memRequest->packet);

            CheckDrainState();

            delete req;
            delete memRequest;
        }
    } else {
        delete req;
        delete memRequest;
    }

    masterInstance->m_request_map.erase(iter);
    // assert(m_requests_outstanding > 0);
    m_requests_outstanding--;

    return true;
}

void NVMainMemory::SendResponses() {
    if (responseQueue.empty() || retryResp == true) {
	return;
    }

    bool success = port.sendTimingResp(responseQueue.front());

    if (success) {
        DPRINTF(NVMain, "NVMainMemory: Sending response.\n");

        responseQueue.pop_front();

        if (!responseQueue.empty()) {
	     ScheduleResponse();
	 }

        CheckDrainState();
    } else {
        DPRINTF(NVMain, "NVMainMemory: Retrying response.\n");
        DPRINTF(NVMainMin, "NVMainMemory: Retrying response.\n");

        retryResp = true;
    }
}

void NVMainMemory::CheckDrainState() {
    if (drainManager != NULL && masterInstance->m_request_map.empty()) {
        DPRINTF(NVMain, "NVMainMemory: Drain completed.\n");
        DPRINTF(NVMainMin, "NVMainMemory: Drain completed.\n");

        drainManager->signalDrainDone();
        drainManager = NULL;
    }
}

void NVMainMemory::ScheduleResponse() {
    if (!respondEvent.scheduled()) {
	 schedule(respondEvent, curTick() + clock);
    }
}

void NVMainMemory::ScheduleClockEvent(Tick nextWake) {
    if (!masterInstance->clockEvent.scheduled())
        schedule(masterInstance->clockEvent, nextWake);
    else
        reschedule(masterInstance->clockEvent, nextWake);
}

void NVMainMemory::serialize(CheckpointOut &cp) const {
    if (masterInstance != this) {
	 return;
    }

    std::string nvmain_chkpt_dir = "";

    if (m_nvmainConfig->KeyExists("CheckpointDirectory"))
        nvmain_chkpt_dir = m_nvmainConfig->GetString("CheckpointDirectory");

    if (nvmain_chkpt_dir != "") {
        std::cout << "NVMainMemory: Writing to checkpoint directory " << nvmain_chkpt_dir << std::endl;

        m_nvmainPtr->CreateCheckpoint(nvmain_chkpt_dir);
    }
}

void NVMainMemory::unserialize(CheckpointIn &cp) {
    if (masterInstance != this) {
	 return;
    }

    std::string nvmain_chkpt_dir = "";

    if (m_nvmainConfig->KeyExists("CheckpointDirectory"))
        nvmain_chkpt_dir = m_nvmainConfig->GetString("CheckpointDirectory");

    if (nvmain_chkpt_dir != "") {
        std::cout << "NVMainMemory: Reading from checkpoint directory " << nvmain_chkpt_dir << std::endl;

        m_nvmainPtr->RestoreCheckpoint(nvmain_chkpt_dir);
    }
}

void NVMainMemory::tick() {
    // Cycle memory controller
    if (masterInstance == this) {
        /* Keep NVMain in sync with gem5. */
        assert(curTick() >= lastWakeup);
        ncycle_t stepCycles = (curTick() - lastWakeup) / clock;

        DPRINTF(NVMain, "NVMainMemory: Stepping %d cycles\n", stepCycles);
        m_nvmainGlobalEventQueue->Cycle(stepCycles);

        lastWakeup = curTick();

        ncycle_t nextEvent;

        nextEvent = m_nvmainGlobalEventQueue->GetNextEvent(NULL);
        if (nextEvent != std::numeric_limits<ncycle_t>::max()) {
            ncycle_t currentCycle = m_nvmainGlobalEventQueue->GetCurrentCycle();

            assert(nextEvent >= currentCycle);
            stepCycles = nextEvent - currentCycle;

            Tick nextWake = curTick() + clock * static_cast<Tick>(stepCycles);

            DPRINTF(NVMain, "NVMainMemory: Next event: %d CurrentCycle: %d\n", nextEvent, currentCycle);
            DPRINTF(NVMain, "NVMainMemory: Schedule wake for %d\n", nextWake);

            nextEventCycle = nextEvent;
            ScheduleClockEvent(nextWake);
        }
    }
}

NVMainMemory *NVMainMemoryParams::create() const {
    return new NVMainMemory(this);
}
