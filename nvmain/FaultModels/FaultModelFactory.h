/*******************************************************************************
* Phase-13-NVMain-ECP (FIM, 2026-05-23): factory parallel to
* Endurance/EnduranceModelFactory.h. Dispatches on a string key to
* return a FaultModel subclass instance.
*******************************************************************************/

#ifndef __FAULTMODELS_FAULTMODELFACTORY_H__
#define __FAULTMODELS_FAULTMODELFACTORY_H__

#include "src/FaultModel.h"
#include <string>

namespace NVM {

class FaultModelFactory
{
  public:
    FaultModelFactory( ) {}
    ~FaultModelFactory( ) {}

    static FaultModel *CreateFaultModel( std::string modelName );
};

};

#endif
