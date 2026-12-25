# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""
FIMController SimObject definition for gem5.

Fault Injection Manager controller that runs inside gem5 to inject
register, cache, or memory faults at a specific committed instruction
count. Triggered via CPU probe points (ppRetiredInsts for all CPU
models).

Built into gem5 as an EXTRAS directory (see integration/BUILD.md).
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
    # The CPU's data cache, full system: a state dump reads an observable
    # variable from its valid lines, as a load would (a functional read of
    # a clean line returns memory's copy, which hides an upset in it).
    observe_cache = Param.BaseCache(NULL,
        "Data cache whose valid lines a state dump reads observables from")
    # Explicit set/way targeting for cache injection. -1 keeps the random valid-block draw.
    cache_set = Param.Int(-1,
        "Cache set index to inject into (-1 = random valid block)")
    cache_way = Param.Int(-1,
        "Cache way index to inject into (-1 = random valid block)")
    # Pick the line by the physical address it
    # holds, and the byte inside it, instead of set/way or a random draw.
    cache_addr = Param.Addr(0,
        "Physical address whose cache line to inject into (0 = unused)")
    cache_byte = Param.Int(-1,
        "Byte offset inside the line to flip (-1 = random)")
    # A fault conditioned on a line that holds data: with no set/way/addr,
    # the line is valid line number cache_valid_pick modulo the number of
    # valid lines at the injection, so the campaign seed draws it.
    cache_valid_pick = Param.Int(-1,
        "Pick among the valid lines, modulo their count (-1 = random)")
    memory = Param.AbstractMemory(NULL,
        "Memory controller for memory injection")
    # Ruby coherence: when set, ruby_{mshr,tbe,directory,
    # message_buffer} target_types enumerate this RubySystem's
    # registered controllers and call functionalRead/functionalWrite
    # to bit-flip the address-keyed in-flight state (TBE m_DataBlk
    # for tbe/mshr, MessageBuffer payloads for message_buffer).
    ruby_system = Param.RubySystem(NULL,
        "RubySystem to inject coherence-subsystem faults into "
        "(needs gem5.opt built with --protocol=MESI_Two_Level)")
    # Address the Ruby injection should target. Defaults to 0,
    # which the C++ side falls back to "first registered controller +
    # walk its functionalWriteBuffers without a specific addr". When
    # non-zero, FIMController bit-flips at this exact address - usually
    # the shared variable coherence_pingpong uses.
    ruby_target_addr = Param.Addr(0,
        "Address whose TBE/MessageBuffer state to flip")

    # --- Fault specification ---
    fault_type = Param.String("register",
        "Fault target type: register, cache, memory")
    target_name = Param.String("a0",
        "Target register name (ABI name) or cache level")
    fault_mask = Param.UInt64(0,
        "Bit mask for fault (0 = random single bit, drawn from a stream "
        "seeded with inject_at_instruction)")
    fault_size = Param.Int(0,
        "Bytes a memory fault reads and writes (1, 2, 4 or 8), the width "
        "fault_mask lies in. 0 keeps the legacy widths: 8 bytes at the "
        "target, 1 byte with the random-DRAM fallback")
    fault_model = Param.String("bit_flip",
        "Fault model: bit_flip, stuck_at_0, stuck_at_1")

    # --- Timing control ---
    inject_at_instruction = Param.UInt64(0,
        "Committed instruction count at which to inject")
    warmup_instructions = Param.UInt64(0,
        "Instructions to skip before counting (post-restore warmup)")

    # --- Computation-window probes ---
    # When non-zero, FIMController installs a RetiredInstsPC probe and
    # snapshots committedInsts at the first commit at each address. The
    # values are emitted in the injection report so the Python campaign
    # layer can bound random draws to [fim_init, fim_exit] (the actual
    # workload window, excluding loader / libc init / atexit).
    fim_init_addr = Param.Addr(0,
        "Address of fim_init symbol; 0 disables the probe")
    fim_exit_addr = Param.Addr(0,
        "Address of fim_exit symbol; 0 disables the probe")

    # --- Run control on committed PCs (full-system bare-metal images) ---
    # exit_at_pc: the first commit of this PC ends the simulate() call
    # with cause "fim_exit_at_pc" (the config script checkpoints there).
    # poke_*: every commit of poke_pcs[i] writes poke_values[i] (little
    # endian, poke_sizes[i] bytes) at the PHYSICAL address poke_addrs[i]
    # through the CPU's functional port, so the caches stay coherent. A loop counter set
    # this way makes a long loop report after every iteration.
    exit_at_pc = Param.Addr(0,
        "Stop simulate() at the first commit of this PC; 0 disables")
    # window_open_at_start: the run restores a checkpoint taken at the
    # first commit of fim_init (the D1 single-run images), so the window
    # opens at instruction 0 of this run: fim_init's first instruction
    # committed before the checkpoint and never commits again.
    window_open_at_start = Param.Bool(False,
        "Record fim_init_icount = 0 (the run starts inside the window)")
    poke_pcs = VectorParam.Addr([], "PCs whose commit triggers a poke")
    poke_addrs = VectorParam.Addr([], "Addresses written by each poke")
    poke_values = VectorParam.UInt64([], "Values written by each poke")
    poke_sizes = VectorParam.UInt8([], "Bytes written by each poke (1-8)")

    # --- DRAM fault parameters ---
    dram_error_model = Param.String("none",
        "DRAM error model: none, single_bit, multi_bit, row, retention")
    dram_multi_bit_count = Param.Int(2,
        "Number of bits to flip for multi_bit model (MBU)")
    dram_row_size = Param.Int(8192,
        "Row size in bytes for row hammer model")
    dram_ecc_enabled = Param.Bool(False,
        "Enable ECC simulation (SECDED per 64-bit word: 1 flipped bit is "
        "corrected, 2 are detected and 3 or more are silent; detected and "
        "silent words are written wrong)")
    dram_seed = Param.UInt64(0,
        "Seed of the DRAM injector's draws (address, bits); the campaign "
        "derives it per injection. 0 = seed from inject_at_instruction")

    # --- Cache ECC ---
    # Mirrors the DRAM ECC oracle onto the cache injection path. Default
    # off keeps cache campaigns without ECC unchanged; opt-in produces a
    # measurable SDC delta on cache_l1d/l1i/l2 targets that real silicon
    # would have caught with SECDED on L2 (parity on L1).
    cache_ecc_enabled = Param.Bool(False,
        "Enable cache ECC simulation (SECDED on data bytes)")
    cache_ecc_scope = Param.String("data",
        "Cache ECC scope: data | tag | both "
        "(only 'data' is wired today; tag/both are reserved)")
    # Inject into the ECC check-bit array instead of the
    # data array. Produces false-correct / false-DUE outcomes when ECC
    # is enabled, no-op otherwise.
    check_bit_fault = Param.Bool(False,
        "Inject into ECC check bits")
    # Per-level ECC policy. Empty string = inherit the global
    # cache_ecc_enabled. Python resolves the
    # per-level value before passing here based on the wired cache.
    cache_ecc_policy = Param.String("",
        "Per-level ECC policy: parity | secded | none | '' "
        "(empty = inherit cache_ecc_enabled)")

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
