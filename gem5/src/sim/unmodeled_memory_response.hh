/*
 * SPDX-License-Identifier: BSD-3-Clause
 */

#ifndef __SIM_UNMODELED_MEMORY_RESPONSE_HH__
#define __SIM_UNMODELED_MEMORY_RESPONSE_HH__

#include <exception>
#include <iostream>
#include <string>

#include "sim/sim_exit.hh"

namespace gem5
{

enum class UnmodeledMemoryResponse
{
    Data,
    Store,
    Cache
};

inline constexpr int UnmodeledMemoryResponseExitCode = 86;

inline std::string
unmodeledMemoryResponseCause(UnmodeledMemoryResponse reason)
{
    switch (reason) {
      case UnmodeledMemoryResponse::Data:
        return "FIM_SIMULATOR_STOP_V1 unmodeled_data_response";
      case UnmodeledMemoryResponse::Store:
        return "FIM_SIMULATOR_STOP_V1 unmodeled_store_response";
      case UnmodeledMemoryResponse::Cache:
        return "FIM_SIMULATOR_STOP_V1 unmodeled_cache_response";
    }
    std::terminate();
}

inline void
stopForUnmodeledMemoryResponse(UnmodeledMemoryResponse reason)
{
    const auto cause = unmodeledMemoryResponseCause(reason);
    std::cerr << cause << std::endl;
    exitSimLoopNow(cause, UnmodeledMemoryResponseExitCode);
}

} // namespace gem5

#endif // __SIM_UNMODELED_MEMORY_RESPONSE_HH__
