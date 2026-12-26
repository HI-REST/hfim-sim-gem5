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

# 3. The fault models: cache and DRAM ECC, stuck-at, the seeds of the
#    draws. PASS or FAIL per check, status 1 if one failed. The image
#    does not carry the tests, so they are mounted.
docker run --rm \
  -v "$PWD/integration/tests:/opt/hfim-sim-gem5/integration/tests:ro" \
  hfim-sim-gem5:<version> python3 \
  /opt/hfim-sim-gem5/integration/tests/fault_models/check_live.py
```

Without a gem5 build, `python3 -m pytest integration/tests/fault_models`
compiles the injector's and the cache ECC model's own methods against a
stand-in memory and cache and checks them. It needs a C++17 compiler.

## What the ECC models do

**Cache (`--cache-ecc`).** The fault stays in the array until the line
leaves, or a store overwrites the byte. A store to another byte of its
64-bit word also removes one wrong bit under SECDED, because the decoder
corrects the word before it is written back, and a wrong check bit. The
state dump shows the bytes a load would read. A level with policy `none`
has no ECC: the bit flips in the array itself. A CPU read passes the decoder: SECDED corrects one bit
and detects two, parity detects an odd number. A detected error is logged
as `FIM-ECC detected` or `FIM-ECC parity_detected` and then ends gem5 on
the assertion `isResponse()` in `packet.hh` (exit 134). A dirty line that
leaves the cache carries its wrong byte uncorrected.

**DRAM (`--dram-ecc`).** The flipped bits are counted per 64-bit word
before anything is written:

| Bits in the word | Memory | Log line |
|---|---|---|
| 1 | unchanged | `FIM-DRAM-ECC corrected bits=1 addr=0x<word>` |
| 2 | written wrong | `FIM-DRAM-ECC detected bits=2 addr=0x<word>` |
| 3 or more | written wrong | `FIM-DRAM-ECC silent bits=N addr=0x<word>` |

When every changed word was corrected, the report's target is
`dram_ecc_corrected[...]`.

**Stuck-at in a cache.** If the bit already holds the value, the array
stays as it is and the report has equal `original_value` and
`faulty_value`. The values of the check bits are not modelled, so a
stuck-at on a check bit always counts as a changed bit.

## Notes

- `EXTRAS` points scons at `integration/simobjects-fim/fim`, the
  FIMController SimObject sources, and at `nvmain/`. The
  `simobjects-fim/fim/` layout is the EXTRAS namespace convention; pass
  that directory, not `simobjects-fim/`.
- `bitflip=1` is required: gem5's SConstruct defines `TU_DORTMUND` only
  under it, and `src/mem/mem_ctrl.hh` declares the `tracer` member only
  under `TU_DORTMUND`, so without it `mem_ctrl.cc` does not compile.
