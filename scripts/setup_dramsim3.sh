#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
# Fetch and build DRAMsim3 for the vendored nv-gem5 (phase-2b live tier).
#
# gem5 looks for ext/dramsim3/DRAMsim3/ (not a submodule; see the README
# next to it) and links libdramsim3.so from that directory, which is also
# what FIM_GEM5_LD_PATH points at. Pinned to the commit the 2026-09-02
# local reproduction used. Rebuild gem5 afterwards
# (./scripts/build_gem5_local.sh RISCV) so HAVE_DRAMSIM3 is picked up.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
DST="$REPO/gem5/ext/dramsim3/DRAMsim3"
PIN="${DRAMSIM3_COMMIT:-2981759}"
IMAGE="${FIM_GEM5_BUILDER_IMAGE:-fim-gem5-builder:latest}"
if [ ! -d "$DST/.git" ]; then
    git clone -q https://github.com/umd-memsys/DRAMsim3 "$DST"
fi
git -C "$DST" checkout -q "$PIN"
docker run --rm -v "$REPO:/work" -w /work/gem5/ext/dramsim3/DRAMsim3 "$IMAGE" make -j8
ls -la "$DST/libdramsim3.so"
