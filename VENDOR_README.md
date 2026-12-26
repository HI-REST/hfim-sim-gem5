# Vendored source

Two upstream trees sit at the root of this repository as plain files
(no `.git`, no submodule):

```
gem5/      nv-gem5: gem5 v23.0 with NVMain hooks and the bitflip framework
nvmain/    nv-NVmain: NVMain 2.0 with the bitflip and endurance extensions
```

They are vendored rather than referenced because both upstreams are
research forks that are no longer maintained, and HFIM edits them in
place (listed below). Their licences are in `THIRD_PARTY_NOTICES` and
`REUSE.toml`.

They stay two separate trees because they are two upstreams. gem5's
SConstruct mounts NVMain as an extra, next to HFIM's SimObjects:

    EXTRAS=<repo>/integration/simobjects-fim/fim:<repo>/nvmain

`install.sh` and the `Dockerfile` pass exactly that. Do not reorganise
the inside of either tree: gem5's SConscripts reach into `gem5/ext/` and
across `gem5/src/` by fixed relative paths.

## Provenance

| Tree | Upstream | Base | Notes |
|---|---|---|---|
| `gem5/` | https://github.com/OMA-NVM/nv-gem5 | `b26f843` ("Anonymized bitflip") | gem5 v23.0; the bitflip framework is built with `bitflip=1` |
| `nvmain/` | https://github.com/OMA-NVM/nv-NVmain | `05b0e36` ("Anonymized bitflip config.") | NVMain 2.0 |

DRAMsim3 is not vendored: `install.sh` clones it into
`gem5/ext/dramsim3/DRAMsim3/` at a pinned commit (`DRAMSIM3_COMMIT`,
default `2981759`).

## HFIM's edits in `gem5/`

None of these is upstream. A refresh from upstream must keep them.

- **`src/mem/mem_ctrl.cc`: null guards around the bitflip tracer.**
  The constructor initialises `tracer(nullptr)`, the exit callback
  destroys the tracer only when there is one, the four
  `tracer->SetNextAccess(...)` calls are guarded by `if (tracer)`, and
  the config file is parsed only when `configPath` is set. Without them
  a campaign that does not configure the tracer (most of them)
  segfaults at tick 0. The guarded member exists only under
  `TU_DORTMUND`, which gem5's SConstruct defines only with `bitflip=1`;
  that is why every build passes `bitflip=1`.
- **Friend declarations and accessors for the injectors.**
  `friend class gem5::UltraInjector;` in `src/arch/riscv/tlb.hh`,
  `src/cpu/o3/{cpu,fetch,lsq,lsq_unit,regfile,rob}.hh`,
  `src/cpu/pred/{bpred_unit,ras}.hh` and
  `src/mem/cache/tags/tagged_entry.hh`, and `BaseCache::getTags()` in
  `src/mem/cache/base.hh`, so the injector in
  `integration/simobjects-fim/fim/` reaches the TLB, the physical
  register file, ROB, LSQ, branch predictor, return address stack and
  cache tags.
- **Cache ECC model (`src/mem/cache/base.{cc,hh}`).** A shadow map of
  injected faults per block (`FimEccFaultRecord`, `fimEccFaultMap`),
  filled by `registerFimEccFault()` and consulted when the CPU or the
  cache above reads (`applyFimEccDecode()`), scrubbed on writes
  (`handleFimEccWriteScrub()`), reported on eviction
  (`handleFimEccEviction()`) and drained at the end of a run
  (`fimDrainEccFaults()`); `fimGetBlockAddr()` exposes a block's
  address. Data that leaves the cache does not pass the decoder:
  `fimShipArrayByte()` puts the wrong byte in the copy that a
  writeback, a clean, a checkpoint's memory write or a snoop response
  sends (`src/mem/cache/cache.cc` for the snoop). The next level holds
  it as ordinary data.
- **Tag-array parity (`src/mem/cache/tags/base.{cc,hh}`).** Tag faults
  registered by set and way (`registerFimTagFault()`), applied when a
  lookup reads the stored tag, and drained at the end of a run
  (`fimDrainTagFaults()`).
- **Ruby hook (`src/mem/ruby/system/RubySystem.hh`).**
  `getControllers()` returns the registered controllers read-only, so
  the injector can reach their TBEs and message buffers.
- **Ruby build variant (`build_opts/RISCV_MESI_Two_Level`).** RISC-V
  with the MESI Two Level protocol, the second binary this package
  builds.
- **T-Head instruction decoding (`src/arch/riscv/isa/`).** The
  XTheadMemIdx and XTheadMemPair loads and stores
  (`formats/thead.isa`, with entries in `decoder.isa`, `bitfields.isa`,
  `operands.isa` and `formats/formats.isa`), and XTheadCmo and
  XTheadSync, which decode as ordered no-ops: they change no
  architectural state and do not flush gem5's caches.
- **XuanTie C906 and Allwinner D1 full-system support.** The C906
  vendor CSRs (`mxstatus`, `mhcr`, `mcor`, `mccr2`, `mhint`, `mrmr`,
  `mrvbr`, `mcounterwen`, and `sxstatus`/`shcr` as views of
  `mxstatus`/`mhcr`) as plain storage (`src/arch/riscv/regs/misc.hh`,
  `src/arch/riscv/isa.cc`), and the D1 peripherals a bare-metal image
  touches to boot and print (`src/dev/riscv/AllwinnerD1.py`,
  `allwinner_d1.{cc,hh}`, `SConscript`): the platform, the UART with
  its 4-byte register stride, and register files for the CCU, GPIO,
  watchdog and PLIC windows.

## HFIM's edits in `nvmain/`

- **NVM-resident tag store (`Simulators/gem5/NVMainMemory.py`,
  `nvmain_mem.{cc,hh}`, and a read-only accessor in `NVM/nvmain.h`).**
  A shadow of the tags a cache in front of NVMain would keep in the
  NVM, with coherence states, dirty writebacks and wear counters per
  set; the `nvm_tags` fault target injects into it, and a faulted
  writeback is dropped so that a later read sees stale data.
- **Addresses (`Simulators/gem5/nvmain_mem.cc`).** NVMain sees each
  address relative to the base of the range gem5 assigned to it, not
  after a hardcoded per-ISA offset, which is wrong on RISC-V, where gem5
  places memory near zero.
- **Fault correction model (`FaultModels/`, `src/Params.{cpp,h}`,
  `src/SubArray.{cpp,h}`, `src/SConscript`).** An optional `FaultModel`
  (ECP, error-correcting pointers, implemented on top of the upstream
  stub, with its factory) that the subarray consults on every read; `NullFaultModel` by default, and
  `src/SConscript` builds `src/FaultModel.cpp`.
- **Build (`SConscript`).** The repository root is on the include path
  so the gem5 glue code builds as an extra.

## Refreshing from upstream

1. Clone the upstream fork into a scratch directory.
2. Diff it against `gem5/` (or `nvmain/`).
3. Merge the wanted changes by hand, keeping every edit listed above.
4. Record the new base commit in the provenance table.
5. Rebuild both variants (`./build.sh`, or `./install.sh` natively) and
   run a register, a memory and a cache campaign: each must give masked
   and sdc outcomes, not all crash.
