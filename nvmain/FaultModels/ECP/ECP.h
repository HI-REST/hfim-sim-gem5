/*******************************************************************************
* Copyright (c) 2012-2014, The Microsystems Design Labratory (MDL)
* Department of Computer Science and Engineering, The Pennsylvania State University
* All rights reserved.
*
* Phase-13-NVMain-ECP (FIM, 2026-05-23):
*   Concrete Error Correction Pointers (ECP) fault model implementation.
*   Original file (Poremba) was a copyright-header-only stub; this fills
*   in the algorithm per Schechter et al. "Use ECP, not ECC, for hard
*   failures in resistive memories" (ISCA 2010).
*******************************************************************************/

#ifndef __FAULTMODELS_ECP_ECP_H__
#define __FAULTMODELS_ECP_ECP_H__

#include <map>
#include <cstdint>

#include "src/FaultModel.h"

namespace NVM {

/**
 * ECP-N: each cache-line-sized chunk maintains a pool of N spare
 * pointers. When a cell in that chunk fails, an unused pointer is
 * allocated to remap the failed bit. When all N pointers are
 * consumed, the line is declared permanently dead.
 *
 * Per-chunk state:
 *   - allocated: number of pointers consumed so far (0..ecpN)
 *   - corrected: cumulative number of successful corrections on
 *                this chunk (== allocated unless a re-fault on an
 *                already-spared bit; we model the simpler case
 *                where each Fault() call consumes one pointer if
 *                any are free)
 *
 * Granularity defaults to 64 B (typical ECC line). Configurable via
 * the ECPGranularity config key.
 */
class ECP : public FaultModel
{
  public:
    ECP( );
    ~ECP( ) { }

    /* Returns true if the fault was corrected (a pointer was
     * allocated). False = pool exhausted, line is dead. */
    bool Fault( NVMAddress faultAddr );

    void SetConfig( Config *conf, bool createChildren = true );

    /* Diagnostic / producer interface. */
    uint64_t CorrectedCount( ) const { return correctedTotal; }
    uint64_t DeadLineCount( ) const { return deadLines; }
    uint64_t GetN( ) const { return ecpN; }

  protected:
    uint64_t ecpN;            // pointers per chunk (typical 6)
    uint64_t granularity;     // chunk size in bytes (typical 64)

    /* allocated[chunkKey] = number of pointers consumed for this chunk */
    std::map<uint64_t, uint64_t> allocated;
    uint64_t correctedTotal;
    uint64_t deadLines;

  private:
    uint64_t ChunkKey( NVMAddress faultAddr ) const;
};

}; // namespace NVM

#endif
