# C906 timing for a bare-metal D1 project

Copy these settings into a full-system HFIM project that boots a D1 image
at `0x40000000`. The project keeps its own firmware, benchmarks, result
checks, fault settings and run limits. The simulator package implements
the model. The project selects the CPU, clock, caches and memory system.

This example requires the **unreleased** `hfim-sim-gem5@23.6.0` candidate.
Version 23.5.0 lacks these options. The existing
`hfim-template-nezha-c906-gem5` uses syscall emulation for Linux programs.
Keep that template on its existing scripts. The `d1` options here require
the full-system platform.

## Apply the example

1. Merge [board.yaml](board.yaml) into the board file named by your
   `hfim.yaml`. It selects `C906MinorCPU` at 1008 MHz with a 32 KiB,
   two-way L1I and a 32 KiB, four-way L1D, 64-byte lines, no L2 and
   256 MiB of mapped memory.
2. Copy [_timing.yaml](campaigns/_timing.yaml) and
   [_timing-single-run.yaml](campaigns/_timing-single-run.yaml) into
   `campaigns/`. The first selects gem5, the D1 platform and five AXI and
   DDR settings. The second keeps those settings and adds the stop at
   `fim_exit`.
3. Set the simulator pin in `hfim.yaml`. Check for any campaign-level pin
   that would override it.

   ```yaml
   simulator: hfim-sim-gem5@23.6.0
   ```

4. For a single-run image, make this change to an existing campaign.
   Keep the rest of the campaign, including the benchmark and outputs.

   ```diff
   +include: _timing-single-run.yaml
   -simulator_backend: gem5
   -gem5_platform: d1
   -gem5_args:
   -  - --stop-at-fim-exit
   ```

   Paths are relative to the campaign. For `campaigns/mmult/l1d.yaml`,
   use `../_timing-single-run.yaml`. For UART-based runs, use
   `_timing.yaml` and retain your own UART controls in the complete
   option list.

**A campaign's `gem5_args` replaces the whole shared list.** Keeping only
`[--stop-at-fim-exit]` would drop all five timing settings. An empty list
also wins. Omit the key or use `null` to inherit the list. When several
files supply a value, the first included file wins. An including file can
override its own included files.

## Check the settings before running

Use the path of your campaign. This command resolves the configuration
without running a simulation.

```sh
hfim run campaigns/check.yaml --explain
```

| Setting | Expected value or source for a single-run image |
|---|---|
| `simulator` | `hfim-sim-gem5@23.6.0` from `hfim.yaml` |
| `cpu_model` and `cpu_clock` | `C906MinorCPU` and `1008MHz` from `board.yaml` |
| `simulator_backend` and `gem5_platform` | `gem5` and `d1` from `_timing.yaml` |
| `gem5_args` | All six options from `_timing-single-run.yaml`, ending in `--stop-at-fim-exit` |

The golden and injection commands receive the same machine options.
Check `gem5_stdout.log` for the simulator's assessment of the Nezha
settings and `config.ini` for the machine actually built. For a completed
campaign, `provenance.json` records the included files and their hashes
under `inputs.included_files`.

## Ship a different board

For another board with the D1 memory map and boot path, package your
`board.yaml`, campaign includes, firmware and simulator pin with the
project. HFIM needs no registry entry for the board.

- **CPU and caches.** `C906MinorCPU` selects the single-issue core and L1
  timing. Plain `MinorCPU` retains generic timing. The default clock is
  1 GHz for both. Set the measured board clock explicitly. Campaign
  settings `cpu_model`, `cpu_clock`, `memory_size` and `cache_config`
  override the corresponding board settings.
- **AXI and DDR.** Select the AXI divider separately. Give all four
  `--dram-*` options together or omit them all for gem5's default memory.
  Selecting a CPU alone never selects Nezha memory. The line-fill
  interlock applies only to a 32 KiB, four-way L1D with 64-byte lines.
  Other geometries use generic miss handling. The simulator reports
  differences from the [measured configuration](../../../docs/d1-single-run.md).
- **Example variant.** Set `cpu.clock` to `720MHz` and use the following
  complete list in a separate single-run include. These settings illustrate
  a one-rank board. They have no board timing validation.

  ```yaml
  include: _timing.yaml
  gem5_args:
    - --axi-divider=3
    - --dram-bus-clock=333MHz
    - --dram-ranks=1
    - --dram-device-width=16
    - --dram-tck=1500ps
    - --stop-at-fim-exit
  ```

Keep the common run options in the include used by the campaign. If you
edit the five options in `_timing.yaml`, also update any full list that
overrides them, including `_timing-single-run.yaml`.

## When to fork the simulator

A different memory map, boot sequence or combination of existing gem5
objects can use new Python configuration scripts. In your package
`manifest.yaml`, declare the matching pair under `configs`. For example,
a platform called `myboard` could use these entries.

```yaml
configs:
  golden_myboard: integration/configs/golden_myboard.py
  inject_myboard: integration/configs/inject_myboard.py
```

Select it with `gem5_platform: myboard` in your project and pin your
package in `hfim.yaml`. Python-only changes can reuse compatible gem5
executables. Repackage the scripts in your image or native installation.
New SimObject parameters or changes to the execution pipeline and cache
logic require [rebuilding gem5](../../BUILD.md).

Give each changed package a distinct version or name and update its
runtime paths and image tag. Changing the CPU, platform or options changes
the golden identity. Editing a native Python script in place under the
same pin can reuse stale goldens if the file is absent from `host.files`.
Pin 23.5.0 for reproducing experiments that used that release.

## Install from source

The candidate has no published image. From a matching checkout, use the
HFIM installer in the environment where the simulator will run.

```sh
hfim sim install --path /path/to/hfim-sim-gem5 --no-update
hfim sim list
```

Docker installations build the image from the checkout. For native
execution, the server administrator uses `HFIM_RUNTIME=native` and the
same install command with the build dependencies available. The HFIM
client transfers project files. A remote server must already have the
pinned simulator package installed.
