"""Compile the FIMController code paths of a D1 single-run image against gem5's
own BaseCache::functionalAccess, Packet::trySatisfyFunctional and the
memory read, with one cache line, and check what a state dump reads,
when a cache flip counts as resident and where the window closes.
Usage: python3 probe_fim_controller.py [SIM_ROOT] (default: this checkout)."""
import os, subprocess, sys, tempfile
from pathlib import Path

root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[3]
base = (root / "gem5/src/mem/cache/base.cc").read_text()
packet = (root / "gem5/src/mem/packet.cc").read_text()
memory = (root / "gem5/src/mem/abstract_mem.cc").read_text()
fim = (root / "integration/simobjects-fim/fim/fim_controller.cc").read_text()


def method(src, start):
    a = src.index(start)
    return src[a:src.index("\n}", a) + 2]


cache_access = method(base, "BaseCache::functionalAccess(PacketPtr pkt, bool from_cpu_side)")
packet_access = method(packet, "Packet::trySatisfyFunctional(Printable *obj")
memread = memory[memory.index("if (pkt->isRead())", memory.index("AbstractMemory::functionalAccess")):]
memread = memread[:memread.index(" else if (pkt->isWrite())")]
read_through = method(fim, "readThroughCache(BaseCache *cache, Addr addr, uint8_t *buf, uint64_t size)")
residency = fim[fim.index("bool resident = !faultLineWritten"):]
residency = residency[:residency.index(";") + 1]
on_update = method(fim, "FIMController::onCacheDataUpdate(const BaseCache::DataUpdate &update)")
note_write = method(fim, "FIMController::noteWriteToFaultLine(Addr addr, uint64_t size)")
apply_poke = method(fim, "FIMController::applyPoke(const Poke &poke)")
on_commit = method(fim, "FIMController::onInstCommit(const uint64_t &val)")
on_pc = method(fim, "FIMController::onInstCommitPC(const Addr &pc)")
dump_once = method(fim, "FIMController::dumpStateOnce()")

