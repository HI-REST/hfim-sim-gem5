/*******************************************************************************
* Copyright (c) 2012-2014, The Microsystems Design Labratory (MDL)
* Department of Computer Science and Engineering, The Pennsylvania State University
* All rights reserved.
*
* Phase-13-NVMain-ECP (FIM, 2026-05-23): concrete implementation
* added on top of the upstream-stub.
*******************************************************************************/

#include "FaultModels/ECP/ECP.h"
#include "src/Config.h"

#include <iostream>

namespace NVM {

ECP::ECP( )
    : ecpN(6), granularity(64), correctedTotal(0), deadLines(0)
{
}

void
ECP::SetConfig( Config *conf, bool /*createChildren*/ )
{
    FaultModel::SetConfig( conf );

    if( conf->KeyExists( "ECPN" ) ) {
        int n = conf->GetValue( "ECPN" );
        if( n > 0 ) ecpN = static_cast<uint64_t>(n);
    }
    if( conf->KeyExists( "ECPGranularity" ) ) {
        int g = conf->GetValue( "ECPGranularity" );
        if( g > 0 ) granularity = static_cast<uint64_t>(g);
    }
    if( granularity == 0 ) {
        granularity = 64;
    }

    std::cout << "NVMain ECP: ecpN=" << ecpN
              << " granularity=" << granularity << " bytes\n";
}

uint64_t
ECP::ChunkKey( NVMAddress faultAddr ) const
{
    // Round the physical address down to chunk boundary. ECP pools
    // are per-cache-line; faults inside the same chunk share the
    // pointer pool.
    uint64_t paddr = faultAddr.GetPhysicalAddress( );
    return paddr / granularity;
}

bool
ECP::Fault( NVMAddress faultAddr )
{
    uint64_t key = ChunkKey( faultAddr );
    uint64_t used = 0;
    auto it = allocated.find( key );
    if( it != allocated.end( ) ) {
        used = it->second;
    }

    if( used >= ecpN ) {
        // Pool exhausted - line is dead. Do not consume another
        // pointer (it doesn't exist).
        deadLines++;
        return false;
    }

    // Allocate one pointer.
    allocated[key] = used + 1;
    correctedTotal++;
    return true;
}

}; // namespace NVM
