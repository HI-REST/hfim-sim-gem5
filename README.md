# hfim-sim-gem5

gem5, packaged for HFIM: the simulator, NVMain, and the fault injector
compiled into it. A campaign that targets caches, coherence structures
or memory models names this package and the version it needs.

How campaigns use it is in the
[gem5 backend](https://hi-rest.github.io/hfim/backends/gem5.html) page of
the [HFIM documentation](https://hi-rest.github.io/hfim/).

## Build it

On a laptop, as an image:

    ./build.sh                    # produces hfim-sim-gem5:<version>

On a server, in place:

    ./install.sh                  # builds both variants and DRAMsim3
    export HFIM_SIM_GEM5=$PWD

Either way `manifest.yaml` tells hfim where the binaries are, which
backends they provide, and which hfim versions they work with.

## What is here

| Directory | What it is |
|---|---|
| `gem5/` | the nv-gem5 fork of gem5 v23.0, with HFIM's edits listed in `VENDOR_README.md` |
| `nvmain/` | NVMain, for non-volatile memory models, with HFIM's edits listed in `VENDOR_README.md` |
| `integration/` | the FIM SimObjects and the gem5 config scripts |

Two binaries are built, because a gem5 binary carries one coherence
protocol: `build/RISCV/gem5.opt` for classic caches (backend `gem5`) and
`build/RISCV_MESI_Two_Level/gem5.opt` for Ruby MESI (backend
`gem5-ruby`).

In syscall-emulation mode, with `--guest-output`, the program's stdout
and stderr go to `guest_stdout.txt` and `guest_stderr.txt` in gem5's
outdir (the manifest's `guest_output`, since 23.5.0), not to gem5's
console, which keeps gem5's banner, the config script's lines and gem5's
diagnostics. Without the option the program writes into the console, as
in 23.4.0, so a core that does not pass it reads what it always read.

## Contributing

The injector is `integration/simobjects-fim/fim/fim_controller.cc`. It
compiles against this fork and not against upstream gem5, so it is
versioned here rather than in the
[hfim](https://github.com/HI-REST/hfim) repository. `integration/BUILD.md`
says how to build and check it.
