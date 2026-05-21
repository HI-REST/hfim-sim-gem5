# vendor/

Third-party source we own. Each subdirectory is a flattened (no `.git`)
snapshot of an upstream fork we depend on. We chose to vendor rather
than submodule because the upstreams are unmaintained (OMA-NVM /
TU-Dortmund forks last touched 2023-2024) and we'd rather carry the
weight than risk the source disappearing.

## Layout

```
vendor/
├── README.md                ← this file
├── .gitignore               ← excludes build/, __pycache__/, *.pyc, *.bak, *.orig
├── nv-gem5/                 ← gem5 v23.0 fork with NVMain integration hooks + bitflip framework
└── nv-NVmain/               ← NVMain 2.0 fork with TU-Dortmund bitflip extensions
```

The two folders are kept separate because they ARE two distinct
upstreams with independent release cadences. gem5's SConstruct can
mount NVMain as an external via `EXTRAS=$(pwd)/vendor/nv-NVmain`, which
is how the deployment server builds today.

## Why not reorganize the internals?

`vendor/nv-gem5/ext/` looks like it should be moveable - it contains
dramsim3, mcpat, systemc, googletest, pybind11, etc. **Don't move it.**
gem5's own build system (SConscripts throughout the tree) reaches into
`ext/` by hardcoded relative path. Flattening or renaming breaks
hundreds of upstream build files for no real benefit. The layout
inside each subdirectory is locked by that subdirectory's own build
system; only the layout BETWEEN `nv-gem5/` and `nv-NVmain/` is ours
to choose, and "two siblings under vendor/" is the cleanest expression.

## Provenance

| Component | Upstream | Vendored commit | Notes |
|-----------|----------|------------------|-------|
| nv-gem5   | https://github.com/OMA-NVM/nv-gem5 | af00e94a "FIM: friend declarations + accessors for fault injection" | gem5 v23.0 fork; carries NVMain interface + bitflip=1 build flag |
| nv-NVmain | https://github.com/OMA-NVM/nv-NVmain | 05b0e36 "Anonymized bitflip config." | NVMain 2.0 fork with the bitflip / endurance extensions |

If upstream ever resurrects and ships fixes, the refresh procedure is:

```
# 1. Pull upstream into a scratch directory
git clone https://github.com/OMA-NVM/nv-gem5 /tmp/nv-gem5-upstream

# 2. Diff against our vendored copy
diff -ruN vendor/nv-gem5 /tmp/nv-gem5-upstream | less

# 3. Merge any wanted changes manually, preserving OUR in-tree edits
#    (the mem_ctrl null-guards in particular - see below)

# 4. Re-record the upstream commit in the table above
```

## In-tree edits we carry on top of upstream

These are NOT in upstream; we own them as direct edits to vendored
source. If you refresh from upstream, re-apply.

### vendor/nv-gem5/src/mem/mem_ctrl.cc

Five TU_DORTMUND-related null-guards (phase-0.6c + phase-1.5b).
Search the file for "if (tracer)" and "if (!configPath.empty()"
to find all five sites. Without these the deployed binary
segfaults at tick 0 under TimingSimpleCPU on any campaign that
doesn't configure NVMain - which is most of them.

The `tracer(nullptr)` constructor initialiser (line 89) is
also load-bearing - it's the only thing that makes the
null-guards meaningful. Without it tracer is uninitialised
garbage and the guards pass through garbage values.

History: these were originally two .patch files under
`scripts/server-side/patches/` before the vendor commit
`d048f83` retired the patch convention. The commit message
on `d048f83` has the full narrative.

## Deploying vendored source to the build server

The server's nv-gem5 source tree at `~/nv-gem5/` is
downstream of `vendor/nv-gem5/` in this repo. To push edits:

```
# Sync one file
scp vendor/nv-gem5/src/mem/mem_ctrl.cc \
    <user>@<server>:~/nv-gem5/src/mem/mem_ctrl.cc

# Sync the whole vendor (rare - only when refreshing from upstream)
rsync -av --exclude='build/' vendor/nv-gem5/ \
    <user>@<server>:~/nv-gem5/

# Then rebuild
ssh <user>@<server> 'bash /opt/fim/scripts/server-side/build-gem5-nvmain.sh'
```

The phase-0.6d binary-probe gate (`plans/phases/phase-0.6d-patch-
application-gate/verify.sh`) confirms the deployed binary carries
the null-guards by looking for state_dump.json emission on a
register/memory campaign. If that gate goes red after a sync,
either the sync didn't land or scons didn't pick up the changed
file - check `ls -la ~/nv-gem5/build/RISCV/mem/mem_ctrl.o`
timestamps.
