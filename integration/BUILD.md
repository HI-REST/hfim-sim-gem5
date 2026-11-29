# Building gem5.opt for FIM

## Why this matters

gem5.opt must be built **inside the same docker image it runs in**. Otherwise
the binary links against one `libpython3.10` at build time and loads a
different one at run time, and `Py_FinalizeEx` segfaults during interpreter
teardown - taking down the FIMController exit callbacks that emit
`state_dump.json` and corrupting outcome classification.

The server's `gem5.opt` was previously cross-compiled on the Debian 12 host
(Python 3.11 + a non-system libpython3.10) and bind-mounted into the
`ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0` runtime image (its own
libpython3.10). The ABI mismatch produced 100% crash outcomes for every
campaign until this build procedure was adopted.

## How to rebuild

One-shot rebuild from a clean state. Replace the bind-mount source paths
with whatever your checkout has:

```bash
ssh <user>@<server>
docker run --rm \
  -v ~/nv-gem5:/work/nv-gem5 \
  -v ~/hfim:/work \
  -w /work/nv-gem5 \
  --user 0:0 \
  ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0 \
  bash -lc '
    set -e
    # If you need a fully clean rebuild, uncomment:
    # rm -rf build/RISCV
    scons build/RISCV/gem5.opt \
      EXTRAS=/work/fim-gem5-integration/simobjects-fim/fim \
      -j$(nproc)
    ldd build/RISCV/gem5.opt | grep python  # sanity: libpython3.10.so found
  '
```

Wall-clock: ~30-45 minutes on the server. The host `gem5.opt` at
`~/nv-gem5/build/RISCV/gem5.opt` is overwritten with a
matched-libpython binary. The existing campaign invocation
(`Gem5SimulatorController.MODE_DOCKER_HOSTBIN`) needs no changes -
campaign-time docker `run` still bind-mounts the binary into the same
image, and now the libpython at run matches the one at build.

## How to validate

```bash
# 1. Smoke: gem5.opt should print help, exit 0
docker run --rm -v $HOME/nv-gem5:$HOME/nv-gem5 \
  ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0 \
  ~/nv-gem5/build/RISCV/gem5.opt --help | head -3

# 2. End-to-end: fibonacci campaign should produce real MASKED/SDC outcomes,
#    not 100% crash or 100% infrastructure_failure.
cd /path/to/FIM-client
./run.sh benchmarks/fibonacci --simulator gem5 -n 10
# Expected: mix of masked / sdc / infrastructure_failure rows in the CSV.
```

## Notes

- `EXTRAS=/work/fim-gem5-integration/simobjects-fim/fim` points scons at the
  FIMController SimObject sources. The `simobjects-fim/fim/` layout is the
  EXTRAS namespace convention; do NOT pass `simobjects/` (without the
  `-fim/fim` suffix) - that was the older layout pre-`6be2faf`.
- The mount path `/work` is arbitrary but matches the path embedded in
  prior builds' debug info, keeping `strings gem5.opt` output stable
  across rebuilds.
- `--user 0:0` (root inside container) is needed because scons writes
  generated headers into `build/RISCV/` which is the bind-mounted host
  directory; if you run as non-root you may hit permission issues
  depending on the host directory's ownership.
