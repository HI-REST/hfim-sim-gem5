# Building gem5.opt for HFIM

## Build where it runs

gem5.opt must be built in the same environment it runs in. It links
against one `libpython3.10` at build time; if it loads a different one at
run time, `Py_FinalizeEx` segfaults during interpreter teardown, which
takes down the FIMController exit callbacks that write `state_dump.json`,
and every injection is classified as a crash.

So the image build compiles gem5 inside
`ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0` and the runtime image
is that same base (`Dockerfile`), and a native install compiles and runs
on the same host (`install.sh`).

## How to build

As an image:

```bash
./build.sh                  # hfim-sim-gem5:<version>
```

Natively, with gem5's build dependencies installed:

```bash
./install.sh -j8 all        # or RISCV / RISCV_MESI_Two_Level
export HFIM_SIM_GEM5=$PWD
```

Both run, for each variant:

```bash
cd gem5
scons -j8 bitflip=1 \
  EXTRAS=<repo>/integration/simobjects-fim/fim:<repo>/nvmain \
  build/<variant>/gem5.opt
```

A full build takes well over half an hour per variant.

## How to validate

```bash
# 1. Smoke: gem5.opt prints its help and exits 0
docker run --rm hfim-sim-gem5:latest \
  /opt/hfim-sim-gem5/gem5/build/RISCV/gem5.opt --help | head -3

# 2. End to end, from a campaign repository made from
#    hfim-template-nezha-c906-gem5:
hfim run campaigns/fibonacci/register.yaml
# Expected: a mix of masked and sdc rows in injections.csv, not 100% crash.
```

## Notes

- `EXTRAS` points scons at `integration/simobjects-fim/fim`, the
  FIMController SimObject sources, and at `nvmain/`. The
  `simobjects-fim/fim/` layout is the EXTRAS namespace convention; pass
  that directory, not `simobjects-fim/`.
- `bitflip=1` is required: gem5's SConstruct defines `TU_DORTMUND` only
  under it, and `src/mem/mem_ctrl.hh` declares the `tracer` member only
  under `TU_DORTMUND`, so without it `mem_ctrl.cc` does not compile.
