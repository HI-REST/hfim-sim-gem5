/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors */
/* SPDX-License-Identifier: MIT */

/* Built by check_injector_methods.py, which copies the production methods
 * into the .inc files. Everything here is a stand-in that records. */

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <list>
#include <map>
#include <memory>
#include <random>
#include <string>
#include <unordered_map>
#include <vector>

#include "base/bitfield.hh"
#include "base/cprintf.hh"
#include "base/types.hh"

using namespace gem5;

#define CHECK(cond) do { if (!(cond)) { \
    std::fprintf(stderr, "%s:%d: failed: %s\n", __FILE__, __LINE__, #cond); \
    std::fprintf(stderr, "log:\n%s", logText().c_str()); \
    std::exit(1); } } while (0)

namespace gem5
{

std::vector<std::string> logLines;
std::string
logText()
{
    std::string all;
    for (const auto &line : logLines) all += "  " + line + "\n";
    return all;
}
bool
logged(const std::string &text)
{
    for (const auto &line : logLines)
        if (line.find(text) != std::string::npos) return true;
    return false;
}

#define inform(...) logLines.push_back(csprintf(__VA_ARGS__))
#define warn(...) logLines.push_back(csprintf(__VA_ARGS__))
#define DPRINTF(...) ((void)0)
#define fatal_if(cond, ...) CHECK(!(cond))
#define panic_if(cond, ...) CHECK(!(cond))
#define gem5_assert(cond, ...) CHECK(cond)

using PacketId = uint64_t;
Tick curTick() { return 7; }

struct Random
{
    std::mt19937_64 gen{5489};
    unsigned draws = 0;
    void init(uint32_t s) { gen.seed(s); draws = 0; }
    template <typename T> T
    random(T low, T high)
    {
        ++draws;
        return std::uniform_int_distribution<T>(low, high)(gen);
    }
} random_mt;

struct Request
{
    using Flags = uint64_t;
    static constexpr int funcRequestorId = 0, wbRequestorId = 0;
    static constexpr Flags SECURE = 1;
    Addr addr; unsigned size; bool uncacheable = false;
    std::vector<bool> enabled;
    const std::vector<bool> &getByteEnable() const { return enabled; }
    Request(Addr a, unsigned s, int, int) : addr(a), size(s) {}
    void setFlags(Flags) {}
    void taskId(int) {}
    bool isUncacheable() const { return uncacheable; }
    Flags getDest() const { return 0; }
};
using RequestPtr = std::shared_ptr<Request>;

struct MemCmd
{
    enum Command { ReadReq, ReadExReq, WriteReq, WritebackDirty,
                   WritebackClean, WriteClean, CleanSharedReq };
};

struct Packet
{
    RequestPtr req; MemCmd::Command cmd; PacketId id = 0;
    std::vector<uint8_t> own; uint8_t *data = nullptr;
    Tick headerDelay = 0, payloadDelay = 0;
    bool sharers = false, responding = false, bad = false;
    Packet(const RequestPtr &r, MemCmd::Command c, int = 0, PacketId i = 0)
        : req(r), cmd(c), id(i) {}
    Packet(const Packet *p, bool, bool) : Packet(*p) {}
    void allocate() { own.assign(getSize(), 0); data = own.data(); }
    template <typename T> void dataStatic(T *p) { data = p; }
    template <typename T> T *getPtr() { return data; }
    Addr getAddr() const { return req->addr; }
    unsigned getSize() const { return req->size; }
    unsigned getOffset(unsigned blk) const { return req->addr & (blk - 1); }
    void setDataFromBlock(const uint8_t *line, int blk)
    { std::memcpy(data, line + getOffset(blk), getSize()); }
    bool isRead() const
    { return cmd == MemCmd::ReadReq || cmd == MemCmd::ReadExReq; }
    bool isInvalidate() const { return cmd == MemCmd::ReadExReq; }
    bool needsWritable() const { return isInvalidate(); }
    bool isClean() const { return cmd == MemCmd::CleanSharedReq; }
    bool isRequest() const { return true; }
    bool isMaskedWrite() const { return !req->enabled.empty(); }
    bool isResponse() const { return false; }
    bool needsResponse() const { return true; }
    bool hasData() const { return isRead(); }
    bool mustCheckAbove() const { return false; }
    bool isBlockCached() const { return false; }
    bool satisfied() const { return false; }
    bool hasSharers() const { return sharers; }
    bool cacheResponding() const { return responding; }
    void setHasSharers() { sharers = true; }
    void setCacheResponding() { responding = true; }
    void setBadAddress() { bad = true; }
    void setBlockCached() {}
    void setSatisfied() {}
    void setWriteThrough() {}
    void setExpressSnoop() {}
    void setResponderHadWritable() {}
    void copyResponderFlags(const Packet *) {}
    void makeAtomicResponse() {}
    std::string print() const { return ""; }
};
using PacketPtr = Packet *;
using PacketList = std::list<PacketPtr>;

struct AddrRange
{
    Addr first, bytes;
    Addr start() const { return first; }
    Addr size() const { return bytes; }
};

constexpr Addr MemStart = 0x80000000;
struct Memory
{
    std::vector<uint8_t> bytes;
    unsigned writes = 0;
    AddrRange getAddrRange() const { return {MemStart, bytes.size()}; }
    void
    functionalAccess(PacketPtr pkt)
    {
        CHECK(pkt->getAddr() >= MemStart &&
              pkt->getAddr() + pkt->getSize() <= MemStart + bytes.size());
        uint8_t *host = bytes.data() + (pkt->getAddr() - MemStart);
        if (pkt->cmd == MemCmd::WriteReq) {
            ++writes;
            std::memcpy(host, pkt->data, pkt->getSize());
        } else {
            std::memcpy(pkt->data, host, pkt->getSize());
        }
    }
};

struct CacheBlk
{
    enum { WritableBit = 1, ReadableBit = 2, DirtyBit = 4 };
    uint8_t *data = nullptr; unsigned bits = 0; bool valid = true;
    bool isValid() const { return valid; }
    bool isSet(unsigned b) const { return bits & b; }
    void clearCoherenceBits(unsigned b) { bits &= ~b; }
    bool isSecure() const { return false; }
    int getTaskId() const { return 0; }
    int getSet() const { return 3; }
    int getWay() const { return 1; }
    std::string print() const { return ""; }
};

constexpr Addr LineAddr = 0x1000;
struct BaseTags
{
    CacheBlk *line;
    CacheBlk *findBlock(Addr, bool) { return line; }
    CacheBlk *findBlockBySetAndWay(int, int) { return line; }
    template <typename F> void forEachBlk(F f) { f(*line); }
};
struct Compressor { Tick getDecompressionLatency(CacheBlk *) { return 0; } };

struct Port
{
    std::vector<uint8_t> sent;
    void sendFunctional(PacketPtr pkt)
    { sent.assign(pkt->data, pkt->data + pkt->getSize()); }
    void sendTimingSnoopReq(PacketPtr) {}
    void sendAtomicSnoop(PacketPtr) {}
};

struct BaseCache
{
    #include "ecc_record.inc"
    std::unordered_map<Addr, FimEccFaultRecord> fimEccFaultMap;
    BaseTags tags;
    const unsigned blkSize = 64;
    bool isReadOnly = false, writebackClean = false, forwardSnoops = false;
    Compressor *compressor = nullptr;
    Port memSidePort, cpuSidePort;
    int forwardLatency = 0;
    struct { std::map<int, int> writebacks; } stats;

