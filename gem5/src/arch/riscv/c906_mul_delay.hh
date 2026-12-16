// SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
// SPDX-License-Identifier: MIT

#ifndef __ARCH_RISCV_C906_MUL_DELAY_HH__
#define __ARCH_RISCV_C906_MUL_DELAY_HH__

#include "arch/riscv/insts/static_inst.hh"
#include "cpu/thread_context.hh"
#include "cpu/timing_expr.hh"
#include "params/C906MulDelay.hh"

namespace gem5
{
namespace RiscvISA
{

/**
 * aq_iu_mul.v tests the high half of each source at EX1. Evaluate at
 * the head of the instruction queue where operand values are available.
 * Only scalar RV64 M-extension multiplies use the split operation.
 */
class C906MulDelay : public TimingExpr
{
  public:
    explicit C906MulDelay(const C906MulDelayParams &p) : TimingExpr(p) {}

    uint64_t
    eval(TimingExprEvalContext &context) override
    {
        const auto *inst = dynamic_cast<const RiscvStaticInst *>(
            context.inst.get());
        if (!inst || inst->machInst.rv_type != RV64 ||
            inst->machInst.opcode != 0x33 || inst->machInst.funct7 != 1 ||
            inst->machInst.funct3 > 3 || inst->numSrcRegs() != 2)
            return 0;

        const unsigned mode = inst->machInst.funct3;
        for (unsigned i = 0; i < 2; ++i) {
            const bool sign = mode <= 1 || (mode == 2 && i == 0);
            // RISC-V substitutes an invalid register ID for x0. Match
            // Minor::ExecContext and never index a register file with it.
            const auto &src = inst->srcRegIdx(i);
            const uint32_t high = src.is(InvalidRegClass) ? 0 :
                context.thread->getReg(src) >> 32;
            if (high != 0 && !(sign && high == UINT32_MAX))
                return 3; // Iterative path through SPLIT0, SPLIT1 and CMPLT.
        }
        return 0;
    }
};

} // namespace RiscvISA
} // namespace gem5

#endif
