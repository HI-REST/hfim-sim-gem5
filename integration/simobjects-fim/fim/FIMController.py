"""
FIMController SimObject definition for gem5.

Fault Injection Manager controller that runs inside gem5 to inject
register, cache, or memory faults at a specific committed instruction
count. Triggered via CPU probe points (ppRetiredInsts for all CPU
models).

Install into gem5 source tree: cp -r simobjects/ nv-gem5/src/fim/
"""

from m5.params import *
from m5.proxy import *
from m5.SimObject import SimObject
from m5.objects.Probe import ProbeListenerObject


class FIMController(ProbeListenerObject):
    """Master fault injection controller for gem5 SE mode simulations."""

    type = "FIMController"
    cxx_header = "fim/fim_controller.hh"
    cxx_class = "gem5::FIMController"

    # --- Required connections ---
    # manager (inherited from ProbeListenerObject) must point to the
    # CPU so probe listeners attach to the CPU's ppRetiredInsts.
    # Set in config: fault_injector.manager = system.cpu
    cpu = Param.BaseCPU("CPU to monitor and inject faults into")

    # --- Optional connections (needed for cache/memory injection) ---
    target_cache = Param.BaseCache(NULL,
        "Cache to inject into (L1D, L1I, or L2)")
    memory = Param.AbstractMemory(NULL,
        "Memory controller for memory injection")

    # --- Fault specification ---
    fault_type = Param.String("register",
        "Fault target type: register, cache, memory")
    target_name = Param.String("a0",
        "Target register name (ABI name) or cache level")
    fault_mask = Param.UInt64(0,
        "Bit mask for fault (0 = random single bit)")
    fault_model = Param.String("bit_flip",
        "Fault model: bit_flip, stuck_at_0, stuck_at_1")

    # --- Timing control ---
    inject_at_instruction = Param.UInt64(0,
        "Committed instruction count at which to inject")
    warmup_instructions = Param.UInt64(0,
        "Instructions to skip before counting (post-restore warmup)")

    # --- Computation-window probes (phase-0.7) ---
    # When non-zero, FIMController installs a RetiredInstsPC probe and
    # snapshots committedInsts at the first commit at each address. The
    # values are emitted in the injection report so the Python campaign
    # layer can bound random draws to [fim_init, fim_exit] (the actual
    # workload window, excluding loader / libc init / atexit).
    fim_init_addr = Param.Addr(0,
        "Address of fim_init symbol; 0 disables the probe")
    fim_exit_addr = Param.Addr(0,
        "Address of fim_exit symbol; 0 disables the probe")

    # --- DRAM fault parameters ---
    dram_error_model = Param.String("none",
        "DRAM error model: none, single_bit, multi_bit, row, retention")
    dram_multi_bit_count = Param.Int(2,
        "Number of bits to flip for multi_bit model (MBU)")
    dram_row_size = Param.Int(8192,
        "Row size in bytes for row hammer model")
    dram_ecc_enabled = Param.Bool(False,
        "Enable ECC simulation (SECDED: corrects 1-bit, detects 2-bit)")

    # --- Fault persistence ---
    fault_persistence = Param.String("transient",
        "Fault persistence: transient (one-shot) or permanent (reapplied every cycle)")

    # --- Control ---
    enabled = Param.Bool(True, "Enable fault injection")
    output_file = Param.String("",
        "Path for JSON injection report (empty = no report)")

    # --- Post-execution state dump ---
    state_dump_file = Param.String("",
        "Path for JSON state dump at exit (registers, memory, cache)")
    observable_addrs = VectorParam.UInt64([],
        "Memory addresses to dump (observable variables)")
    observable_sizes = VectorParam.UInt64([],
        "Sizes in bytes for each observable address")
    observable_names = VectorParam.String([],
        "Names for each observable variable (for JSON keys)")
    dump_registers = Param.Bool(True,
        "Include all integer+float registers in state dump")
    dump_cache_dirty = Param.Bool(False,
        "Include dirty cache lines in state dump (large output)")
