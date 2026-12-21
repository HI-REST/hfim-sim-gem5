/* SPDX-License-Identifier: BSD-3-Clause */

#include <array>
#include <cassert>
#include <cstring>
#include <deque>
#include <sstream>
#include <stdexcept>

#include "sim/unmodeled_memory_response.hh"

namespace gem5
{

namespace
{
int stopCode = 0;
std::string stopCause;
} // anonymous namespace

// Observe the requested exit without running a simulator event queue.
void
exitSimLoopNow(const std::string &cause, int code, Tick, bool)
{
    assert(stopCode == 0);
    stopCode = code;
    stopCause = cause;
}

namespace minor
{

constexpr int NoFault = 0;
using Addr = uint64_t;
using Cycles = uint64_t;
constexpr Addr MaxAddr = ~Addr(0);
enum AddrRangeCoverage
{
    PartialAddrRangeCoverage, FullAddrRangeCoverage, NoAddrRangeCoverage,
};
#define DPRINTF(...) ((void)0)
#define DPRINTFS(...) ((void)0)
#define panic(...) throw std::logic_error("queue invariant failed")
#define panic_if(condition, ...) do { if (condition) panic(); } while (false)
#define warn(...) ((void)0)

struct LSQRequest;
struct Inst
{
    int translationFault = NoFault;
};
struct Request
{
    unsigned addr;
    unsigned size;
    unsigned getVaddr() const { return addr; }
    unsigned getPaddr() const { return addr; }
    unsigned getSize() const { return size; }
    bool isMasked() const { return false; }
};
struct Packet
{
    Request *req;
    bool error = false;
    bool response = false;
    LSQRequest *sender = nullptr;
    std::array<uint8_t, 4> bytes{};

    bool isError() const { return error; }
    Addr getAddr() const { return req->addr; }
    bool needsResponse() const { return !response && !error; }
    void makeResponse() { response = true; }
    void copyError(const Packet *other) { error = other->error; }
    LSQRequest *popSenderState()
    {
        auto *owner = sender;
        sender = nullptr;
        return owner;
    }
    template<typename T> T *getPtr() { return bytes.data(); }
    template<typename T> const T *getConstPtr() const { return bytes.data(); }
};
using PacketPtr = Packet *;

struct Pipeline
{
    static constexpr int ExecuteStageId = 0;
};
template<typename T> T safe_cast(T ptr) { return ptr; }

struct LSQRequest
{
    using LSQRequestPtr = LSQRequest *;
    enum State {
        InTranslation, Translated, Failed, Complete, RequestIssuing,
        RequestNeedsRetry, StoreBufferIssuing, StoreBufferNeedsRetry,
        StoreInStoreBuffer,
    };
    State state = Translated;
    Packet *packet;
    Inst *inst;
    Request *request;
    bool skipped = false;
    bool isLoad = true;
    Addr errorAddr = MaxAddr;
    Cycles errorAt = 0;
    bool lostFragment = false;

    LSQRequest(Packet *p, Inst *i, Request *req)
        : packet(p), inst(i), request(req) {}
    virtual ~LSQRequest() = default;
    virtual void retireResponse(PacketPtr) = 0;
    virtual bool sentAllPackets() = 0;
    virtual bool hasPacketsInMemSystem() = 0;
    void setState(State value) { state = value; }
    void setSkipped() { skipped = true; }
    bool isComplete() const { return state == Complete; }
    bool skippedMemAccess() const { return skipped; }
    bool isBarrier() const { return false; }
    static AddrRangeCoverage containsAddrRangeOf(Addr req1_addr,
        unsigned int req1_size, Addr req2_addr, unsigned int req2_size);
    AddrRangeCoverage containsAddrRangeOf(LSQRequestPtr other_request);
};

struct LSQ
{
    using LSQRequest = minor::LSQRequest;
    using LSQRequestPtr = LSQRequest *;
    using AddrRangeCoverage = minor::AddrRangeCoverage;
    enum State { MemoryRunning, MemoryNeedsRetry };
    bool preserveErrors = true;
    bool stopOnUnmodeledResponse = true;
    bool dropFailedStores = false;
    State state = MemoryRunning;
    unsigned numAccessesInMemorySystem = 0;
    unsigned sendAttempts = 0;
    LSQRequest *retryRequest = nullptr;
    std::deque<LSQRequest *> requests;
    struct Transfers : std::deque<LSQRequest *> {
        unsigned unreservedRemainingSpace() const { return 4 - size(); }
    } transfers;
    struct StoreBuffer {
        unsigned removed = 0;
        unsigned issued = 0;
        void deleteRequest(LSQRequest *) { ++removed; }
        void countIssuedStore(LSQRequest *) { ++issued; }
    } storeBuffer;
    struct CPU {
        unsigned wakeups = 0;
        Cycles cycle = 40;
        void wakeupOnEvent(int) { ++wakeups; }
        Cycles curCycle() const { return cycle; }
    } cpu;