src = r"""
#include <algorithm>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
using Addr = uint64_t;
#define DPRINTF(...) (void)0
#define TRACE_PACKET(...) (void)0
#define inform(...) (void)0
#define panic(...) std::abort()
struct Printable {};
struct PrintReqState { void printObj(Printable*) {} };
template <class T> T safe_cast(void *p) {return static_cast<T>(p);}
struct Packet {
    uint8_t data = 0;
    std::vector<bool> bytesValid;
    bool _isSecure = false, response = false;
    void *senderState = nullptr;
    Addr getAddr() const { return 64; }
    Addr getBlockAddr(int) const { return 64; }
    int getSize() const { return 1; }
    bool isSecure() const { return false; }
    bool isPrint() const { return false; }
    bool isRead() const { return true; }
    bool isWrite() const { return false; }
    void pushLabel(const char*) {}
    void popLabel() {}
    void makeResponse() { response=true; }
    template <class T> T* getPtr() {return reinterpret_cast<T*>(&data);}
    template <class T> const T* getConstPtr() const {return reinterpret_cast<const T*>(&data);}
    void setData(const uint8_t *p) { std::memcpy(&data, p, getSize()); }
    bool trySatisfyFunctional(Printable*, Addr, bool, int, uint8_t*);
};
using PacketPtr = Packet*;
struct CacheBlk {
    enum { DirtyBit };
    bool dirty = false, valid = true;
    uint8_t bytes[64] = {0x23};
    uint8_t *data = bytes;
    bool isValid() const {return valid;}
    bool isSet(int) const {return dirty;}
};
struct BaseTags {
    CacheBlk blk; bool holds = true;
    CacheBlk *findBlock(Addr a, bool) {return (holds && a == 64) ? &blk : nullptr;}
};
using Tags = BaseTags;
struct MSHR { bool inService=false; bool isPendingModified() {return false;} };
struct CacheBlkPrintWrapper : Printable { explicit CacheBlkPrintWrapper(CacheBlk*) {} };
struct Port {
    uint8_t backingByte = 0x22;
    MSHR *findMatch(Addr, bool) {return nullptr;}
    bool trySatisfyFunctional(PacketPtr) {return false;}
    bool isSnooping() const {return false;}
    void sendFunctional(PacketPtr pkt) {
        const uint8_t *pmemAddr = &backingByte, *host_addr = pmemAddr;
        MEMORY_READ
    }
    void sendFunctionalSnoop(PacketPtr) {}
};
struct BaseCache {
    struct DataUpdate { Addr addr; bool isSecure; std::vector<uint64_t> oldData, newData; };
    BaseTags only;
    BaseTags *tags = &only;
    Port cpuSidePort, mshrQueue, writeBuffer, memSidePort;
    int blkSize = 64;
    const char* name() {return "L1D";}
    Addr getBlockSize() const {return 64;}
    BaseTags *getTags() const {return tags;}
    Addr fimGetBlockAddr(CacheBlk*) const {return 64;}
    void functionalAccess(PacketPtr, bool);
};
bool PACKET_METHOD
void CACHE_METHOD
static void READ_THROUGH

// A load of the observable byte as the state dump now reads it.
uint8_t observe(BaseCache &c) {
    Packet pkt;
    c.functionalAccess(&pkt, true);
    uint8_t b = pkt.data;
    readThroughCache(&c, 64, &b, 1);
    return b;
}

struct Count { uint64_t n = 0; uint64_t value() const { return n; } };
struct System { unsigned cacheLineSize() const { return 64; } };
struct Cpu {
    struct { Count numInsts; } baseStats;
    System sys, *system = &sys;
    Cpu* getContext(int) { return this; }
    int getReg(int) const { return 0; }
};
namespace RiscvISA { constexpr int intRegClass[32] = {}; }
using ThreadContext = Cpu;
template <class T> T htole(T v) { return v; }
// The functional write a poke makes: it lands in the line and in memory,
// and no Data Update probe fires (BaseCache::functionalAccess).
uint8_t *pokedLine = nullptr;
struct PortProxy {
    PortProxy(ThreadContext*, unsigned) {}
    void writeBlob(Addr a, const void *p, int n) {
        if (pokedLine && a >= 64 && a < 128)
            std::memcpy(pokedLine + (a - 64), p, std::min<int>(n, 128 - a));
    }
};
bool pendingExit = false;
void exitSimLoopNow(const char*) { pendingExit = true; }
struct FIMController {
    Cpu instance;
    Cpu *cpu = &instance;
    BaseCache *targetCache = nullptr;
    bool injected=false, permanentFault=false, warmupComplete=true, injectAttempted=false;
    struct { bool active=false; } permanentFaultState;
    uint64_t warmupInstructions=0, committedInsts=6211679, injectAtInstruction=6211681;
    static constexpr uint64_t ICOUNT_UNSET=UINT64_MAX;
    uint64_t fimInitAddr=0, fimInitIcount=316776, fimExitAddr=0x400009c6, fimExitIcount=ICOUNT_UNSET;
    int64_t fimExitA0=0;
    bool fimExitA0Valid=false, exitAtPcDone=false, windowClosed=false, stateDumped=false;
    Addr exitAtPc=fimExitAddr;
    std::string stateDumpFile = "dump.json";
    int dumps = 0; uint64_t dumpedAt = 0;
    CacheBlk *faultBlk = nullptr; Addr faultBlkAddr = 64; bool faultLineWritten = false;
    struct Poke { Addr pc; Addr addr; uint64_t value; uint8_t size; };
    std::vector<Poke> pokes;
    void reapplyPermanentFault() {}
    void applyPoke(const Poke&);
    void noteWriteToFaultLine(Addr addr, uint64_t size);
    void injectFault() { injected = true; }
    void dumpState() { dumps++; dumpedAt = cpu->baseStats.numInsts.value(); }
    void dumpStateOnce();
    void onInstCommit(const uint64_t&);
    void onInstCommitPC(const Addr&);
    void onCacheDataUpdate(const BaseCache::DataUpdate &update);
    void retire(Addr pc) {
        cpu->baseStats.numInsts.n++;
        onInstCommit(1);
        onInstCommitPC(pc);
    }
};
void COMMIT_METHOD
void PC_METHOD
void DUMP_ONCE
void ON_UPDATE
void NOTE_WRITE
void APPLY_POKE

bool at_exit(FIMController &f, BaseCache* targetCache, CacheBlk *faultBlk, Addr faultBlkAddr,
             int faultOffset, uint8_t faultByte) {
    bool faultLineWritten = f.faultLineWritten;
    RESIDENCY
    return resident;
}

int main() {
    BaseCache cache;
    auto &blk = cache.only.blk;
    // SIM-2: the observable byte is 0x23 in the L1D (upset), 0x22 in DRAM.
    blk.dirty = false;
    std::printf("clean resident L1D byte 0x23, DRAM 0x22: observed %#x\n", observe(cache));
    assert(observe(cache) == 0x23);
    blk.dirty = true;
    std::printf("dirty resident L1D byte 0x23, DRAM 0x22: observed %#x\n", observe(cache));
    assert(observe(cache) == 0x23);
    cache.only.holds = false;
    std::printf("byte only in DRAM 0x22: observed %#x\n", observe(cache));
    assert(observe(cache) == 0x22);
    cache.only.holds = true;

    // SIM-3: flip 0x22 -> 0x23; the program then stores 0x23 there.
    FIMController f;
    f.targetCache = &cache;
    f.faultBlk = &blk;
    const uint8_t flipped = 0x23;
    assert(at_exit(f, &cache, &blk, 64, 0, flipped));          // untouched: resident
    f.onCacheDataUpdate({64, false, {}, {}});                  // the store's Data Update
    bool r = at_exit(f, &cache, &blk, 64, 0, flipped);
    std::printf("after a store of the same value: resident=%d\n", r);
    assert(!r);
    FIMController g; g.faultBlk = &blk;
    g.onCacheDataUpdate({128, false, {}, {}});                 // another line
    assert(!g.faultLineWritten);

    // A --poke of the flipped byte with its flipped value: a functional
    // write, which no Data Update reports.
    blk.bytes[0] = flipped;
    FIMController k; k.targetCache = &cache; k.faultBlk = &blk;
    pokedLine = blk.bytes;
    k.applyPoke({0, 64, flipped, 1});
    r = at_exit(k, &cache, &blk, 64, 0, flipped);
    std::printf("after a poke of the same value: line_written=%d resident=%d\n",
                k.faultLineWritten, r);
    assert(k.faultLineWritten && !r);
    FIMController m; m.targetCache = &cache; m.faultBlk = &blk;
    m.applyPoke({0, 128, 0, 8});                               // the next line
    m.applyPoke({0, 56, 0, 8});                                // the line before
    assert(!m.faultLineWritten);
    m.applyPoke({0, 60, 0, 8});                                // straddles into it
    assert(m.faultLineWritten);
    FIMController w; w.targetCache = &cache; w.faultBlk = &blk; w.windowClosed = true;
    w.applyPoke({0, 64, 0, 1});                                // after fim_exit
    assert(!w.faultLineWritten);
    pokedLine = nullptr;
    blk.bytes[0] = 0x23;

    // SIM-1: the fault is armed one retirement past fim_exit.
    FIMController p;
    p.cpu->baseStats.numInsts.n = 6211679;
    p.retire(p.exitAtPc);                                      // fim_exit commits: 6211680
    p.retire(p.exitAtPc + 2);                                  // same commit group: 6211681
    std::printf("fim_exit at %llu, dump taken %d time(s) at %llu, injected after it=%d\n",
                (unsigned long long)p.fimExitIcount, p.dumps,
                (unsigned long long)p.dumpedAt, p.injected);
    assert(pendingExit && !p.injected && p.dumps == 1 && p.dumpedAt == p.fimExitIcount);
    p.dumpStateOnce();                                         // the exit callback
    assert(p.dumps == 1);
    // A fault at fim_exit itself still lands, before the window closes.
    FIMController q; q.injectAtInstruction = 6211680;
    q.cpu->baseStats.numInsts.n = 6211679;
    q.retire(q.exitAtPc);
    assert(q.injected && q.dumps == 1);
    std::puts("all checks hold");
}
"""
for token, value in [("MEMORY_READ", memread), ("PACKET_METHOD", packet_access),
                     ("CACHE_METHOD", cache_access), ("READ_THROUGH", read_through),
                     ("RESIDENCY", residency), ("ON_UPDATE", on_update),
                     ("NOTE_WRITE", note_write), ("APPLY_POKE", apply_poke),
                     ("COMMIT_METHOD", on_commit), ("PC_METHOD", on_pc),
                     ("DUMP_ONCE", dump_once)]:
    src = src.replace(token, value)
with tempfile.TemporaryDirectory() as work:
    here = Path(work)
    (here / "probe.cc").write_text(src)
    subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-w", str(here / "probe.cc"),
                    "-o", str(here / "probe")], check=True)
    subprocess.run([str(here / "probe")], check=True)
