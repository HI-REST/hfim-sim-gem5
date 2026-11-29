# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

# hfim-sim-gem5 runtime image: gem5.opt (classic + MESI_Two_Level) built with
# the FIM SimObjects and NVMain, DRAMsim3, and the config scripts, on the
# exact dependency image the binaries must run in (libpython ABI).
FROM ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0 AS builder
ARG JOBS=8
WORKDIR /opt/hfim-sim-gem5
# Build inputs only: the config scripts and manifest are NOT build inputs,
# so editing them must not invalidate the (hour-long) scons layer.
COPY gem5/ gem5/
COPY nvmain/ nvmain/
COPY integration/simobjects-fim/ integration/simobjects-fim/
COPY install.sh ./
RUN apt-get update -qq && apt-get install -y -qq git >/dev/null && rm -rf /var/lib/apt/lists/*
RUN ./install.sh -j${JOBS} all

FROM ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0
WORKDIR /opt/hfim-sim-gem5
# The compiler of the gem5-se build target (manifest.yaml sdk.toolchains):
# a static Linux ELF needs a Linux libc, so the cross gcc and its libc. A
# benchmark then builds inside this image, on a Mac as on a Linux server.
# Before the copies below, so editing a config script keeps this layer.
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends gcc-riscv64-linux-gnu libc6-dev-riscv64-cross >/dev/null \
 && rm -rf /var/lib/apt/lists/*
COPY --from=builder /opt/hfim-sim-gem5/gem5/build/RISCV/gem5.opt gem5/build/RISCV/gem5.opt
COPY --from=builder /opt/hfim-sim-gem5/gem5/build/RISCV_MESI_Two_Level/gem5.opt gem5/build/RISCV_MESI_Two_Level/gem5.opt
COPY --from=builder /opt/hfim-sim-gem5/gem5/ext/dramsim3/DRAMsim3/libdramsim3.so gem5/ext/dramsim3/DRAMsim3/libdramsim3.so
COPY --from=builder /opt/hfim-sim-gem5/gem5/configs gem5/configs
COPY integration/configs integration/configs
COPY manifest.yaml ./
# amd64 image: on Apple Silicon Docker runs it under emulation (slower, works).
ENV LD_LIBRARY_PATH=/opt/hfim-sim-gem5/gem5/ext/dramsim3/DRAMsim3
LABEL org.hfim.simulator=hfim-sim-gem5
