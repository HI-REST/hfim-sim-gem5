#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
# Native install: build DRAMsim3 and both gem5 variants in place.
#
# Usage: ./install.sh [-jN] [RISCV|RISCV_MESI_Two_Level|all]
#
# Facts that have each cost a session:
#   * `bitflip=1` is mandatory: nv-gem5's SConstruct only defines
#     TU_DORTMUND=1 under it, and src/mem/mem_ctrl.hh guards the `tracer`
#     member behind that define. Without it mem_ctrl.cc fails to compile.
#   * EXTRAS must carry BOTH the FIM SimObjects and NVMain.
#   * gem5.opt must run in the same environment it was built in (libpython
#     ABI). On a laptop use build.sh (Docker) instead of this script.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
JOBS="-j8"; WHAT="all"
for a in "$@"; do case "$a" in -j*) JOBS="$a";; *) WHAT="$a";; esac; done
command -v scons >/dev/null || { echo "scons not found: install gem5's build dependencies or use ./build.sh (Docker)"; exit 1; }

DRAMSIM="$ROOT/gem5/ext/dramsim3/DRAMsim3"
if [ ! -d "$DRAMSIM/.git" ]; then
    git clone -q https://github.com/umd-memsys/DRAMsim3 "$DRAMSIM"
    git -C "$DRAMSIM" checkout -q "${DRAMSIM3_COMMIT:-2981759}"
fi
[ -f "$DRAMSIM/libdramsim3.so" ] || make -C "$DRAMSIM" "$JOBS"

EXTRAS="$ROOT/integration/simobjects-fim/fim:$ROOT/nvmain"
cd "$ROOT/gem5"
for v in $( [ "$WHAT" = all ] && echo "RISCV RISCV_MESI_Two_Level" || echo "$WHAT" ); do
    scons "$JOBS" bitflip=1 EXTRAS="$EXTRAS" "build/$v/gem5.opt"
done
echo "hfim-sim-gem5: built $WHAT under $ROOT/gem5/build/; export HFIM_SIM_GEM5=$ROOT"
