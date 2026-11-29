#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
# Build the runtime image hfim-sim-gem5:<version> (both variants + DRAMsim3).
# Long: a full gem5 build. Cached layers make rebuilds of the injector fast.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
VERSION=$(grep -E '^version:' "$ROOT/manifest.yaml" | awk '{print $2}')
docker build ${DOCKER_BUILD_ARGS:-} -t "hfim-sim-gem5:$VERSION" -t hfim-sim-gem5:latest "$ROOT"
echo "built hfim-sim-gem5:$VERSION"