    BaseTags *getTags() { return &tags; }
    unsigned getBlockSize() const { return blkSize; }
    void *getProbeManager() { return nullptr; }
    Addr regenerateBlkAddr(CacheBlk *) { return LineAddr; }
    Addr fimGetBlockAddr(CacheBlk *) { return LineAddr; }
    std::string name() const { return "cache"; }
    Tick clockEdge(int) const { return 0; }
    void
    invalidateBlock(CacheBlk *blk)
    {
        handleFimEccEviction(LineAddr, false);
        blk->valid = false;
    }

    void registerFimEccFault(Addr, unsigned, uint8_t, bool, bool, bool,
                             const std::string &, const std::string &);
    bool applyFimEccDecode(PacketPtr, CacheBlk *, FimEccFaultRecord &);
    void fimShipArrayByte(Addr, uint8_t *, unsigned, unsigned);
    void handleFimEccWriteScrub(Addr, const PacketPtr = nullptr);
    static uint8_t fimUnseenWrongBits(const FimEccFaultRecord &);
    void fimShowUnseenError(Addr, uint8_t *, uint64_t) const;
    void handleFimEccEviction(Addr, bool);
    void fimDrainEccFaults();
    PacketPtr writebackBlk(CacheBlk *);
    PacketPtr writecleanBlk(CacheBlk *, Request::Flags, PacketId);
    void writebackVisitor(CacheBlk &);
};

struct Cache : BaseCache
{
    std::vector<uint8_t> supplied;
    void doTimingSupplyResponse(PacketPtr pkt, const uint8_t *line, bool, bool)
    {
        const uint8_t *from = line + pkt->getOffset(blkSize);
        supplied.assign(from, from + pkt->getSize());
    }
    void doWritebacks(PacketList &list, Tick) { keep(list); }
    void doWritebacksAtomic(PacketList &list) { keep(list); }
    void keep(PacketList &list)
    {
        supplied = list.front()->own;
        for (auto *pkt : list) delete pkt;
        list.clear();
    }
    uint32_t handleSnoop(PacketPtr, CacheBlk *, bool, bool, bool);
};

#include "cache_methods.inc"

struct CacheDataUpdateListener
{
    CacheDataUpdateListener(void *, void *) {}
};

struct FIMController
{
    Memory *mem = nullptr;
    Cache *targetCache = nullptr;
    std::string faultModel = "bit_flip", dramErrorModel = "none";
    std::string cacheEccScope = "data", cacheEccPolicy;
    uint64_t faultMask = 1, injectAtInstruction = 1000, dramSeed = 0;
    uint64_t committedInsts = 1000;
    int dramMultiBitCount = 2, dramRowSize = 8192;
    bool dramEccEnabled = false, cacheEccEnabled = false;
    bool checkBitFault = false;
    int cacheSet = 3, cacheWay = 1, cacheByte = 5, cacheValidPick = -1;
    Addr cacheAddr = 0;
    bool injected = false;
    struct { int faultsInjected = 0;
             uint64_t instrAtInjection = 0, tickAtInjection = 0; } stats;
    CacheBlk *faultBlk = nullptr;
    Addr faultBlkAddr = 0;
    int faultOffset = -1;
    uint8_t faultByte = 0;
    bool faultDirtyAtInj = false, faultLineWritten = false;
    CacheDataUpdateListener *faultLineListener = nullptr;
    ~FIMController() { delete faultLineListener; }

