#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
# Rebuild gem5.opt with NVMain + bitflip.
#
# Phase-4 NVMain live coverage is blocked on gem5.opt being linked
# against NVMain SimObjects. The current production gem5.opt
# (~/nv-gem5/build/RISCV/gem5.opt, built 2026-05-19 03:11)
# was rebuilt WITHOUT --extras pointing at nv-NVmain, so NVMainMemory
# is not available and phase-4 verify.sh --live skips A4.1.
#
# All preconditions for the rebuild ARE in place:
#   - nv-NVmain source at ~/nv-NVmain (with NVMain SimObject
#     SConscript under Simulators/gem5/).
#   - nv-gem5 configs/common/Options.py already has the argparse
#     passthrough for --nvmain-* CLI flags (the original optparse
#     patch at nv-NVmain/patches/gem5/nvmain2-gem5-11688+ pre-dates
#     gem5 v23's argparse migration; the equivalent v23 patch is
#     already merged into this nv-gem5 fork at line 106).
#   - The bitflip=1 flag enables the TU_DORTMUND modifications NVMain
#     write_pmu / read_pmu need.
#
# What's blocked: ~/nv-gem5/build/RISCV/gem5.build is
# owned by root. Only a sudo-capable user can clean+rebuild that
# tree. Run this script as a user who can sudo to enrique's gem5
# build (or chown the tree first).

set -euo pipefail

GEM5_ROOT="${GEM5_ROOT:-~/nv-gem5}"
NVMAIN_PATH="${NVMAIN_PATH:-~/nv-NVmain}"
SCONS_BIN="${SCONS_BIN:-~/gem5build/.venv/bin/scons}"
JOBS="${JOBS:-16}"

cd "$GEM5_ROOT"

[ -x "$SCONS_BIN" ] || { echo "scons not found at $SCONS_BIN"; exit 1; }
[ -d "$NVMAIN_PATH" ] || { echo "nv-NVmain not found at $NVMAIN_PATH"; exit 1; }

echo "== Phase 4 rebuild: gem5.opt with NVMain + bitflip =="
echo "  GEM5_ROOT     = $GEM5_ROOT"
echo "  NVMAIN_PATH   = $NVMAIN_PATH"
echo "  SCONS_BIN     = $SCONS_BIN"
echo "  JOBS          = $JOBS"
echo

# Ensure the build dir is writable by the invoking user. Production
# builds run as root via sudo; if you're not root, this will fail
# fast with a clear PermissionError rather than mid-build.
if [ ! -w "$GEM5_ROOT/build/RISCV/gem5.build/scons_config.log" ] 2>/dev/null; then
    echo "WARN: build/RISCV/gem5.build/scons_config.log is not writable by"
    echo "  $(id -un). The build will fail at the SCons configure step."
    echo "  Either:"
    echo "    sudo $0                    # run as root"
    echo "    sudo chown -R \$(id -un) build/  # transfer ownership (recommended)"
    echo
fi

# Backup the current gem5.opt so a regression can be undone.
if [ -f "build/RISCV/gem5.opt" ]; then
    cp -p build/RISCV/gem5.opt "build/RISCV/gem5.opt.bak.pre-nvmain-rebuild" 2>/dev/null || true
fi

"$SCONS_BIN" \
    EXTRAS="$NVMAIN_PATH" \
    bitflip=1 \
    build/RISCV/gem5.opt \
    -j "$JOBS"

echo
echo "== rebuild complete =="
echo "Verify NVMain linked:"
echo "  nm -D build/RISCV/gem5.opt | grep -i nvmain | head"
nm -D build/RISCV/gem5.opt 2>/dev/null | grep -i nvmain | head || true
echo
echo "Phase-4 verify:"
echo "  cd /opt/fim && phases/phase-4-nvmain/verify.sh --live"
