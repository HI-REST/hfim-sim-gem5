/*******************************************************************************
* Phase-13-NVMain-ECP (FIM, 2026-05-23).
*******************************************************************************/

#include "FaultModels/FaultModelFactory.h"
#include "FaultModels/ECP/ECP.h"

#include <iostream>

namespace NVM {

FaultModel *
FaultModelFactory::CreateFaultModel( std::string modelName )
{
    FaultModel *fm = NULL;

    if( modelName == "" || modelName == "NullFaultModel" ) {
        // Base FaultModel returns false from Fault() - no correction.
        fm = new FaultModel( );
    }
    else if( modelName == "ECP" ) {
        fm = new ECP( );
    }
    else {
        std::cout << "NVMain: FaultModel " << modelName
                  << " not found in factory; falling back to "
                     "NullFaultModel (no correction).\n";
        fm = new FaultModel( );
    }

    return fm;
}

}; // namespace NVM