    mutable int reports = 0;
    mutable std::string target;
    mutable uint64_t original = 0, faulty = 0;
    void
    writeReport(const std::string &t, uint64_t o, uint64_t f) const
    { ++reports; target = t; original = o; faulty = f; }

    uint8_t applyFaultModelByte(uint8_t, uint8_t) const;
    void injectCacheFault();
    void injectDramFault();
    bool eccDetects(int bits) const { return bits <= 2; }
};

#include "controller_methods.inc"

} // namespace gem5

/* ---- DRAM ---- */

struct DramRun
{
    std::map<Addr, uint64_t> changed;   // word address -> changed bits
    unsigned writes, draws; int next;
    std::string target; uint64_t faulty; int reports;
    std::vector<std::string> log;
};

DramRun
dram(const std::string &model, bool ecc, uint64_t seed, uint8_t fill,
     int bits = 2, int row = 8192)
{
    logLines.clear();
    Memory memory;
    memory.bytes.assign(1 << 16, fill);
    FIMController fim;
    fim.mem = &memory;
    fim.dramErrorModel = model;
    fim.dramEccEnabled = ecc;
    fim.dramSeed = seed;
    fim.dramMultiBitCount = bits;
    fim.dramRowSize = row;
    fim.injectDramFault();
    DramRun run;
    for (size_t i = 0; i < memory.bytes.size(); i++) {
        const uint8_t diff = memory.bytes[i] ^ fill;
        if (diff)
            run.changed[(MemStart + i) & ~Addr(7)] |=
                uint64_t(diff) << (8 * (i & 7));
    }
    run.writes = memory.writes;
    run.draws = random_mt.draws;
    run.next = random_mt.random<int>(0, 1 << 30);
    run.target = fim.target;
    run.faulty = fim.faulty;
    run.reports = fim.reports;
    run.log = logLines;
    CHECK(fim.injected && fim.stats.faultsInjected == 1 && run.reports == 1);
    return run;
}

