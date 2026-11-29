#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
# Build a vendored nv-gem5 variant locally inside the fim-gem5-builder image.
#
# Usage: ./scripts/build_gem5_local.sh [RISCV|RISCV_MESI_Two_Level] [-jN]
#
# Two things that are NOT obvious and have each cost a session:
#   1. `bitflip=1` is mandatory. nv-gem5's SConstruct only defines
#      TU_DORTMUND=1 under that argument, and src/mem/mem_ctrl.hh guards
#      the `tracer` member (phase-0.6c null-guard patch) behind it.
#      Without it mem_ctrl.cc fails with "does not have any field named
#      'tracer'" (phase-6 HANDOFF 2026-05-24, again 2026-09-02).
#   2. EXTRAS must carry BOTH the FIM SimObjects and nv-NVmain, at the
#      paths the container sees (/work/...). The saved
#      build/<variant>/gem5.build/variables file remembers them once a
#      build has succeeded, but a fresh variant needs them explicit.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
VARIANT="${1:-RISCV_MESI_Two_Level}"
JOBS="${2:--j8}"
IMAGE="${FIM_GEM5_BUILDER_IMAGE:-fim-gem5-builder:latest}"
EXTRAS="/work/integration/simobjects-fim/fim:/work/nvmain"

exec docker run --rm -v "$REPO:/work" -w /work/gem5 "$IMAGE" \
    scons "$JOBS" bitflip=1 EXTRAS="$EXTRAS" "build/$VARIANT/gem5.opt"