    struct SplitDataRequest : LSQRequest
    {
        LSQ &port;
        unsigned numIssuedFragments = 0;
        unsigned numRetiredFragments = 0;
        unsigned numTranslatedFragments;
        uint8_t *data = nullptr;

        SplitDataRequest(LSQ &port, Packet *packet, Inst *inst,
                         Request *request, unsigned fragments)
            : LSQRequest(packet, inst, request), port(port),
              numTranslatedFragments(fragments) {}
        ~SplitDataRequest() { delete[] data; }
        void retireResponse(PacketPtr) override;
        bool sentAllPackets() override
        { return numIssuedFragments == numTranslatedFragments; }
        bool hasPacketsInMemSystem() override
        { return numIssuedFragments != numRetiredFragments; }
    };

    // Count accepted sends using a recording port.
    bool tryToSend(LSQRequest *request)
    {
        auto *split = static_cast<SplitDataRequest *>(request);
        ++sendAttempts;
        ++split->numIssuedFragments;
        ++numAccessesInMemorySystem;
        request->setState(LSQRequest::RequestIssuing);
        return request->sentAllPackets();
    }

    void moveFromRequestsToTransfers(LSQRequest *request)
    {
        assert(!requests.empty() && requests.front() == request);
        requests.pop_front();
        transfers.push_back(request);
    }

    void tryToSendToTransfers(LSQRequestPtr);
    void recvReqRetry();
    bool recvTimingResp(PacketPtr);
};

// These are source from lsq.cc, compiled against the ports above.
#include "unmodeled_queue_methods.inc"

struct Operation
{
    LSQ lsq;
    Inst inst;
    Request req{64, 3};
    Request fragment{64, 1};
    Packet packet{&req};
    LSQ::SplitDataRequest request;

    Operation(unsigned issued, unsigned fragments, LSQRequest::State state)
        : request(lsq, &packet, &inst, &req, fragments)
    {
        request.numIssuedFragments = issued;
        request.setState(state);
        lsq.numAccessesInMemorySystem = issued;
    }