void
testDram()
{
    unsigned corrected = 0, detected = 0, silent = 0, unchanged = 0;
    struct Case { const char *model; int bits, row; uint8_t fill; };
    // The rows of 1 to 8 bytes hit the same word, and the same bit, often.
    const Case cases[] = {
        {"none", 2, 8192, 0xa5}, {"single_bit", 2, 8192, 0xa5},
        {"multi_bit", 2, 8192, 0xa5}, {"multi_bit", 3, 8192, 0xa5},
        {"multi_bit", 8, 8192, 0xa5}, {"row", 2, 8192, 0xa5},
        {"row", 2, 8, 0xa5}, {"row", 2, 1, 0xa5}, {"row", 2, 16, 0xa5},
        {"retention", 2, 8192, 0xff}, {"retention", 2, 8192, 0x00},
        {"retention", 2, 8192, 0xa5},
    };
    for (const Case &c : cases) {
        for (uint64_t seed = 1; seed <= 200; seed++) {
            const DramRun off = dram(c.model, false, seed, c.fill, c.bits,
                                     c.row);
            const DramRun on = dram(c.model, true, seed, c.fill, c.bits,
                                    c.row);
            // The same draws: same count, and the stream goes on equally.
            CHECK(on.draws == off.draws && on.next == off.next);
            CHECK(off.writes > 0 && off.log.empty());
            // Without ECC memory changes as drawn. With it, a word that
            // changed in one bit is right and the others are the same.
            std::map<Addr, uint64_t> expect;
            std::vector<std::string> lines;
            int total = 0;
            for (const auto &word : off.changed) {
                const int bits = popCount(word.second);
                total += bits;
                const char *verdict = bits == 1 ? "corrected" :
                    bits == 2 ? "detected" : "silent";
                (bits == 1 ? corrected : bits == 2 ? detected : silent)++;
                if (bits > 1) expect.insert(word);
                lines.push_back(csprintf("FIM-DRAM-ECC %s bits=%d addr=0x%x",
                                         verdict, bits, word.first));
            }
            CHECK(on.changed == expect);
            CHECK(on.log == lines);
            if (total == 0) ++unchanged;
            if (expect.empty()) CHECK(on.writes == 0);
            if (total > 0 && expect.empty()) {
                CHECK(on.target.rfind("dram_ecc_corrected[0x", 0) == 0);
                CHECK(on.faulty == 0);
            } else {
                CHECK(on.target.rfind("dram[0x", 0) == 0);
                CHECK(on.faulty == uint64_t(total));
            }
        }
    }
    CHECK(corrected && detected && silent && unchanged);
}

/* ---- Cache ---- */

struct CacheSetup
{
    uint8_t array[64];
    CacheBlk blk;
    Cache cache;
    FIMController fim;
    CacheSetup(bool dirty, uint64_t mask, bool ecc = true)
    {
        logLines.clear();
        for (int i = 0; i < 64; i++) array[i] = 0x40 + i;   // byte 5 = 0x45
        blk.data = array;
        blk.bits = CacheBlk::ReadableBit | (dirty ? CacheBlk::DirtyBit : 0);
        cache.tags.line = &blk;
        fim.targetCache = &cache;
        fim.cacheEccEnabled = ecc;
        fim.faultMask = mask;
    }
    bool clean() const
    {
        for (int i = 0; i < 64; i++)
            if (array[i] != 0x40 + i) return false;
        return true;
    }
    // The line as sent: byte 5 changed by mask, all others right.
    static bool
    holds(const std::vector<uint8_t> &line, uint8_t mask)
    {
        CHECK(line.size() == 64);
        for (int i = 0; i < 64; i++)
            if (line[i] != ((0x40 + i) ^ (i == 5 ? mask : 0))) return false;
        return true;
    }
    uint8_t
    read(unsigned byte)
    {
        auto req = std::make_shared<Request>(LineAddr + byte, 1, 0, 0);
        Packet pkt(req, MemCmd::ReadReq);
        pkt.allocate();
        pkt.setDataFromBlock(array, 64);
        auto it = cache.fimEccFaultMap.find(LineAddr);
        CHECK(it != cache.fimEccFaultMap.end());
        cache.applyFimEccDecode(&pkt, &blk, it->second);
        return pkt.own[0];
    }
};

