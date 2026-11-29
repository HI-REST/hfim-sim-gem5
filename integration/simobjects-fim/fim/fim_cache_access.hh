/*
 * Copyright (C) 2024 HI-REST and the HFIM contributors
 * SPDX-License-Identifier: MIT
 *
 * Cache access helper for FIMController.
 *
 * BaseCache::tags is protected, so FIMController cannot directly
 * iterate over cache blocks for fault injection. This header
 * documents the required one-line patch to BaseCache.
 *
 * REQUIRED PATCH (src/mem/cache/base.hh):
 * Add to the public section of class BaseCache:
 *
 *     BaseTags* getTags() const { return tags; }
 *
 * This is applied automatically by the build script
 * (scripts/build.sh) when installing FIMController SimObjects
 * into the nv-gem5 source tree.
 */

#ifndef __FIM_FIM_CACHE_ACCESS_HH__
#define __FIM_FIM_CACHE_ACCESS_HH__

#include "mem/cache/base.hh"
#include "mem/cache/cache_blk.hh"
#include "mem/cache/tags/base.hh"

#endif // __FIM_FIM_CACHE_ACCESS_HH__