    void receive(bool error, uint8_t byte = 0)
    {
        Packet response{&fragment, error, true, &request};
        response.bytes[0] = byte;
        assert(lsq.recvTimingResp(&response));
        assert(response.sender == nullptr);
        ++fragment.addr;
    }
};

void
runQueueChecks()
{
    {
        Operation op(1, 2, LSQRequest::RequestNeedsRetry);
        auto &lsq = op.lsq;
        lsq.requests.push_back(&op.request);
        lsq.retryRequest = &op.request;
        lsq.state = LSQ::MemoryNeedsRetry;
        op.receive(true);
        assert(lsq.retryRequest == &op.request);
        assert(op.request.state == LSQRequest::RequestNeedsRetry);
        assert(lsq.numAccessesInMemorySystem == 0);
        lsq.recvReqRetry();
        assert(lsq.retryRequest == nullptr && lsq.state == LSQ::MemoryRunning);
        assert(lsq.requests.empty() && lsq.transfers.size() == 1);
        assert(op.request.isComplete() && op.packet.isError());
        assert(lsq.sendAttempts == 0);
    }
    {
        Operation op(2, 3, LSQRequest::RequestIssuing);
        auto &lsq = op.lsq;
        lsq.requests.push_back(&op.request);
        op.receive(true);
        assert(op.request.errorAddr == 64);
        lsq.tryToSendToTransfers(&op.request);
        assert(lsq.sendAttempts == 0);
        assert(lsq.requests.empty() && lsq.transfers.size() == 1);
        assert(!op.request.isComplete() && lsq.numAccessesInMemorySystem == 1);
        op.receive(false, 0x7d);
        assert(op.request.errorAddr == 64);
        assert(op.request.isComplete() && op.packet.isError());
        assert(op.packet.bytes[1] == 0);
        assert(op.request.numRetiredFragments == 2);
        assert(lsq.numAccessesInMemorySystem == 0);
    }
    {
        Operation op(1, 3, LSQRequest::RequestNeedsRetry);
        auto &lsq = op.lsq;
        lsq.requests.push_back(&op.request);
        lsq.retryRequest = &op.request;
        lsq.state = LSQ::MemoryNeedsRetry;
        lsq.recvReqRetry();
        assert(lsq.sendAttempts == 1 && lsq.retryRequest == nullptr);
        assert(lsq.state == LSQ::MemoryRunning);
        assert(lsq.requests.front() == &op.request && lsq.transfers.empty());
    }
    {
        Operation op(2, 2, LSQRequest::RequestIssuing);
        op.req.size = 2;
        op.receive(false, 0x51);
        assert(!op.request.isComplete());
        op.receive(false, 0x59);
        assert(op.request.isComplete() && !op.packet.isError());
        assert(op.packet.bytes[0] == 0x51 && op.packet.bytes[1] == 0x59);
        assert(op.lsq.numAccessesInMemorySystem == 0);
    }
    {
        Operation op(1, 2, LSQRequest::StoreBufferNeedsRetry);
        auto &lsq = op.lsq;
        op.request.isLoad = false;
        lsq.retryRequest = &op.request;
        lsq.state = LSQ::MemoryNeedsRetry;
        op.receive(true);
        assert(lsq.retryRequest == &op.request && lsq.storeBuffer.removed == 0);
        assert(op.request.state == LSQRequest::StoreBufferNeedsRetry);
        assert(op.request.numRetiredFragments == 1 && op.packet.isError());
        assert(lsq.numAccessesInMemorySystem == 0 && lsq.sendAttempts == 0);
        assert(stopCode == 86 && stopCause ==
            "FIM_SIMULATOR_STOP_V1 unmodeled_store_response");
    }
    stopCode = 0;
    {
        // A core that ignores the write response: both parts of a
        // line-crossing store are written, whichever of them fails.
        Operation op(2, 2, LSQRequest::StoreBufferIssuing);
        auto &lsq = op.lsq;
        lsq.dropFailedStores = true;
        op.request.isLoad = false;
        // A load of its range is answered from the store buffer only
        // while the store holds every byte.
        Request inside{65, 1};
        Request beside{80, 1};
        Packet load_packet{&inside};
        LSQ::SplitDataRequest load(lsq, &load_packet, &op.inst, &inside, 1);
        assert(op.request.containsAddrRangeOf(&load) ==
            FullAddrRangeCoverage);
        op.receive(true);
        assert(!op.request.skipped && !op.request.isComplete());
        assert(lsq.storeBuffer.removed == 0);
        assert(op.request.lostFragment);
        assert(op.request.containsAddrRangeOf(&load) ==
            PartialAddrRangeCoverage);
        load.request = &beside;
        assert(op.request.containsAddrRangeOf(&load) == NoAddrRangeCoverage);
        op.receive(false);
        assert(op.request.isComplete() && !op.packet.isError());
        assert(lsq.storeBuffer.removed == 1);
        assert(lsq.numAccessesInMemorySystem == 0 && stopCode == 0);
    }
    {
        // The second part has not been sent when the first one fails:
        // the request stays in the buffer to send it.
        Operation op(1, 2, LSQRequest::StoreBufferIssuing);
        auto &lsq = op.lsq;
        lsq.dropFailedStores = true;
        op.request.isLoad = false;
        op.receive(true);
        assert(!op.request.skipped && !op.request.isComplete());
        assert(!op.request.sentAllPackets() && lsq.storeBuffer.removed == 0);
        assert(lsq.numAccessesInMemorySystem == 0 && stopCode == 0);
    }
    {
        // A failed read keeps its error for Execute in the same mode.
        Operation op(1, 1, LSQRequest::RequestIssuing);
        op.lsq.dropFailedStores = true;
        op.receive(true);
        assert(op.request.isComplete() && op.packet.isError());
        assert(op.request.errorAddr == 64 && stopCode == 0);
        // The cycle of the error response is what the late trap counts.
        assert(op.request.errorAt == 40 && !op.request.lostFragment);
    }
}

} // namespace minor
} // namespace gem5

int
main()
{
    std::ostringstream diagnostics;
    auto *old = std::cerr.rdbuf(diagnostics.rdbuf());
    gem5::minor::runQueueChecks();
    assert(diagnostics.str() ==
           "FIM_SIMULATOR_STOP_V1 unmodeled_store_response\n");
    for (auto reason : {gem5::UnmodeledMemoryResponse::Data,
                        gem5::UnmodeledMemoryResponse::Cache}) {
        gem5::stopCode = 0;
        gem5::stopForUnmodeledMemoryResponse(reason);
        assert(gem5::stopCode == 86);
        assert(gem5::stopCause == gem5::unmodeledMemoryResponseCause(reason));
    }
    std::cerr.rdbuf(old);
    std::cout << diagnostics.str();
    std::cout << "Eight LSQ cases and three terminal reasons passed\n";
}