void
testWriteback()
{
    for (const char *policy : {"", "secded", "parity"}) {
        for (uint8_t mask : {0x01, 0x03, 0x07}) {
            // Never read: the wrong byte leaves, the marker is dirty.
            CacheSetup s(true, mask);
            s.fim.cacheEccPolicy = policy;
            s.fim.injectCacheFault();
            CHECK(s.clean() && s.cache.fimEccFaultMap.size() == 1);
            std::unique_ptr<Packet> pkt(s.cache.writebackBlk(&s.blk));
            CHECK(CacheSetup::holds(pkt->own, mask) && s.clean());
            CHECK(logged("FIM-ECC latent_dirty at 0x1000 offset=5 mask="));
            CHECK(s.cache.fimEccFaultMap.empty());
        }
    }
    {   // Read and corrected before: still wrong in the array.
        CacheSetup s(true, 0x01);
        s.fim.injectCacheFault();
        CHECK(s.read(5) == 0x45 && logged("FIM-ECC corrected bits=1"));
        std::unique_ptr<Packet> pkt(s.cache.writebackBlk(&s.blk));
        CHECK(CacheSetup::holds(pkt->own, 0x01) && !logged("latent"));
    }
    {   // Check bits: the data is right.
        CacheSetup s(true, 0x01);
        s.fim.checkBitFault = true;
        s.fim.injectCacheFault();
        std::unique_ptr<Packet> pkt(s.cache.writebackBlk(&s.blk));
        CHECK(CacheSetup::holds(pkt->own, 0));
        CHECK(logged("FIM-ECC latent_dirty") &&
              s.cache.fimEccFaultMap.empty());
    }
    {   // A clean eviction drops the fault.
        CacheSetup s(false, 0x01);
        s.fim.injectCacheFault();
        s.cache.invalidateBlock(&s.blk);
        CHECK(logged("FIM-ECC latent_clean"));
    }
    {   // Overwritten first: nothing left to send.
        CacheSetup s(true, 0x01);
        s.fim.injectCacheFault();
        s.cache.handleFimEccWriteScrub(LineAddr);
        std::unique_ptr<Packet> pkt(s.cache.writebackBlk(&s.blk));
        CHECK(CacheSetup::holds(pkt->own, 0) && !logged("latent"));
    }
    // A store removes the fault with its byte, or with its word if the
    // decoder corrects it (byte 5 is in the word 0..7).
    struct { const char *policy; uint8_t mask; bool check;
             unsigned at, size; bool gone; } stores[] = {
        {"secded", 0x01, false, 5, 1, true}, {"secded", 0x07, false, 4, 4, true},
        {"secded", 0x01, false, 0, 4, true}, {"secded", 0x03, false, 0, 4, false},
        {"secded", 0x07, false, 0, 4, false}, {"secded", 0x01, false, 8, 8, false},
        {"parity", 0x03, false, 0, 4, false}, {"parity", 0x01, false, 4, 2, true},
        {"secded", 0x03, true, 0, 1, true}, {"secded", 0x03, true, 8, 8, false},
    };
    for (const auto &c : stores) {
        CacheSetup s(true, c.mask);
        s.fim.cacheEccPolicy = c.policy;
        s.fim.checkBitFault = c.check;
        s.fim.injectCacheFault();
        Packet pkt(std::make_shared<Request>(LineAddr + c.at, c.size, 0, 0),
                   MemCmd::WriteReq);
        s.cache.handleFimEccWriteScrub(LineAddr, &pkt);
        CHECK(s.cache.fimEccFaultMap.empty() == c.gone);
        CHECK(logged("write-scrub") == c.gone);
    }
    {   // A masked store that leaves the faulty byte out.
        CacheSetup s(true, 0x07);
        s.fim.injectCacheFault();
        Packet pkt(std::make_shared<Request>(LineAddr + 4, 4, 0, 0),
                   MemCmd::WriteReq);
        pkt.req->enabled = {true, false, true, true};
        s.cache.handleFimEccWriteScrub(LineAddr, &pkt);
        CHECK(s.cache.fimEccFaultMap.size() == 1);
        pkt.req->enabled[1] = true;
        s.cache.handleFimEccWriteScrub(LineAddr, &pkt);
        CHECK(s.cache.fimEccFaultMap.empty());
    }
    // A dump shows the bits the decoder does not see, and only those.
    struct { const char *policy; uint8_t mask; bool check; uint8_t wrong; }
    dumps[] = {
        {"secded", 0x01, false, 0}, {"secded", 0x03, false, 0},
        {"secded", 0x07, false, 0x07}, {"parity", 0x01, false, 0},
        {"parity", 0x03, false, 0x03}, {"secded", 0x01, true, 0x40},
        {"secded", 0x03, true, 0},
    };
    for (const auto &c : dumps) {
        CacheSetup s(true, c.mask);
        s.fim.cacheEccPolicy = c.policy;
        s.fim.checkBitFault = c.check;
        s.fim.injectCacheFault();
        uint8_t shown[4] = {0, 0, 0, 0};
        s.cache.fimShowUnseenError(LineAddr + 4, shown, 4);
        CHECK(shown[1] == c.wrong && !shown[0] && !shown[2] && !shown[3]);
        s.cache.fimShowUnseenError(LineAddr + 6, shown, 2);
        CHECK(!shown[0] && s.cache.fimEccFaultMap.size() == 1);
    }
    {   // A level without ECC beside one with it: the cell itself flips.
        CacheSetup s(true, 0x01);
        s.fim.cacheEccPolicy = "none";
        s.fim.injectCacheFault();
        CHECK(!s.clean() && s.cache.fimEccFaultMap.empty());
        CHECK(logged("in-place flip"));
    }
    {   // A clean keeps the line and its fault.
        CacheSetup s(true, 0x03);
        s.fim.injectCacheFault();
        std::unique_ptr<Packet> pkt(s.cache.writecleanBlk(&s.blk, 0, 0));
        CHECK(CacheSetup::holds(pkt->own, 0x03) && s.clean());
        CHECK(s.cache.fimEccFaultMap.size() == 1 && !logged("latent"));
        s.cache.invalidateBlock(&s.blk);    // clean now, but the byte is out
        CHECK(logged("FIM-ECC latent_dirty") && !logged("latent_clean"));
    }
    {   // The functional write-out never touches the array.
        CacheSetup s(true, 0x03);
        s.fim.injectCacheFault();
        s.cache.writebackVisitor(s.blk);
        CHECK(CacheSetup::holds(s.cache.memSidePort.sent, 0x03) && s.clean());
        CHECK(s.cache.fimEccFaultMap.size() == 1);
        s.cache.fimDrainEccFaults();
        CHECK(logged("latent_dirty") && s.cache.fimEccFaultMap.empty());
    }
    {   // No fault: the array goes out as it is.
        CacheSetup s(true, 0x01);
        s.cache.writebackVisitor(s.blk);
        CHECK(CacheSetup::holds(s.cache.memSidePort.sent, 0));
    }
}

