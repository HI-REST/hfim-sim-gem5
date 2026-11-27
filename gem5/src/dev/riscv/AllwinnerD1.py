from m5.objects.Device import BasicPioDevice
from m5.objects.Platform import Platform
from m5.objects.Uart import Uart
from m5.params import *


class AllwinnerD1Platform(Platform):
    type = "AllwinnerD1Platform"
    cxx_header = "dev/riscv/allwinner_d1.hh"
    cxx_class = "gem5::AllwinnerD1Platform"


class AllwinnerD1RegFile(BasicPioDevice):
    """32-bit registers that read back what was written; offsets below
    read_set_below also read with read_set_mask set (CCU PLL lock bits)."""

    type = "AllwinnerD1RegFile"
    cxx_header = "dev/riscv/allwinner_d1.hh"
    cxx_class = "gem5::AllwinnerD1RegFile"
    pio_size = Param.Addr(0x1000, "Size of the register window")
    read_set_mask = Param.UInt32(0, "Bits every read below read_set_below has set")
    read_set_below = Param.Addr(0, "End of the offsets that read_set_mask applies to")


class AllwinnerD1Uart(Uart):
    type = "AllwinnerD1Uart"
    cxx_header = "dev/riscv/allwinner_d1.hh"
    cxx_class = "gem5::AllwinnerD1Uart"
    pio_size = Param.Addr(0x400, "Size of address range")
