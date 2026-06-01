#!/usr/bin/env bash
# Server-side FIM command - called by students via SSH
#
# Installed at /opt/fim/fim-run.sh
# Students call: ssh fim-<user>@server fim-run <command> [args]
#
# Commands:
#   fim-run build   <benchmark> [--arch riscv64]
#   fim-run golden  <benchmark> [--arch riscv64]
#   fim-run campaign <benchmark> [--arch riscv64] [-n 20] [--fault register] [--workers 1] [--seed 42]
#   fim-run run     <benchmark> [...]         # build + golden + campaign (all-in-one)
#   fim-run list                              # list user's benchmarks
#   fim-run results                           # list campaign results
#
set -euo pipefail

# Resolve paths (follow symlinks)
FIM_ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
export PYTHONPATH="$FIM_ROOT"
CALLER_USER="$(whoami)"
# Extract username: fim-enrique → enrique
USERNAME="${CALLER_USER#fim-}"
USER_BASE="/srv/fim/users/${USERNAME}"
export FIM_LOG_DIR="$USER_BASE/logs"
export FIM_USER_VENV="$USER_BASE/.venv"
mkdir -p "$FIM_LOG_DIR"

# Verify user workspace exists
if [ ! -d "$USER_BASE" ]; then
    echo "Error: workspace not found for user '${USERNAME}' at ${USER_BASE}"
    exit 1
fi

# Ensure SDK symlink for Rust builds (../../sdk/ reference)
[ ! -e "$USER_BASE/sdk" ] && ln -sf "$FIM_ROOT/sdk" "$USER_BASE/sdk"

# ── Notification helpers ─────────────────────────────────────────
NOTIFY_CONF="$USER_BASE/.fim_notify.conf"

_load_notify_conf() {
    NOTIFY_TOKEN=""
    NOTIFY_CHAT=""
    if [ -f "$NOTIFY_CONF" ]; then
        NOTIFY_TOKEN=$(grep "telegram_bot_token" "$NOTIFY_CONF" | cut -d= -f2)
        NOTIFY_CHAT=$(grep "telegram_chat_id" "$NOTIFY_CONF" | cut -d= -f2)
    fi
}

_notify_message() {
    local msg="$1"
    _load_notify_conf
    [ -z "$NOTIFY_TOKEN" ] || [ -z "$NOTIFY_CHAT" ] && return
    curl -s -X POST "https://api.telegram.org/bot${NOTIFY_TOKEN}/sendMessage" \
        -d chat_id="$NOTIFY_CHAT" -d text="$msg" > /dev/null 2>&1
}

_notify_file() {
    local file="$1" caption="${2:-}"
    _load_notify_conf
    [ -z "$NOTIFY_TOKEN" ] || [ -z "$NOTIFY_CHAT" ] && return
    [ -f "$file" ] || return
    curl -s -X POST "https://api.telegram.org/bot${NOTIFY_TOKEN}/sendDocument" \
        -F chat_id="$NOTIFY_CHAT" \
        -F document=@"$file" \
        -F caption="$caption" > /dev/null 2>&1
}

_get_latest_result() {
    local bench="$1" arch="${2:-riscv64}"
    ls -td "$USER_BASE/results/${bench}_${arch}_"* 2>/dev/null | head -1
}

# ── Gateway dispatch (phase-A1) ──────────────────────────────────
# Submit a campaign config to the server-side API gateway over its Unix
# domain socket and stream the runner's stdout back to the caller, so the
# student sees the same output as a direct run. Returns the runner's
# return code (non-zero -> caller falls back to direct exec).
#
# The gateway runs the SAME fim/scripts/run_campaign.py on the SAME
# $CONFIG; this only changes WHO spawns it (the API process vs this shell).
# Requires: curl with --unix-socket, python3 for JSON encode/parse.
_dispatch_via_gateway() {
    local config="$1" gem5_env="$2"
    local sock="${FIM_SOCKET_PATH:-${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/fim/api.sock}"

    # Build the JSON body: config path + optional gem5 env overlay. The user
    # is the account fim-run runs as; the ledger keys per-injection rows on it
    # (an empty user makes the gateway skip the campaign row, so the runs FK
    # would fail and persistence would silently record nothing).
    local user
    user="$(id -un)"
    local body
    body=$(.venv/bin/python3 -c "
import json, sys
env = {}
for kv in sys.argv[2].split():
    if '=' in kv:
        k, v = kv.split('=', 1)
        env[k] = v
print(json.dumps({'config_path': sys.argv[1], 'env': env, 'user': sys.argv[3]}))
" "$config" "$gem5_env" "$user")

    # Submit -> get campaign_id.
    local cid
    cid=$(curl -sS --unix-socket "$sock" \
        -X POST "http://localhost/v1/campaigns" \
        -H "Content-Type: application/json" \
        -d "$body" \
        | .venv/bin/python3 -c "import json,sys; print(json.load(sys.stdin).get('campaign_id',''))")
    [ -n "$cid" ] || return 1

    # Stream stdout: decode SSE 'line' frames; stop on the 'done' frame,
    # propagating its return code.
    curl -sS -N --unix-socket "$sock" \
        "http://localhost/v1/campaigns/${cid}/stream" \
        | .venv/bin/python3 -c "
import json, sys
rc = 0
for raw in sys.stdin:
    raw = raw.strip()
    if not raw.startswith('data:'):
        continue
    payload = json.loads(raw[len('data:'):].strip())
    if 'line' in payload:
        print(payload['line'], flush=True)
    elif payload.get('event') == 'done':
        rc = int(payload.get('rc', 0))
        break
sys.exit(rc)
"
}

_summarize_csv() {
    local csv="$1"
    [ -f "$csv" ] || return
    awk -F, 'NR>1{a[$9]++} END{for(k in a) printf "%s: %d, ",toupper(k),a[k]}' "$csv" | sed 's/, $//'
}

# Snapshot benchmark source into result directory for reproducibility
_snapshot_source() {
    local bench_dir="$1" result_dir="$2"
    [ -d "$bench_dir" ] && [ -d "$result_dir" ] || return 0

    local source_dir="$result_dir/source"
    mkdir -p "$source_dir"

    # Copy source files only (no build artifacts)
    find "$bench_dir" -maxdepth 1 \( -name "*.c" -o -name "*.h" -o -name "*.rs" -o -name "*.S" \
        -o -name "Cargo.toml" -o -name "fim.yaml" -o -name "*.py" -o -name "Makefile" \) \
        -exec cp {} "$source_dir/" \;

    # Source hash for integrity
    local source_hash
    source_hash=$(find "$source_dir" -type f -exec sha256sum {} \; 2>/dev/null | sort | sha256sum | cut -d' ' -f1)

    # Write provenance manifest
    cat > "$result_dir/provenance.json" <<PROVEOF
{
    "source_hash": "$source_hash",
    "snapshot_time": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
    "benchmark": "$(basename "$bench_dir")",
    "restore_hint": "cp source/* benchmarks/$(basename "$bench_dir")/"
}
PROVEOF

    # Make source files read-only so students don't accidentally edit them
    # (keep directory writable for server cleanup)
    find "$source_dir" -type f -exec chmod a-w {} \; 2>/dev/null

}

# Read user limits
MAX_WORKERS=1
if [ -f "$USER_BASE/.fim_user.json" ]; then
    MAX_WORKERS=$(python3 -c "import json; print(json.load(open('$USER_BASE/.fim_user.json')).get('max_workers', 1))" 2>/dev/null || echo 1)
fi

CMD="${1:-help}"
shift 2>/dev/null || true

case "$CMD" in

# ── List benchmarks ──────────────────────────────────────────────
list)
    echo "Benchmarks for ${USERNAME}:"
    for d in "$USER_BASE"/benchmarks/*/; do
        [ ! -d "$d" ] && continue
        name=$(basename "$d")
        status=""
        # Check build status per arch
        if ls "$d"/build/*.elf &>/dev/null; then
            for elf in "$d"/build/*.elf; do
                status="$status [$(basename "$elf")]"
            done
        fi
        [ -z "$status" ] && status=" (not built)"
        # Check fim.yaml
        [ -f "$d/fim.yaml" ] && status="$status [fim.yaml]"
        echo "  $name$status"
    done
    ;;

# ── List results ──────────────────────────────────────────────────
results)
    echo "Results for ${USERNAME}:"
    if [ -d "$USER_BASE/results" ]; then
        for d in "$USER_BASE"/results/*/; do
            [ ! -d "$d" ] && continue
            name=$(basename "$d")
            # Show outcome counts if injections.csv exists
            csv="$d/injections.csv"
            if [ -f "$csv" ]; then
                total=$(tail -n +2 "$csv" | wc -l)
                echo "  $name  ($total injections)"
            else
                echo "  $name"
            fi
        done
    else
        echo "  (none)"
    fi
    ;;