void
testSnoop()
{
    auto snoop = [](CacheSetup &s, MemCmd::Command cmd, bool timing,
                    Addr addr = LineAddr, unsigned size = 64) {
        auto req = std::make_shared<Request>(addr, size, 0, 0);
        Packet pkt(req, cmd);
        pkt.allocate();
        s.cache.handleSnoop(&pkt, &s.blk, timing, false, false);
        return timing || pkt.isClean() ? s.cache.supplied : pkt.own;
    };
    for (bool timing : {true, false}) {
        {   // Read for ownership: the line and its fault leave.
            CacheSetup s(true, 0x01);
            s.fim.injectCacheFault();
            CHECK(CacheSetup::holds(snoop(s, MemCmd::ReadExReq, timing), 1));
            CHECK(!s.blk.valid && s.clean());
            CHECK(logged("latent_dirty") && !logged("latent_clean"));
            CHECK(s.cache.fimEccFaultMap.empty());
        }
        {   // Shared read: the line stays.
            CacheSetup s(true, 0x01);
            s.fim.injectCacheFault();
            CHECK(CacheSetup::holds(snoop(s, MemCmd::ReadReq, timing), 1));
            CHECK(s.blk.valid && s.cache.fimEccFaultMap.size() == 1);
        }
        {   // A read of other bytes of the line does not take the fault.
            CacheSetup s(true, 0x01);
            s.fim.injectCacheFault();
            const auto got = snoop(s, MemCmd::ReadReq, timing,
                                   LineAddr + 8, 8);
            CHECK(got.size() == 8 && got[0] == 0x48);
            CHECK(!s.cache.fimEccFaultMap.at(LineAddr).sent_out);
        }
        {   // Cache maintenance from another master.
            CacheSetup s(true, 0x01);
            s.fim.injectCacheFault();
            CHECK(CacheSetup::holds(
                snoop(s, MemCmd::CleanSharedReq, timing), 1));
            CHECK(s.cache.fimEccFaultMap.size() == 1);
        }
        {   // A clean line does not answer.
            CacheSetup s(false, 0x01);
            s.fim.injectCacheFault();
            snoop(s, MemCmd::ReadExReq, timing);
            CHECK(logged("latent_clean"));
        }
    }
}

