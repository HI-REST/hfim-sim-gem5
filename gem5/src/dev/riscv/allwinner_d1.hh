/*
 * Allwinner D1 (XuanTie C906) bare-metal peripherals, the part a board
 * image touches to boot and print: the platform, the 16550-compatible
 * UART with 32-bit register stride, and plain register files for the
 * clock controller (CCU), GPIO, watchdog and PLIC windows.
 *
 * Register layout: Allwinner D1 user manual (UART, CCU chapters) and the
 * board support code the images are built from (fhb modules ccu, uart).
 * Nothing here raises an interrupt: the images poll the UART and the PLL
 * lock bits and never enable a device interrupt.
 */

#ifndef __DEV_RISCV_ALLWINNER_D1_HH__
#define __DEV_RISCV_ALLWINNER_D1_HH__

#include <unordered_map>

#include "dev/io_device.hh"
#include "dev/platform.hh"
#include "dev/serial/uart.hh"
#include "params/AllwinnerD1Platform.hh"
#include "params/AllwinnerD1RegFile.hh"
#include "params/AllwinnerD1Uart.hh"

namespace gem5
{

/** The D1 platform: no interrupt routing (no device interrupt is used). */
class AllwinnerD1Platform : public Platform
{
  public:
    using Params = AllwinnerD1PlatformParams;
    AllwinnerD1Platform(const Params &p) : Platform(p) {}

    void postConsoleInt() override {}
    void clearConsoleInt() override {}
    void postPciInt(int line) override {}
    void clearPciInt(int line) override {}
};

/**
 * A window of 32-bit registers that read back what was written. Reads of
 * the offsets below read_set_below also return read_set_mask set: the CCU
 * uses it for the PLL lock bit (bit 28 of every PLL control register,
 * 0x000..0x0FF), which the boot code polls after enabling a PLL.
 */
class AllwinnerD1RegFile : public BasicPioDevice
{
  public:
    using Params = AllwinnerD1RegFileParams;
    AllwinnerD1RegFile(const Params &p);

    Tick read(PacketPtr pkt) override;
    Tick write(PacketPtr pkt) override;

  private:
    uint32_t readSetMask;
    Addr readSetBelow;
    std::unordered_map<Addr, uint32_t> regs;

    uint32_t word(Addr offset) const;
};

/**
 * The D1 UART (DesignWare APB 16550): 8250 registers at a 4-byte stride
 * plus the DesignWare ones (USR at 0x7C, HALT at 0xA4). Transmit is
 * immediate, so LSR always reads THRE and TEMT; received bytes come from
 * the serial device.
 */
class AllwinnerD1Uart : public Uart
{
  public:
    using Params = AllwinnerD1UartParams;
    AllwinnerD1Uart(const Params &p);

    Tick read(PacketPtr pkt) override;
    Tick write(PacketPtr pkt) override;
    void dataAvailable() override {}

  private:
    static constexpr Addr RBR_THR_DLL = 0x00;
    static constexpr Addr LCR = 0x0C;
    static constexpr Addr LSR = 0x14;
    static constexpr Addr USR = 0x7C;
    static constexpr uint32_t LCR_DLAB = 0x80;
    static constexpr uint32_t LSR_DR = 0x01;
    static constexpr uint32_t LSR_THRE = 0x20;
    static constexpr uint32_t LSR_TEMT = 0x40;
    // USR: TFNF (bit 1) and TFE (bit 2), never busy
    static constexpr uint32_t USR_IDLE = 0x06;

    std::unordered_map<Addr, uint32_t> regs;
};

} // namespace gem5

#endif // __DEV_RISCV_ALLWINNER_D1_HH__
