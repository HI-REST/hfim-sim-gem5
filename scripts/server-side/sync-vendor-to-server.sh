#!/usr/bin/env bash
# Sync vendor/nv-gem5/ and vendor/nv-NVmain/ from this repo to the
# build server. Source-of-truth lives in vendor/ as of the
# d048f83 vendor commit; the server's ~/nv-{gem5,NVmain}
# trees are DOWNSTREAM.
#
# Run this when:
#   - You edited vendor/nv-{gem5,NVmain}/... and want the change to
#     land in the next gem5 rebuild.
#   - phase-0.13-vendor-deploy-parity verify.sh fired red with
#     "load-bearing files diverged".
#
# Anti-pattern: do NOT edit ~/nv-gem5/ directly on the
# server. That edit will be invisible to git and will get overwritten
# by the next sync. Edit vendor/ + commit + sync.

set -euo pipefail

REMOTE="${REMOTE:-<user>@<server>}"
REMOTE_GEM5="${REMOTE_GEM5:-~/nv-gem5}"
REMOTE_NVMAIN="${REMOTE_NVMAIN:-~/nv-NVmain}"

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

if [ ! -d vendor/nv-gem5 ] || [ ! -d vendor/nv-NVmain ]; then
    echo "ERROR: vendor/nv-gem5 or vendor/nv-NVmain missing. Run from repo root."
    exit 1
fi

echo "== Syncing vendor/ -> $REMOTE =="
echo "  vendor/nv-gem5/   -> $REMOTE:$REMOTE_GEM5/"
echo "  vendor/nv-NVmain/ -> $REMOTE:$REMOTE_NVMAIN/"
echo
echo "Excluded: build/, .git/, __pycache__/"
echo

# --delete is intentionally OFF. The server has build artefacts
# (build/RISCV/gem5.opt etc.) we must preserve. If a file was
# deleted in vendor/, we will leave the server's stale copy until
# the operator decides to clean.
RSYNC_OPTS=(
    -av
    --exclude='build/'
    --exclude='.git/'
    --exclude='__pycache__/'
    --exclude='*.pyc'
    --exclude='*.bak'
    --exclude='*.bak-*'
    --exclude='.sconsign.dblite'
)

rsync "${RSYNC_OPTS[@]}" vendor/nv-gem5/   "$REMOTE:$REMOTE_GEM5/"
rsync "${RSYNC_OPTS[@]}" vendor/nv-NVmain/ "$REMOTE:$REMOTE_NVMAIN/"

echo
echo "== Sync complete =="
echo
echo "Next step: rebuild gem5 to pick up changes."
echo "  bash scripts/server-side/build-gem5-nvmain.sh"
echo
echo "Or trigger an incremental scons via the docker path:"
cat <<EOF
  ssh $REMOTE 'docker run --rm --user 1003:1003 \\
    -v $REMOTE_GEM5:$REMOTE_GEM5 \\
    -v $REMOTE_NVMAIN:$REMOTE_NVMAIN \\
    -v ~/hfim/fim-gem5-integration:~/hfim/fim-gem5-integration \\
    ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0 bash -c \\
    "cd $REMOTE_GEM5 && scons EXTRAS=$REMOTE_NVMAIN:~/hfim/fim-gem5-integration/simobjects-fim bitflip=1 build/RISCV/gem5.opt -j 8"'
EOF