void
testStuckAt()
{
    // Byte 5 is 0x45: bit 0 is 1, bit 1 is 0.
    for (bool ecc : {false, true}) {
        for (bool pick : {false, true}) {
            for (int value : {0, 1}) {
                CacheSetup s(true, value ? 0x01 : 0x02, ecc);
                s.fim.faultModel = value ? "stuck_at_1" : "stuck_at_0";
                if (pick) {
                    s.fim.cacheSet = s.fim.cacheWay = -1;
                    s.fim.cacheValidPick = 0;
                }
                s.fim.injectCacheFault();
                CHECK(s.fim.reports == 1 && s.fim.injected);
                CHECK(s.fim.stats.faultsInjected == 1);
                CHECK(s.fim.original == 0x45 && s.fim.faulty == 0x45);
                CHECK(s.fim.target == (pick
                    ? "cache[set=3,way=1,off=5,valid=1/1]"
                    : "cache[set=3,way=1,off=5]"));
                CHECK(s.clean() && s.cache.fimEccFaultMap.empty());
                CHECK(s.fim.faultBlk == nullptr);
                CHECK(!logged("NOT performed"));
            }
        }
        {   // A stuck-at that changes only one bit of its mask.
            CacheSetup s(true, 0x03, ecc);
            s.fim.faultModel = "stuck_at_1";
            s.fim.injectCacheFault();
            CHECK(s.fim.original == 0x45 && s.fim.faulty == 0x47);
            CHECK(s.array[5] == (ecc ? 0x45 : 0x47));
            CHECK(!ecc || s.cache.fimEccFaultMap.at(LineAddr).bit_mask == 2);
        }
        {   // A mask outside the byte is still a mistake, not a fault.
            CacheSetup s(true, 0x100, ecc);
            s.fim.injectCacheFault();
            CHECK(s.fim.reports == 0 && !s.fim.injected && s.clean());
            CHECK(logged("NOT performed"));
        }
    }
    // Check bits: the data byte decides nothing, the whole mask counts.
    for (const char *model : {"stuck_at_0", "stuck_at_1", "bit_flip"}) {
        CacheSetup s(true, 0x03);
        s.fim.faultModel = model;
        s.fim.checkBitFault = true;
        s.fim.injectCacheFault();
        const auto &rec = s.cache.fimEccFaultMap.at(LineAddr);
        CHECK(rec.bit_mask == 0x03 && rec.is_check_bit);
    }
}

void
testFlipWithoutEcc()
{
    CacheSetup s(true, 0x10, false);
    s.fim.injectCacheFault();
    CHECK(s.array[5] == 0x55 && s.cache.fimEccFaultMap.empty());
    CHECK(s.fim.faultBlk == &s.blk && s.fim.faultByte == 0x55);
    CHECK(s.fim.original == 0x45 && s.fim.faulty == 0x55);
    CHECK(logLines.size() == 1 && logLines[0] ==
          "FIM cache in-place flip blkAddr=0x1000 set=3 way=1 offset=5 "
          "original=0x45 mask=0x10 dirty=1 inst=1000");
}

int
main()
{
    testDram();
    testFlipWithoutEcc();
    testStuckAt();
    testWriteback();
    testSnoop();
    std::puts("fault model methods: ok");
}
