# hfim-sim-gem5

The gem5 simulator package for HFIM: the nv-gem5 v23 fork (`gem5/`, with
our cache/ECC/NVMain patches), NVMain (`nvmain/`), the FIM SimObjects and
config scripts (`integration/`), DRAMsim3 (fetched by install.sh), and a
`manifest.yaml` that tells hfim-core how to use it.

Two runtime forms, one manifest:

- laptop: `./build.sh` produces the image `hfim-sim-gem5:<version>` with
  both binaries inside; core runs campaigns through it with
  `HFIM_RUNTIME=docker`.
- server: `./install.sh` builds in place; export `HFIM_SIM_GEM5=$(pwd)` and
  run with `HFIM_RUNTIME=native`.

Variants: `build/RISCV/gem5.opt` (classic caches, backend `gem5`) and
`build/RISCV_MESI_Two_Level/gem5.opt` (Ruby MESI, backend `gem5-ruby`).

History: extracted from HFIM on 2026-09-04 with git filter-repo
(`vendor/nv-gem5` -> `gem5/`, `vendor/nv-NVmain` -> `nvmain/`,
`fim-gem5-integration` -> `integration/`, the build scripts -> `scripts/`).
`VENDOR_README.md` lists the patches applied to gem5 and NVMain.
