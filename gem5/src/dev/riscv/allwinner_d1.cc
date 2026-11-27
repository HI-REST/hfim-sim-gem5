#include "dev/riscv/allwinner_d1.hh"

#include "base/bitfield.hh"
#include "base/trace.hh"
#include "debug/AllwinnerD1.hh"
#include "mem/packet_access.hh"

namespace gem5
{

AllwinnerD1RegFile::AllwinnerD1RegFile(const Params &p)
    : BasicPioDevice(p, p.pio_size), readSetMask(p.read_set_mask),
      readSetBelow(p.read_set_below)
{
}

uint32_t
AllwinnerD1RegFile::word(Addr offset) const
{
    auto it = regs.find(offset);
    uint32_t v = it == regs.end() ? 0 : it->second;
    if (offset < readSetBelow)
        v |= readSetMask;
    return v;
}

Tick
AllwinnerD1RegFile::read(PacketPtr pkt)
{
    Addr off = pkt->getAddr() - pioAddr;
    Addr base = off & ~Addr(3);
    uint64_t v = word(base);
    if (pkt->getSize() == 8)
        v |= uint64_t(word(base + 4)) << 32;
    v >>= 8 * (off - base);
    pkt->setUintX(v, ByteOrder::little);
    DPRINTF(AllwinnerD1, "%s: read %#x (%d bytes) = %#x\n", name(), off,
            pkt->getSize(), v);
    pkt->makeResponse();
    return pioDelay;
}

Tick
AllwinnerD1RegFile::write(PacketPtr pkt)
{
    Addr off = pkt->getAddr() - pioAddr;
    Addr base = off & ~Addr(3);
    uint64_t v = pkt->getUintX(ByteOrder::little);
    DPRINTF(AllwinnerD1, "%s: write %#x (%d bytes) = %#x\n", name(), off,
            pkt->getSize(), v);
    if (pkt->getSize() >= 4) {
        regs[base] = uint32_t(v);
        if (pkt->getSize() == 8)
            regs[base + 4] = uint32_t(v >> 32);
    } else {
        unsigned shift = 8 * (off - base);
        uint32_t m = uint32_t(mask(8 * pkt->getSize())) << shift;
        auto it = regs.find(base);
        uint32_t old = it == regs.end() ? 0 : it->second;
        regs[base] = (old & ~m) | ((uint32_t(v) << shift) & m);
    }
    pkt->makeResponse();
    return pioDelay;
}

AllwinnerD1Uart::AllwinnerD1Uart(const Params &p) : Uart(p, p.pio_size)
{
}

Tick
AllwinnerD1Uart::read(PacketPtr pkt)
{
    Addr off = pkt->getAddr() - pioAddr;
    uint32_t v;
    auto stored = [this](Addr a) {
        auto it = regs.find(a);
        return it == regs.end() ? 0u : it->second;
    };
    switch (off) {
      case RBR_THR_DLL:
        if (stored(LCR) & LCR_DLAB)
            v = stored(RBR_THR_DLL);
        else
            v = device->dataAvailable() ? uint8_t(device->readData()) : 0;
        break;
      case LSR:
        v = LSR_THRE | LSR_TEMT | (device->dataAvailable() ? LSR_DR : 0);
        break;
      case USR:
        v = USR_IDLE;
        break;
      default:
        v = stored(off & ~Addr(3));
        break;
    }
    pkt->setUintX(v, ByteOrder::little);
    pkt->makeResponse();
    return pioDelay;
}

Tick
AllwinnerD1Uart::write(PacketPtr pkt)
{
    Addr off = pkt->getAddr() - pioAddr;
    uint32_t v = uint32_t(pkt->getUintX(ByteOrder::little));
    auto it = regs.find(LCR);
    bool dlab = it != regs.end() && (it->second & LCR_DLAB);
    if (off == RBR_THR_DLL && !dlab) {
        device->writeData(uint8_t(v));
    } else {
        regs[off & ~Addr(3)] = v;
    }
    pkt->makeResponse();
    return pioDelay;
}

} // namespace gem5