# ── Cleanup server results ───────────────────────────────────────
cleanup)
    if [ -d "$USER_BASE/results" ]; then
        count=$(find "$USER_BASE/results" -mindepth 1 -maxdepth 1 -type d | wc -l)
        if [ "$count" -gt 0 ]; then
            rm -rf "$USER_BASE/results"/*
            echo "Cleaned $count result(s) from server"
        else
            echo "No results to clean"
        fi
    else
        echo "No results to clean"
    fi
    ;;

# ── Batch campaign ────────────────────────────────────────────────
batch)
    BATCH_FILE="${1:?Usage: fim-run batch <campaign.yaml>}"
    if [ ! -f "$BATCH_FILE" ]; then
        # try in benchmarks dir
        [ -f "$USER_BASE/benchmarks/$BATCH_FILE" ] && BATCH_FILE="$USER_BASE/benchmarks/$BATCH_FILE"
        [ -f "$USER_BASE/$BATCH_FILE" ] && BATCH_FILE="$USER_BASE/$BATCH_FILE"
    fi
    if [ ! -f "$BATCH_FILE" ]; then
        echo "Error: batch file not found: $BATCH_FILE"
        exit 1
    fi

    # Parse batch YAML and run each campaign
    $FIM_ROOT/.venv/bin/python3 -c "
import yaml, sys, subprocess, os

with open('$BATCH_FILE') as f:
    batch = yaml.safe_load(f)

defaults = batch.get('defaults', {})
campaigns = batch.get('campaigns', [])

if not campaigns:
    print('Error: no campaigns defined in batch file')
    sys.exit(1)

total = len(campaigns)
print(f'Batch: {total} campaigns')
print()

for i, camp in enumerate(campaigns):
    # merge defaults with campaign overrides
    cfg = dict(defaults)
    cfg.update(camp)

    bench = cfg.get('benchmark', '')
    if not bench:
        print(f'[{i+1}/{total}] Skipping: no benchmark specified')
        continue

    arch = cfg.get('arch', 'riscv64')
    injections = cfg.get('injections', 20)
    fault = cfg.get('fault', 'register')
    seed = cfg.get('seed', 42)
    section = cfg.get('section', '')
    workers = cfg.get('workers', 1)
    simulator = cfg.get('simulator', '')

    label = f'{bench} ({fault}'
    if section:
        label += f', {section}'
    if simulator:
        label += f', {simulator}'
    label += f', n={injections}, seed={seed})'

    print(f'── [{i+1}/{total}] {label}')

    # build args
    args = ['$0', 'run', bench, '--arch', arch, '-n', str(injections),
            '--fault', fault, '--seed', str(seed), '--workers', str(workers)]
    if simulator:
        args += ['--simulator', simulator]

    # for memory with section, write a temp fim.yaml override, then restore
    # the original afterwards so the benchmark dir is not mutated across entries
    fim_yaml_path = None
    saved_yaml = None
    if fault == 'memory' and section:
        bench_dir = '$USER_BASE/benchmarks/' + bench
        fim_yaml_path = os.path.join(bench_dir, 'fim.yaml')

        # read existing fim.yaml if present (and remember it for restore)
        existing = {}
        if os.path.exists(fim_yaml_path):
            with open(fim_yaml_path) as f:
                saved_yaml = f.read()
            existing = yaml.safe_load(saved_yaml) or {}

        # set the modern memory-section vocabulary; drop any stale keys so a
        # leftover register/range config from a prior edit cannot leak through
        existing['fault'] = 'memory'
        existing['section'] = section
        for stale in ('target_types', 'fault_target', 'memory_start',
                      'memory_end', 'target_registers'):
            existing.pop(stale, None)

        with open(fim_yaml_path, 'w') as f:
            yaml.dump(existing, f, default_flow_style=False)

    try:
        result = subprocess.run(args, cwd=os.getcwd())
    finally:
        # restore the benchmark's original fim.yaml
        if fim_yaml_path is not None:
            if saved_yaml is not None:
                with open(fim_yaml_path, 'w') as f:
                    f.write(saved_yaml)
            elif os.path.exists(fim_yaml_path):
                os.remove(fim_yaml_path)

    # find latest result for this benchmark
    import glob
    results = sorted(glob.glob(f'$USER_BASE/results/{bench}_{arch}_*'))
    summary = ''
    if results:
        latest = results[-1]
        csv_path = os.path.join(latest, 'injections.csv')
        if os.path.exists(csv_path):
            with open(csv_path) as cf:
                lines = cf.readlines()[1:]  # skip header
                outcomes = {}
                for line in lines:
                    parts = line.strip().split(',')
                    if len(parts) > 8:
                        o = parts[8]
                        outcomes[o] = outcomes.get(o, 0) + 1
                summary = ', '.join(f'{k.upper()}: {v}' for k, v in sorted(outcomes.items()))

    status_icon = '✓' if result.returncode == 0 else '✗'
    print(f'  {status_icon} {summary or "done"}')

    # notify via marker (shell handles it after)
    n_total = sum(outcomes.values()) if outcomes else 0
    if results and os.path.exists(csv_path):
        print(f'NOTIFY|{bench}|{n_total} injections|{summary}|{csv_path}')
    print()

print(f'Batch complete: {total} campaigns')
" 2>&1 | tee /tmp/fim_batch_$$.log | grep -v "^NOTIFY|"

    # send notifications for each completed campaign
    grep "^NOTIFY|" /tmp/fim_batch_$$.log 2>/dev/null | while IFS='|' read -r _ bench total summary csv_path; do
        _notify_message "✓ $bench - $total
$summary"
        _notify_file "$csv_path" "$bench ($total)"
    done
    rm -f /tmp/fim_batch_$$.log
    ;;

# ── Build ─────────────────────────────────────────────────────────
build)
    BENCH="${1:?Usage: fim-run build <benchmark> [--arch riscv64] [--target qemu-bare|gem5-se] [--simulator qemu|gem5]}"
    shift
    ARCH="riscv64"
    BUILD_TARGET=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --arch) ARCH="$2"; shift 2 ;;
            --target) BUILD_TARGET="$2"; shift 2 ;;
            --simulator)
                # --simulator gem5 maps to --target gem5-se automatically; qemu maps to qemu-bare.
                # Explicit --target takes precedence.
                if [ -z "$BUILD_TARGET" ]; then
                    if [ "$2" = "gem5" ]; then BUILD_TARGET="gem5-se"; else BUILD_TARGET="qemu-bare"; fi
                fi
                shift 2 ;;
            *) shift ;;
        esac
    done
    # Default target if neither flag was passed = legacy qemu-bare
    [ -z "$BUILD_TARGET" ] && BUILD_TARGET="qemu-bare"
    BENCH_DIR="$USER_BASE/benchmarks/$BENCH"
    if [ ! -d "$BENCH_DIR" ]; then
        echo "Error: benchmark '$BENCH' not found"
        echo "Available: $(ls "$USER_BASE/benchmarks/" 2>/dev/null | tr '\n' ' ')"
        exit 1
    fi
    bash "$FIM_ROOT/sdk/build.sh" "$BENCH_DIR" --arch "$ARCH" --target "$BUILD_TARGET"
    ;;

# ── Golden run ────────────────────────────────────────────────────
golden)
    BENCH="${1:?Usage: fim-run golden <benchmark> [--arch riscv64] [--simulator qemu|gem5]}"
    shift
    ARCH="riscv64"
    GOLDEN_SIMULATOR=""
    GOLDEN_GEM5_BINARY_OVERRIDE=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --arch) ARCH="$2"; shift 2 ;;
            --simulator) GOLDEN_SIMULATOR="$2"; shift 2 ;;
            --gem5-binary) GOLDEN_GEM5_BINARY_OVERRIDE="$2"; shift 2 ;;
            *) shift ;;
        esac
    done
    BENCH_DIR="$USER_BASE/benchmarks/$BENCH"
    # phase-restore: gem5 golden needs the SE-mode ELF; QEMU golden uses
    # the bare-metal ELF. Pick the right one per backend.
    if [ "$GOLDEN_SIMULATOR" = "gem5" ]; then
        ELF="$BENCH_DIR/build/${BENCH}_${ARCH}_gem5.elf"
    else
        ELF="$BENCH_DIR/build/${BENCH}_${ARCH}.elf"
    fi
    # phase-0.12: namespace by simulator so QEMU and gem5 goldens
    # don't clobber each other. Default suffix is "qemu" when the
    # flag is omitted (legacy QEMU behaviour).
    GOLDEN_SIM_SUFFIX="${GOLDEN_SIMULATOR:-qemu}"
    GOLDEN_DIR="$USER_BASE/golden/${BENCH}_${ARCH}_${GOLDEN_SIM_SUFFIX}"

    if [ ! -f "$ELF" ]; then
        echo "ELF not found, building first..."
        bash "$FIM_ROOT/sdk/build.sh" "$BENCH_DIR" --arch "$ARCH"
    fi

    # Read timeout from fim.yaml if it exists, default 120s
    TIMEOUT=120
    if [ -f "$BENCH_DIR/fim.yaml" ]; then
        FIM_TIMEOUT=$($FIM_ROOT/.venv/bin/python3 -c "import yaml; print(yaml.safe_load(open('$BENCH_DIR/fim.yaml')).get('timeout', 120))" 2>/dev/null)
        [ -n "$FIM_TIMEOUT" ] && TIMEOUT=$FIM_TIMEOUT
    fi

    GOLDEN_CMD="$FIM_ROOT/.venv/bin/python3 -m fim.scripts.run_golden"
    # phase-0.12: pass the suffixed name so run_golden creates the
    # backend-namespaced dir (golden/${BENCH}_${ARCH}_${SIM}/).
    GOLDEN_CMD="$GOLDEN_CMD ${BENCH}_${ARCH}_${GOLDEN_SIM_SUFFIX} --elf $ELF --timeout $TIMEOUT"
    GOLDEN_CMD="$GOLDEN_CMD --output-dir $(dirname $GOLDEN_DIR)"
    # Only pass checkpoints if explicitly set in fim.yaml
    if [ -f "$BENCH_DIR/fim.yaml" ]; then
        CHECKPOINT=$($FIM_ROOT/.venv/bin/python3 -c "
import yaml
cfg = yaml.safe_load(open('$BENCH_DIR/fim.yaml'))
locs = cfg.get('checkpoint_locations', [])
if locs:
    print(','.join(locs))
" 2>/dev/null)
        for chk in $(echo "$CHECKPOINT" | tr ',' ' '); do
            [ -n "$chk" ] && GOLDEN_CMD="$GOLDEN_CMD --checkpoint $chk"
        done
    fi
    [ -f "$BENCH_DIR/fim.yaml" ] && GOLDEN_CMD="$GOLDEN_CMD --config $BENCH_DIR/fim.yaml"

    # phase-restore: gem5 backend dispatch. Without --backend gem5
    # run_golden.py defaults to QEMU and runs the gem5-SE ELF on
    # bare-metal QEMU, producing 0 instructions + no checkpoint.
    GEM5_GOLDEN_ENV=""
    if [ "$GOLDEN_SIMULATOR" = "gem5" ]; then
        # Phase-6 - --gem5-binary CLI override (used to swap in the
        # MESI_Two_Level Ruby build). When omitted, falls through to
        # the env or default.
        if [ -n "$GOLDEN_GEM5_BINARY_OVERRIDE" ]; then
            FIM_GEM5_BINARY="$GOLDEN_GEM5_BINARY_OVERRIDE"
        fi
        : "${FIM_GEM5_BINARY:=~/nv-gem5/build/RISCV/gem5.opt}"
        # gem5 was built inside the container against libpython3.10;
        # FIM_GEM5_IMAGE switches GEM5Controller to docker_hostbin
        # mode which bind-mounts the host gem5 dir into the container
        # so libpython resolves at runtime.
        : "${FIM_GEM5_IMAGE:=ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0}"
        : "${FIM_GEM5_LD_PATH:=~/nv-gem5/ext/dramsim3/DRAMsim3}"
        GEM5_GOLDEN_ENV="FIM_GEM5_BINARY=$FIM_GEM5_BINARY FIM_GEM5_IMAGE=$FIM_GEM5_IMAGE FIM_GEM5_LD_PATH=$FIM_GEM5_LD_PATH"
        GOLDEN_CMD="$GOLDEN_CMD --backend gem5"
        GOLDEN_CMD="$GOLDEN_CMD --gem5-binary $FIM_GEM5_BINARY"
        GOLDEN_CMD="$GOLDEN_CMD --gem5-config $FIM_ROOT/fim-gem5-integration/configs/fim_golden.py"
    fi

    cd "$FIM_ROOT"
    eval "env $GEM5_GOLDEN_ENV $GOLDEN_CMD"
    ;;

# ── Campaign ──────────────────────────────────────────────────────
campaign)
    BENCH="${1:?Usage: fim-run campaign <benchmark> [--arch riscv64] [-n 20] [--fault register] [--workers 1] [--simulator qemu|gem5]}"
    shift
    ARCH="riscv64"
    INJECTIONS=20
    FAULT_TYPE="register"
    WORKERS=1
    SEED=42
    SIMULATOR=""            # empty → legacy QEMU default; "gem5" → gem5 backend
    MEM_BACKEND=""          # empty → gem5_builtin DDR3; dramsim3 / nvmain valid for --simulator gem5
    DRAMSIM3_INI=""
    NVMAIN_CONFIG=""
    BOARD_SPEC=""
    MCPAT_TEMPLATE=""
    CPU_MODEL=""
    # Phase-13b: cache ECC opt-in CLI flags. Empty = use fim.yaml.
    CACHE_ECC=""
    CACHE_ECC_SCOPE=""
    MULTI_BIT_COUNT=""
    # Phase-13c: check-bit fault opt-in (ecc_parity_* targets).
    CHECK_BIT_FAULT=""
    # Phase-13e: per-level ECC policy (parity | secded | none).
    ECC_POLICY_L1D=""
    ECC_POLICY_L1I=""
    ECC_POLICY_L2=""
    # Phase-6: override gem5 binary path (e.g. point at the Ruby build
    # build/RISCV_MESI_Two_Level/gem5.opt). Empty = use server default.
    GEM5_BINARY_OVERRIDE=""
    # Phase-6: campaign label tags the campaign_id (used by phase-6
    # paired Ruby vs classic register-fault runs to land results in
    # <bench>_ruby_<ts>/ vs <bench>_classic_<ts>/).
    CAMPAIGN_LABEL=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --arch) ARCH="$2"; shift 2 ;;
            -n|--injections) INJECTIONS="$2"; shift 2 ;;
            --fault) FAULT_TYPE="$2"; shift 2 ;;
            --workers) WORKERS="$2"; shift 2 ;;
            --seed) SEED="$2"; shift 2 ;;
            --simulator) SIMULATOR="$2"; shift 2 ;;
            --gem5-binary) GEM5_BINARY_OVERRIDE="$2"; shift 2 ;;
            --label) CAMPAIGN_LABEL="$2"; shift 2 ;;
            --mem-backend) MEM_BACKEND="$2"; shift 2 ;;
            --cache-ecc) CACHE_ECC="true"; shift ;;
            --no-cache-ecc) CACHE_ECC="false"; shift ;;
            --cache-ecc-scope) CACHE_ECC_SCOPE="$2"; shift 2 ;;
            --multi-bit-count) MULTI_BIT_COUNT="$2"; shift 2 ;;
            --check-bit-fault) CHECK_BIT_FAULT="true"; shift ;;
            --cache-ecc-policy-l1d) ECC_POLICY_L1D="$2"; shift 2 ;;
            --cache-ecc-policy-l1i) ECC_POLICY_L1I="$2"; shift 2 ;;
            --cache-ecc-policy-l2) ECC_POLICY_L2="$2"; shift 2 ;;
            --dramsim3-ini)
                DRAMSIM3_INI="$2"
                # Resolve relative paths against FIM_ROOT so DRAMsim3 (which
                # opens the file from its own CWD inside gem5) can find it.
                case "$DRAMSIM3_INI" in
                    /*) ;;
                    *) DRAMSIM3_INI="$FIM_ROOT/$DRAMSIM3_INI" ;;
                esac
                shift 2 ;;
            --nvmain-config)
                NVMAIN_CONFIG="$2"
                # Same FIM_ROOT-relative resolution as --dramsim3-ini so
                # NVMain (which opens the config from gem5's CWD inside
                # the container) can find it.
                case "$NVMAIN_CONFIG" in
                    /*) ;;
                    *) NVMAIN_CONFIG="$FIM_ROOT/$NVMAIN_CONFIG" ;;
                esac
                shift 2 ;;
            --board) BOARD_SPEC="$2"; shift 2 ;;
            --cpu-model) CPU_MODEL="$2"; shift 2 ;;
            --mcpat-template)
                MCPAT_TEMPLATE="$2"
                # Same FIM_ROOT-relative resolution as DRAMSIM3_INI so the
                # gem5_to_mcpat translator can open the template from CWD.
                case "$MCPAT_TEMPLATE" in
                    /*) ;;
                    *) MCPAT_TEMPLATE="$FIM_ROOT/$MCPAT_TEMPLATE" ;;
                esac
                shift 2 ;;
            *) shift ;;
        esac
    done

    # Enforce worker limit
    if [ "$WORKERS" -gt "$MAX_WORKERS" ]; then
        echo "Warning: capping workers to your limit ($MAX_WORKERS)"
        WORKERS=$MAX_WORKERS
    fi

    BENCH_DIR="$USER_BASE/benchmarks/$BENCH"
    # When the gem5 backend is selected, point at the SE-mode-built ELF
    # (suffix _gem5, no bare-metal startup). Falls back gracefully to the
    # legacy ELF if the gem5 variant doesn't exist yet - caller gets a
    # clear "ELF not found" pointing at the right path.
    if [ "$SIMULATOR" = "gem5" ]; then
        ELF="$BENCH_DIR/build/${BENCH}_${ARCH}_gem5.elf"
    else
        ELF="$BENCH_DIR/build/${BENCH}_${ARCH}.elf"
    fi
    # phase-0.12: namespace by simulator (default "qemu" preserves
    # legacy path semantics for invocations without --simulator).
    GOLDEN_SIM_SUFFIX="${SIMULATOR:-qemu}"
    GOLDEN="$USER_BASE/golden/${BENCH}_${ARCH}_${GOLDEN_SIM_SUFFIX}"

    # Read timeout and injection_mode from fim.yaml
    TIMEOUT=120
    INJECTION_MODE=icount
    if [ -f "$BENCH_DIR/fim.yaml" ]; then
        FIM_TIMEOUT=$($FIM_ROOT/.venv/bin/python3 -c "import yaml; print(yaml.safe_load(open('$BENCH_DIR/fim.yaml')).get('timeout', 120))" 2>/dev/null)
        [ -n "$FIM_TIMEOUT" ] && TIMEOUT=$FIM_TIMEOUT
        FIM_MODE=$($FIM_ROOT/.venv/bin/python3 -c "import yaml; print(yaml.safe_load(open('$BENCH_DIR/fim.yaml')).get('injection_mode', 'icount'))" 2>/dev/null)
        [ -n "$FIM_MODE" ] && INJECTION_MODE=$FIM_MODE
    fi

    if [ ! -f "$ELF" ]; then
        echo "Error: ELF not found. Run: fim-run build $BENCH --arch $ARCH"
        exit 1
    fi
    if [ ! -f "$GOLDEN/trace.json" ]; then
        echo "Error: golden data not found. Run: fim-run golden $BENCH --arch $ARCH"
        exit 1
    fi

    # Auto-calculate timeout from golden execution time
    # Default multiplier: 2x golden time, configurable via fim.yaml timeout_multiplier
    TIMEOUT_MULT=2
    if [ -f "$BENCH_DIR/fim.yaml" ]; then
        FIM_MULT=$($FIM_ROOT/.venv/bin/python3 -c "import yaml; print(yaml.safe_load(open('$BENCH_DIR/fim.yaml')).get('timeout_multiplier', 2))" 2>/dev/null)
        [ -n "$FIM_MULT" ] && TIMEOUT_MULT=$FIM_MULT
    fi

    # Read golden execution time from trace.json, compute timeout
    GOLDEN_TIME=$($FIM_ROOT/.venv/bin/python3 -c "
import json
trace = json.load(open('$GOLDEN/trace.json'))
t = trace.get('golden_execution_time')
if t and t > 0:
    print(int(t * $TIMEOUT_MULT))
else:
    print($TIMEOUT)  # fallback to fim.yaml or default
" 2>/dev/null)
    [ -n "$GOLDEN_TIME" ] && [ "$GOLDEN_TIME" -gt 0 ] 2>/dev/null && TIMEOUT=$GOLDEN_TIME

    # Generate campaign config
    cd "$FIM_ROOT"
    CONFIG=$(.venv/bin/python3 -c "
import yaml, tempfile, os, json

config = {
    'benchmark': '${BENCH}_${ARCH}',
    'elf_path': '$ELF',
    'seed': $SEED,
    'num_injections': $INJECTIONS,
    'num_workers': $WORKERS,
    'fault_model': 'single_bit_flip',
    'target_types': ['$FAULT_TYPE'],
    'injection_mode': '$INJECTION_MODE',
    'checkpoint_locations': ['main'],
    'gdb_port': 1234,
    'qmp_port': 4444,
    'timeout': $TIMEOUT,
    'output_dir': '$USER_BASE/results',
    'golden_dir': '$GOLDEN',
}

# phase-0.12 unblock: prefer toolchains.remote.json on Linux servers.
# Mirrors the host-aware loader in fim/server/fim_server.py so QEMU
# legacy campaigns on the deployed server don't accidentally read
# the Mac/Homebrew toolchains.json that ships in the repo.
import sys as _sys, os as _os
_tc_default = '$FIM_ROOT/fim/configs/toolchains.json'
_tc_remote = '$FIM_ROOT/fim/configs/toolchains.remote.json'
_tc_path = _tc_remote if _sys.platform.startswith('linux') and _os.path.exists(_tc_remote) else _tc_default
tc = json.load(open(_tc_path))
arch = tc.get('$ARCH', {})
config['qemu_path'] = arch.get('qemu_path', 'qemu-system-$ARCH')
config['gdb_path'] = arch.get('gdb_path', 'gdb')
config['qemu_cpu'] = arch.get('cpu', 'rv64')
config['qemu_machine'] = arch.get('machine', 'virt')

if '$FAULT_TYPE' == 'register':
    if '$ARCH' == 'riscv64':
        config['target_registers'] = ['a0','a1','a2','a3','a4','a5','a6','a7',
            's0','s1','s2','s3','s4','s5','s6','s7','s8','s9','s10','s11',
            't0','t1','t2','t3','t4','t5','t6']
    else:
        config['target_registers'] = [f'x{i}' for i in range(16)]

fim_yaml = '$BENCH_DIR/fim.yaml'
if os.path.exists(fim_yaml):
    with open(fim_yaml) as f:
        fim_cfg = yaml.safe_load(f)
    if fim_cfg:
        if 'observable_outputs' in fim_cfg:
            config['observable_outputs'] = fim_cfg['observable_outputs']
        if 'memory_start' in fim_cfg:
            config['memory_start'] = fim_cfg['memory_start']
        if 'memory_end' in fim_cfg:
            config['memory_end'] = fim_cfg['memory_end']
        # section is sugar for a whole-section memory window; apply_defaults()
        # expands it into memory_start/memory_end. It must survive the
        # passthrough or a memory fault using section in fim.yaml loses the
        # window and validation fails with memory_start is required.
        if 'section' in fim_cfg:
            config['section'] = fim_cfg['section']
        if 'fault' in fim_cfg:
            config['fault'] = fim_cfg['fault']
        if 'target_types' in fim_cfg:
            config['target_types'] = fim_cfg['target_types']
        if 'serial_pty' in fim_cfg:
            config['serial_pty'] = fim_cfg['serial_pty']
        if 'serial_feeder_cmd' in fim_cfg:
            config['serial_feeder_cmd'] = fim_cfg['serial_feeder_cmd']
        # phase-0.95 - fim.yaml passthrough for campaign-shape knobs.
        # Each key below was previously hard-coded above (or unreachable)
        # which blocked phase-0.5b live gates A0.5.2 / .7 / .8 / .10 / .12.
        # The fim.yaml value wins over the hard-coded default when present.
        if 'target_registers' in fim_cfg:
            # A0.5.2 (x0 must be in pool), A0.5.10 (float-register pool).
            config['target_registers'] = fim_cfg['target_registers']
        if 'allow_zero_register' in fim_cfg:
            # A0.5.2 opt-in - see fim/campaigns/register_campaign.py
            config['allow_zero_register'] = fim_cfg['allow_zero_register']
        if 'fault_model' in fim_cfg:
            # A0.5.7 / A0.5.8 - stuck_at_0 / stuck_at_1 selection.
            config['fault_model'] = fim_cfg['fault_model']
        if 'injection_timeout' in fim_cfg:
            # A0.5.12 - separate per-injection wall-clock budget from the
            # golden timeout. Avoids the int(t*multiplier) truncation
            # dead-end documented in plans/phases/phase-0.5b-live-trust/HANDOFF.md.
            config['injection_timeout'] = fim_cfg['injection_timeout']
            config['timeout'] = fim_cfg['injection_timeout']
        if 'injection_window_start' in fim_cfg:
            config['injection_window_start'] = fim_cfg['injection_window_start']
        if 'injection_window_end' in fim_cfg:
            config['injection_window_end'] = fim_cfg['injection_window_end']
        if 'cpu_model' in fim_cfg:
            # phase-1.3 - tier-3 targets phys_reg/rename_map/rob/lsq
            # require DerivO3CPU; default AtomicSimpleCPU fatals at
            # FIMController construction. Per-benchmark cpu_model
            # override is the cleanest knob.
            config['cpu_model'] = fim_cfg['cpu_model']
        if 'cache_set' in fim_cfg:
            # phase-1.1 - per-set/way targeting. CacheCampaign.__init__
            # validates against the board's geometry; the gem5 controller
            # forwards as --cache-set / --cache-way to fim_inject.py.
            config['cache_set'] = fim_cfg['cache_set']
        if 'cache_way' in fim_cfg:
            config['cache_way'] = fim_cfg['cache_way']
        if 'cache_level_sweep' in fim_cfg:
            config['cache_level_sweep'] = fim_cfg['cache_level_sweep']
        if 'board_spec' in fim_cfg:
            config['board_spec'] = fim_cfg['board_spec']
        # Phase-1.4: multi-bit fault count.
        if 'multi_bit_count' in fim_cfg:
            config['multi_bit_count'] = fim_cfg['multi_bit_count']
        # Phase-4d: DRAM physics fault model + parameters.
        for k in ('dram_error_model', 'dram_multi_bit_count',
                  'dram_row_size', 'dram_ecc_enabled'):
            if k in fim_cfg:
                config[k] = fim_cfg[k]
        # Phase-13b: cache ECC shadow-map opt-in. Single-core only;
        # the validator rejects multi-core + ECC-on (see
        # fim/utils/config.py for the Alejandro audit bug #4 scope-out).
        for k in ('cache_ecc_enabled', 'cache_ecc_scope', 'num_cores',
                  'check_bit_fault',
                  'cache_ecc_policy_l1d', 'cache_ecc_policy_l1i',
                  'cache_ecc_policy_l2'):
            if k in fim_cfg:
                config[k] = fim_cfg[k]
        # Phase-0.10: fault persistence (transient vs permanent).
        if 'fault_persistence' in fim_cfg:
            config['fault_persistence'] = fim_cfg['fault_persistence']
        # Phase-0.7a.B A0.7.9: random-DRAM fallback opt-in.
        if 'memory_random_fallback' in fim_cfg:
            config['memory_random_fallback'] = fim_cfg['memory_random_fallback']
        # Phase-6 Ruby coherence: target address + symbol passthrough.
        # Either ruby_target_addr (explicit VA) or ruby_target_symbol
        # (resolved at gem5 setup via ELF nm). When both omitted, the
        # Gem5SimulatorController defaults the symbol to pingpong_var.
        if 'ruby_target_addr' in fim_cfg:
            config['ruby_target_addr'] = fim_cfg['ruby_target_addr']
        if 'ruby_target_symbol' in fim_cfg:
            config['ruby_target_symbol'] = fim_cfg['ruby_target_symbol']

# Phase-0/1/2/4 - gem5 backend dispatch keys (only emitted when CLI flag set)
# Legacy YAMLs (no --simulator flag) get no simulator_backend key →
# base_campaign.py:284 resolves to qemu unchanged.
if '$SIMULATOR':
    config['simulator_backend'] = '$SIMULATOR'
    # When gem5 is selected, set sensible server-side defaults so the
    # Gem5SimulatorController can find its config scripts and binary.
    if '$SIMULATOR' == 'gem5':
        import os as _os
        # Server-side defaults - point at the deployed gem5 build
        config.setdefault('gem5_binary', '~/nv-gem5/build/RISCV/gem5.opt')
        config.setdefault('inject_config', '$FIM_ROOT/fim-gem5-integration/configs/fim_inject.py')
        config.setdefault('golden_config', '$FIM_ROOT/fim-gem5-integration/configs/fim_golden.py')
        # Phase-6 - --gem5-binary CLI override wins, e.g. to swap in
        # the MESI_Two_Level Ruby build. Gem5SimulatorController.setup
        # detects the Ruby flavour from this path and auto-swaps
        # inject_config to fim_inject_ruby.py.
        if '$GEM5_BINARY_OVERRIDE':
            config['gem5_binary'] = '$GEM5_BINARY_OVERRIDE'
if '$MEM_BACKEND':
    config['mem_backend'] = '$MEM_BACKEND'
if '$DRAMSIM3_INI':
    config['dramsim3_ini'] = '$DRAMSIM3_INI'
if '$NVMAIN_CONFIG':
    config['nvmain_config'] = '$NVMAIN_CONFIG'
if '$MCPAT_TEMPLATE':
    config['mcpat'] = True
    config['mcpat_template'] = '$MCPAT_TEMPLATE'
    config.setdefault('mcpat_binary', '~/nv-gem5/build/mcpat/mcpat')
    config.setdefault('mcpat_translator', '$FIM_ROOT/scripts/gem5_to_mcpat.py')
if '$CPU_MODEL':
    config['cpu_model'] = '$CPU_MODEL'
if '$BOARD_SPEC':
    config['board_spec'] = '$BOARD_SPEC'
# Phase-13b: cache ECC CLI flags override fim.yaml when set.
if '$CACHE_ECC' == 'true':
    config['cache_ecc_enabled'] = True
elif '$CACHE_ECC' == 'false':
    config['cache_ecc_enabled'] = False
if '$CACHE_ECC_SCOPE':
    config['cache_ecc_scope'] = '$CACHE_ECC_SCOPE'
if '$MULTI_BIT_COUNT':
    config['multi_bit_count'] = int('$MULTI_BIT_COUNT')
# Phase-13c: check-bit fault opt-in. Also auto-enabled by fault_target
# starting with ecc_parity_ at the fim_inject.py level.
if '$CHECK_BIT_FAULT' == 'true':
    config['check_bit_fault'] = True
# Phase-13e: per-level ECC policy CLI flags.
if '$ECC_POLICY_L1D':
    config['cache_ecc_policy_l1d'] = '$ECC_POLICY_L1D'
if '$ECC_POLICY_L1I':
    config['cache_ecc_policy_l1i'] = '$ECC_POLICY_L1I'
if '$ECC_POLICY_L2':
    config['cache_ecc_policy_l2'] = '$ECC_POLICY_L2'
# Phase-6: campaign_label suffixes the campaign_id so paired
# Ruby vs classic runs end up in distinguishable result dirs.
if '$CAMPAIGN_LABEL':
    config['campaign_label'] = '$CAMPAIGN_LABEL'

tmp = tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False,
    dir='$USER_BASE', prefix='campaign_')
yaml.dump(config, tmp, default_flow_style=False)
tmp.close()
print(tmp.name)
")

    # Phase-1+ gem5 backend - set env vars when --simulator gem5 selected
    GEM5_ENV=""
    if [ "$SIMULATOR" = "gem5" ]; then
        # Phase-6 - --gem5-binary CLI override wins over env / default
        # so a single invocation can swap RISCV/gem5.opt -> RISCV_MESI_Two_Level/gem5.opt.
        if [ -n "$GEM5_BINARY_OVERRIDE" ]; then
            FIM_GEM5_BINARY="$GEM5_BINARY_OVERRIDE"
        fi
        # Server-side gem5.opt location
        : "${FIM_GEM5_BINARY:=~/nv-gem5/build/RISCV/gem5.opt}"
        # gem5.opt was built inside this container - runs against its libpython3.10.
        # Setting FIM_GEM5_IMAGE switches the controller to docker_hostbin mode
        # which bind-mounts the host gem5 dir into the container.
        : "${FIM_GEM5_IMAGE:=ghcr.io/gem5/ubuntu-22.04_all-dependencies:v23-0}"
        # DRAMsim3 shared lib path inside the container
        : "${FIM_GEM5_LD_PATH:=~/nv-gem5/ext/dramsim3/DRAMsim3}"
        GEM5_ENV="FIM_GEM5_BINARY=$FIM_GEM5_BINARY FIM_GEM5_IMAGE=$FIM_GEM5_IMAGE FIM_GEM5_LD_PATH=$FIM_GEM5_LD_PATH"
        echo "Backend: gem5 (binary=$FIM_GEM5_BINARY, image=$FIM_GEM5_IMAGE)"
    fi

    echo "Running campaign: $BENCH ($INJECTIONS injections, $FAULT_TYPE, $WORKERS workers)"
    # ── Campaign dispatch ────────────────────────────────────────────
    # Default (FIM_USE_GATEWAY unset) is the legacy direct exec -- byte
    # identical to pre-gateway behaviour, the Stage-1 rollback path.
    # When FIM_USE_GATEWAY=1 and the API socket exists, the campaign is
    # submitted to the server-side gateway, which spawns the SAME runner
    # on the SAME config. The student sees identical streamed stdout.
    # phase-A1-api-gateway, FUTURE_WORKS_ARCHITECTURE.md sec 16/17.
    FIM_SOCKET_PATH="${FIM_SOCKET_PATH:-${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/fim/api.sock}"
    if [ "${FIM_USE_GATEWAY:-0}" = "1" ] && [ -S "$FIM_SOCKET_PATH" ]; then
        if _dispatch_via_gateway "$CONFIG" "$GEM5_ENV"; then
            :
        else
            echo "Gateway dispatch failed; falling back to direct run." >&2
            env $GEM5_ENV .venv/bin/python3 fim/scripts/run_campaign.py "$CONFIG" 2>&1
        fi
    else
        env $GEM5_ENV .venv/bin/python3 fim/scripts/run_campaign.py "$CONFIG" 2>&1
    fi
    rm -f "$CONFIG"

    # Snapshot source into result for reproducibility
    RESULT_DIR=$(_get_latest_result "$BENCH" "$ARCH")
    [ -n "$RESULT_DIR" ] && _snapshot_source "$BENCH_DIR" "$RESULT_DIR"

    echo ""
    echo "Results saved to: $USER_BASE/results/"
    ;;

# ── Run (all-in-one) ─────────────────────────────────────────────
run)
    BENCH="${1:?Usage: fim-run run <benchmark> [--arch riscv64] [-n 20] [--fault register] [--workers 1]}"
    # Pass all args through
    ARGS="$@"

    # Extract arch + simulator for path construction and golden dispatch
    ARCH="riscv64"
    SIMULATOR_FOR_GOLDEN=""
    RUN_GEM5_BINARY=""
    prev=""
    for arg in "$@"; do
        if [ "$prev" = "--arch" ]; then ARCH="$arg"; fi
        if [ "$prev" = "--simulator" ]; then SIMULATOR_FOR_GOLDEN="$arg"; fi
        if [ "$prev" = "--gem5-binary" ]; then RUN_GEM5_BINARY="$arg"; fi
        prev="$arg"
    done

    BENCH_DIR="$USER_BASE/benchmarks/$BENCH"
    ELF="$BENCH_DIR/build/${BENCH}_${ARCH}.elf"
    # phase-0.12: SIMULATOR_FOR_GOLDEN was scanned out of $@ above.
    GOLDEN_SIM_SUFFIX="${SIMULATOR_FOR_GOLDEN:-qemu}"
    GOLDEN="$USER_BASE/golden/${BENCH}_${ARCH}_${GOLDEN_SIM_SUFFIX}"

    if [ ! -d "$BENCH_DIR" ]; then
        echo "Error: benchmark '$BENCH' not found"
        exit 1
    fi

    # Ensure per-user venv exists (safety net for users created before venv was added)
    if [ ! -f "$USER_BASE/.venv/bin/pip" ]; then
        echo "── Creating Python virtual environment..."
        python3 -m venv "$USER_BASE/.venv"
        "$USER_BASE/.venv/bin/pip" install --upgrade pip -q
        "$USER_BASE/.venv/bin/pip" install pybullet pyserial pyyaml numpy -q
        echo ""
    fi

    # Install Python dependencies if requirements.txt exists
    if [ -f "$BENCH_DIR/requirements.txt" ]; then
        echo "── Installing Python dependencies..."
        "$USER_BASE/.venv/bin/pip" install -q -r "$BENCH_DIR/requirements.txt"
        echo ""
    fi

    # Compute source hash for staleness detection.
    #
    # Hashes two inputs so the golden gets regenerated whenever either changes:
    #   (a) Benchmark source files - change ⇒ workload changed.
    #   (b) Framework files that decide what the golden looks like - change ⇒
    #       capture logic changed, prior golden is stale even though the
    #       benchmark source did not.
    #
    # (b) is the load-bearing addition: without it, updates to
    # fim/analysis/observable_state.py silently produce inconsistent
    # MASKED/SDC verdicts because the stored golden was captured by older
    # capture code and the comparator can't tell.
    BENCH_HASH=$(find "$BENCH_DIR" -maxdepth 2 \( -name "*.c" -o -name "*.rs" -o -name "*.h" -o -name "Cargo.toml" -o -name "fim.yaml" \) \
        -exec sha256sum {} \; 2>/dev/null | sort | sha256sum | cut -d' ' -f1)
    FW_HASH=$(sha256sum \
        "$FIM_ROOT/fim/scripts/run_golden.py" \
        "$FIM_ROOT/fim/analysis/observable_state.py" \
        "$FIM_ROOT/fim/analysis/comparator.py" \
        "$FIM_ROOT/fim/utils/elf_parser.py" \
        "$FIM_ROOT/fim-gem5-integration/simobjects-fim/fim/fim_controller.cc" \
        "$FIM_ROOT/fim-gem5-integration/configs/fim_inject.py" \
        "$FIM_ROOT/fim-gem5-integration/configs/fim_golden.py" \
        2>/dev/null | sort | sha256sum | cut -d' ' -f1)
    SOURCE_HASH="${BENCH_HASH}:${FW_HASH}"

    # Build (build.sh has its own hash check, will skip if unchanged)
    # Phase-4b: when --simulator gem5 is set, also build the SE-mode
    # variant. Without this a fresh gem5 benchmark fails at "ELF not
    # found: benchmarks/<bench>/build/<bench>_<arch>_gem5.elf".
    echo "── Building ${BENCH} for ${ARCH}..."
    bash "$FIM_ROOT/sdk/build.sh" "$BENCH_DIR" --arch "$ARCH"
    if [ "$SIMULATOR_FOR_GOLDEN" = "gem5" ]; then
        bash "$FIM_ROOT/sdk/build.sh" "$BENCH_DIR" --arch "$ARCH" --target gem5-se
    fi
    echo ""

    # Golden - rerun if missing or source changed since last golden
    GOLDEN_HASH_FILE="$GOLDEN/.source_hash"
    GOLDEN_STALE=false
    if [ ! -f "$GOLDEN/trace.json" ]; then
        GOLDEN_STALE=true
    elif [ -f "$GOLDEN_HASH_FILE" ]; then
        SAVED_HASH=$(cat "$GOLDEN_HASH_FILE" 2>/dev/null)
        if [ "$SOURCE_HASH" != "$SAVED_HASH" ]; then
            echo "── Source changed since last golden run, re-running..."
            rm -rf "$GOLDEN"
            GOLDEN_STALE=true
        fi
    else
        # Golden exists but no hash file - save current hash for future checks
        echo "$SOURCE_HASH" > "$GOLDEN_HASH_FILE"
    fi

    if [ "$GOLDEN_STALE" = true ]; then
        echo "── Running golden reference..."
        # Phase-6 - pass --gem5-binary through so the golden runs on
        # the same binary as the upcoming campaign (e.g. the Ruby
        # MESI_Two_Level build for ruby_* campaigns). Without this
        # paired Ruby vs classic campaigns would silently share a
        # classic-cache golden, breaking the comparison.
        GOLDEN_EXTRA_ARGS=()
        [ -n "$RUN_GEM5_BINARY" ] && GOLDEN_EXTRA_ARGS+=(--gem5-binary "$RUN_GEM5_BINARY")
        if [ -n "$SIMULATOR_FOR_GOLDEN" ]; then
            "$0" golden "$BENCH" --arch "$ARCH" --simulator "$SIMULATOR_FOR_GOLDEN" "${GOLDEN_EXTRA_ARGS[@]}"
        else
            "$0" golden "$BENCH" --arch "$ARCH" "${GOLDEN_EXTRA_ARGS[@]}"
        fi
        echo "$SOURCE_HASH" > "$GOLDEN_HASH_FILE"
        echo ""
    fi

    # Check for --background flag
    BACKGROUND=false
    FILTERED_ARGS=()
    for arg in $ARGS; do
        if [ "$arg" = "--background" ]; then
            BACKGROUND=true
        else
            FILTERED_ARGS+=("$arg")
        fi
    done

    # Campaign
    if [ "$BACKGROUND" = true ]; then
        JOBS_DIR="$USER_BASE/jobs"
        mkdir -p "$JOBS_DIR"
        JOB_ID=$(date +%Y%m%d_%H%M%S)
        JOB_FILE="$JOBS_DIR/$JOB_ID.job"
        JOB_LOG="$JOBS_DIR/$JOB_ID.log"

        cat > "$JOB_FILE" <<JOBEOF
benchmark=$BENCH
arch=$ARCH
injections=$(echo "${FILTERED_ARGS[*]}" | grep -oP '(?<=-n |--injections )\d+' || echo 20)
status=running
started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
JOBEOF

        echo "Campaign queued in background."
        echo "  Job ID:  $JOB_ID"
        echo "  Check:   fim-run jobs"
        echo ""

        # Run in background, notify on completion
        (
            "$0" campaign "${FILTERED_ARGS[@]}" > "$JOB_LOG" 2>&1
            EXIT_CODE=$?

            # Extract summary from log
            SUMMARY=$(grep "Outcome distribution" -A10 "$JOB_LOG" | grep -oP '(MASKED|SDC|TIMEOUT|CRASH|DETECTED)\s*:\s*\d+' | tr '\n' ', ' | sed 's/,$//')
            TOTAL=$(grep "Total injections" "$JOB_LOG" | grep -oP '\d+' | tail -1)

            # Update job status
            if [ "$EXIT_CODE" -eq 0 ]; then
                sed -i "s/status=running/status=done/" "$JOB_FILE"
            else
                sed -i "s/status=running/status=failed/" "$JOB_FILE"
            fi
            echo "finished=$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$JOB_FILE"
            echo "summary=$SUMMARY" >> "$JOB_FILE"

            # Notify
            RESULT_DIR=$(_get_latest_result "$BENCH" "$ARCH")
            _notify_message "FIM: $BENCH done ($TOTAL injections)
$SUMMARY"
            [ -n "$RESULT_DIR" ] && _notify_file "$RESULT_DIR/injections.csv" "$BENCH ($TOTAL injections)"
        ) &
        disown
    else
        echo "── Running campaign..."
        "$0" campaign $ARGS
    fi
    ;;

# ── Jobs ──────────────────────────────────────────────────────────
jobs)
    JOBS_DIR="$USER_BASE/jobs"
    if [ ! -d "$JOBS_DIR" ] || [ -z "$(ls "$JOBS_DIR"/*.job 2>/dev/null)" ]; then
        echo "No jobs."
        exit 0
    fi
    echo "Jobs for ${USERNAME}:"
    echo ""
    for jf in "$JOBS_DIR"/*.job; do
        JID=$(basename "$jf" .job)
        STATUS=$(grep "status=" "$jf" | cut -d= -f2)
        BENCH_NAME=$(grep "benchmark=" "$jf" | cut -d= -f2)
        STARTED=$(grep "started=" "$jf" | cut -d= -f2)
        SUMMARY=$(grep "summary=" "$jf" | cut -d= -f2)

        case "$STATUS" in
            running) ICON="▶" ;;
            done)    ICON="✓" ;;
            failed)  ICON="✗" ;;
            *)       ICON="?" ;;
        esac
        echo "  $ICON $JID  $BENCH_NAME  [$STATUS]  $STARTED"
        [ -n "$SUMMARY" ] && echo "    $SUMMARY"
    done
    ;;

# ── Notify setup ──────────────────────────────────────────────────
notify)
    echo "Telegram notification setup"
    echo ""
    echo "1. Open Telegram, search @BotFather"
    echo "2. Send /newbot, follow prompts, get your bot token"
    echo "3. Send a message to your bot, then visit:"
    echo "   https://api.telegram.org/bot<TOKEN>/getUpdates"
    echo "   to find your chat_id"
    echo ""
    if [ -f "$USER_BASE/.fim_notify.conf" ]; then
        echo "Current config:"
        cat "$USER_BASE/.fim_notify.conf"
        echo ""
    fi
    echo "Enter bot token (or press enter to skip):"
    read -r TOKEN
    if [ -n "$TOKEN" ]; then
        echo "Enter chat ID:"
        read -r CHAT_ID
        if [ -n "$CHAT_ID" ]; then
            cat > "$USER_BASE/.fim_notify.conf" <<NOTIFYEOF
telegram_bot_token=$TOKEN
telegram_chat_id=$CHAT_ID
NOTIFYEOF
            echo "Saved. Testing..."
            curl -s -X POST "https://api.telegram.org/bot${TOKEN}/sendMessage" \
                -d chat_id="$CHAT_ID" -d text="FIM notifications enabled ✓" > /dev/null 2>&1
            echo "Check Telegram for confirmation message."
        fi
    fi
    ;;

# ── Help ──────────────────────────────────────────────────────────
help|--help|-h|*)
    echo "FIM - Fault Injection Manager"
    echo ""
    echo "Commands:"
    echo "  fim-run list                              List your benchmarks"
    echo "  fim-run results                           List campaign results"
    echo "  fim-run cleanup                           Delete all results from server"
    echo "  fim-run jobs                              List background jobs"
    echo "  fim-run notify                            Setup Telegram notifications"
    echo "  fim-run build   <bench> [--arch riscv64]  Build a benchmark"
    echo "  fim-run golden  <bench> [--arch riscv64]  Run golden reference"
    echo "  fim-run campaign <bench> [options]         Run fault injection"
    echo "  fim-run run     <bench> [options]          Build + golden + campaign"
    echo "  fim-run batch   <campaign.yaml>            Run multiple campaigns from config"
    echo ""
    echo "Campaign options:"
    echo "  --arch ARCH       riscv64 or aarch64 (default: riscv64)"
    echo "  -n, --injections  Number of injections (default: 20)"
    echo "  --fault TYPE      register or memory (default: register)"
    echo "  --workers N       Parallel QEMU instances (default: 1, max: $MAX_WORKERS)"
    echo "  --seed N          PRNG seed (default: 42)"
    echo "  --background      Run in background (check with: fim-run jobs)"
    echo ""
    ;;
esac
