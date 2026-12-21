# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""The machines d1_board.build_d1_system builds, without gem5.

gem5_stub records every parameter the real builder sets. The references
in d1_board_machines.json were recorded the same way from two earlier
builders: the released 23.5.0 one (commit 9667222) and the pre-edit one
of the D1.1 study that produced the fs23 measurements, where MinorCPU
had the C906 timing. With HFIM_C906_PROBES set, the fs23 command lines
are also replayed against the config.ini gem5 wrote for them.
"""

import json
import os
import shlex
import sys
from pathlib import Path

import pytest

import gem5_stub as stub
from verify_c906_probe import EXIT

HERE = Path(__file__).resolve().parent
REFERENCE = json.loads((HERE / "d1_board_machines.json").read_text())
RELEASED = [run for run in REFERENCE["runs"] if run["builder"] == "23.5.0"]
FS23 = [run for run in REFERENCE["runs"] if run["builder"] == "fs23"]

NEZHA_PORT = ["--axi-divider=2"]
NEZHA_DRAM = ["--dram-bus-clock=396MHz", "--dram-ranks=2",
              "--dram-device-width=16", "--dram-tck=1263ps"]
NEZHA = (["--cpu-type=C906MinorCPU", "--cpu-clock=1008MHz"]
         + NEZHA_PORT + NEZHA_DRAM)


def fs23_replay(argv):
    """An fs23-era D1 command line, where MinorCPU (or no --cpu-type)
    selected the C906 timing at a default 1008MHz, as this builder takes
    it (docs/d1-single-run.md, Replaying earlier runs)."""
    out, typed, clocked = [], False, False
    for arg in argv:
        if arg.startswith("--cpu-type="):
            typed = True
            if arg.split("=", 1)[1].lower() in ("minorcpu", "minor"):
                arg = "--cpu-type=C906MinorCPU"
        clocked = clocked or arg.startswith("--cpu-clock=")
        out.append(arg)
    if not typed:
        out.append("--cpu-type=C906MinorCPU")
    if not clocked:
        out.append("--cpu-clock=1008MHz")
    if "--no-caches" not in out:
        out += NEZHA_PORT
    return out + NEZHA_DRAM


@pytest.fixture
def board(monkeypatch):
    monkeypatch.syspath_prepend(str(stub.CONFIGS))
    with stub.stub_gem5():
        for name in ("d1_board", "d1_run_args"):
            monkeypatch.delitem(sys.modules, name, raising=False)
        import d1_board
        yield d1_board


def record(board, argv):
    return stub.machine(stub.build(board, argv))


def profile(board, argv):
    return board.board_profile(stub.parse(board, argv))


def released(argv=()):
    return next(r["machine"] for r in RELEASED if r["argv"] == list(argv))


def fs23(argv):
    return next(r["machine"] for r in FS23 if r["argv"] == list(argv))


FS23_DEFAULT = ["--cpu-type=MinorCPU", "--cpu-clock=1008MHz"]


# These settings were absent from both earlier machines. Keep the old
# records intact and check the exact additions on the current builder.
def _error_fields(cached):
    fields = [("system.cpu", "fetch1RaiseAccessFault"),
              ("system.cpu", "executeLSQPreserveErrors"),
              ("system.cpu", "executeStopOnUnmodeledMemoryResponse"),
              ("system.cpu", "executeC906BusError")]
    if cached:
        fields.extend((
            ("system.cpu.icache", "retire_empty_ifetch_invalidation"),
            ("system.cpu.icache", "stop_on_unmodeled_response"),
            ("system.cpu.dcache", "stop_on_unmodeled_response"),
        ))
    return fields


def _historical_fields(machine, cached):
    # Project only a copy of the new observation after requiring each True.
    before = {section: params.copy() for section, params in machine.items()}
    for section, key in _error_fields(cached):
        assert before[section].pop(key) is True
    return before


def _part(section, key):
    """Which option group owns a recorded parameter: the core
    (C906MinorCPU), the CPU clock (--cpu-clock) or the memory side
    (--axi-divider and --dram-*; the L1s' downstream port included)."""
    if section == "system.cpu_clk_domain":
        return "clock"
    if (section == "system.cpu" or section.startswith("system.cpu.")) \
            and key != "mem_side":
        return "core"
    return "memory"


def _fs23_changes(part):
    changes = stub.changes(released(), fs23(FS23_DEFAULT))
    return {k: v for k, v in changes.items() if _part(*k) == part}


# --------------------------------------------- what does not change


@pytest.mark.parametrize("run", RELEASED, ids=lambda r: " ".join(r["argv"])
                         or "no options")
def test_the_released_machines_are_unchanged(board, run, capsys):
    assert record(board, run["argv"]) == run["machine"]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("cpu", ["MinorCPU", "minorcpu", "minor", "MINORCPU"])
def test_minorcpu_and_its_aliases_keep_the_generic_minorcpu(board, cpu,
                                                            capsys):
    assert record(board, ["--cpu-type=" + cpu]) == released()
    assert not profile(board, ["--cpu-type=" + cpu]).c906
    assert capsys.readouterr().out == ""


def test_the_generic_machine_has_no_c906_setting(board):
    machine = record(board, [])
    c906 = {"fetch1C906BTB", "c906_bare_dtlb", "c906_split_pairs",
            "c906_lfb", "response_from_arrival", "executeForwardToAG",
            "executeStrictCommit", "extraCommitLatExpr", "postCommitLat"}
    c906.update(key for _, key in _error_fields(True))
    assert not {k for params in machine.values() for k in params} & c906
    assert machine["system.cpu_clk_domain"]["clock"] == "ticks:1000"
    assert "system.cpu_axi" not in machine
    assert "clk_domain" not in machine["system.membus"]


# --------------------------------------------- the explicit C906 machine


@pytest.mark.parametrize("run", FS23, ids=lambda r: " ".join(r["argv"]))
def test_an_explicit_nezha_selection_is_the_fs23_machine(board, run):
    current = record(board, fs23_replay(run["argv"]))
    cached = "--no-caches" not in run["argv"]
    assert _historical_fields(current, cached) == run["machine"]


@pytest.mark.parametrize("enabled", [False, None], ids=["disabled", "unset"])
def test_empty_invalidation_requires_fetch_handling(board, monkeypatch, enabled):
    pipeline = board._c906_pipeline

    def without_handler(cpu):
        pipeline(cpu)
        if enabled is None:
            del cpu._params["fetch1RaiseAccessFault"]
        else:
            cpu.fetch1RaiseAccessFault = False

    monkeypatch.setattr(board, "_c906_pipeline", without_handler)
    current = record(board, NEZHA)
    for params in current.values():
        assert "retire_empty_ifetch_invalidation" not in params


def test_the_explicit_nezha_selection_says_it_is_calibrated(board, capsys):
    selected = profile(board, NEZHA)
    assert selected.c906 and selected.c906_lfb and selected.calibrated
    assert selected.gaps == []
    stub.build(board, NEZHA)
    assert capsys.readouterr().out == selected.describe() + "\n"


def test_c906minorcpu_alone_changes_the_core_and_l1_only(board, capsys):
    """Add the fs23 core, L1 and new error options, leaving clocks,
    port and memory settings unchanged."""
    alone = record(board, ["--cpu-type=C906MinorCPU"])
    original = _historical_fields(alone, True)
    assert stub.changes(released(), original) == _fs23_changes("core")
    assert alone["system.cpu_clk_domain"]["clock"] == "ticks:1000"
    assert "system.cpu_axi" not in alone
    assert alone["system.cpu.icache"]["mem_side"] \
        == "port:system.membus.cpu_side_ports"
    selected = profile(board, ["--cpu-type=C906MinorCPU"])
    assert [gap[0] for gap in selected.gaps] == [
        "--cpu-clock", "--axi-divider", "--dram-*"]
    assert capsys.readouterr().out == selected.describe() + "\n"


def test_each_option_group_changes_its_own_part_and_they_compose(board):
    clock = record(board, ["--cpu-clock=1008MHz"])
    assert stub.changes(released(), clock) == _fs23_changes("clock")
    memory = record(board, NEZHA_PORT + NEZHA_DRAM)
    assert stub.changes(released(), memory) == _fs23_changes("memory")
    every = (set(_fs23_changes("core")) | set(_fs23_changes("clock"))
             | set(_fs23_changes("memory")))
    assert every == set(stub.changes(released(), fs23(FS23_DEFAULT)))


@pytest.mark.parametrize("cpu", ["AtomicSimpleCPU", "TimingSimpleCPU",
                                 "O3CPU", "MinorCPU", "C906MinorCPU"])
def test_the_memory_options_mean_the_same_for_every_cpu(board, cpu):
    plain = record(board, ["--cpu-type=" + cpu])
    memory = record(board, ["--cpu-type=" + cpu] + NEZHA_PORT + NEZHA_DRAM)
    assert stub.changes(plain, memory) == _fs23_changes("memory")


def test_the_dram_options_work_without_caches(board):
    plain = record(board, ["--no-caches"])
    memory = record(board, ["--no-caches"] + NEZHA_DRAM)
    expected = {k: v for k, v in _fs23_changes("memory").items()
                if not k[0].startswith(("system.cpu", "system.axi"))
                and not (k[0] == "system" and k[1] in ("cpu_axi",
                                                       "axi_clk_domain"))}
    assert stub.changes(plain, memory) == expected


# --------------------------------------------- other boards


FORK = ["--cpu-type=C906MinorCPU", "--cpu-clock=1.2GHz", "--axi-divider=1",
        "--dram-bus-clock=333MHz", "--dram-ranks=1",
        "--dram-device-width=8", "--dram-tck=1500ps"]


def test_a_board_with_its_own_clock_and_ddr_inherits_no_nezha_value(board):
    machine = record(board, FORK)
    assert machine["system.cpu_clk_domain"]["clock"] == "ticks:833"
    assert machine["system.axi_clk_domain"]["clk_divider"] == 1
    assert machine["system.membus.clk_domain"]["clock"] == "ticks:3003"
    dram = machine["system.mem_ctrl.dram"]
    assert {k: dram[k] for k in (
        "device_bus_width", "devices_per_rank", "device_rowbuffer_size",
        "ranks_per_channel", "tCK", "tBURST", "tCL", "tRCD", "tRP", "tRTW",
        "tCS")} == {
        "device_bus_width": 8, "devices_per_rank": 2,
        "device_rowbuffer_size": "bytes:1024", "ranks_per_channel": 1,
        "tCK": "ticks:1500", "tBURST": "ticks:6000", "tCL": "ticks:16500",
        "tRCD": "ticks:16500", "tRP": "ticks:16500", "tRTW": "ticks:3000",
        "tCS": "ticks:3000"}
    nezha_only = {"ticks:992", "ticks:2525", "ticks:1263", "ticks:5052",
                  "ticks:13893", "ticks:2526", "bytes:2048"}

    def values(value):
        if isinstance(value, list):
            for item in value:
                yield from values(item)
        else:
            yield value

    found = {v for params in machine.values() for value in params.values()
             for v in values(value)}
    assert not found & nezha_only
    # The core and L1 timing are the calibrated ones all the same.
    nezha = record(board, NEZHA)
    core = [s for s in nezha if s.startswith("system.cpu.")
            and s not in ("system.cpu.icache", "system.cpu.dcache")]
    assert {s: machine[s] for s in core} == {s: nezha[s] for s in core}
    selected = profile(board, FORK)
    assert not selected.calibrated
    assert [gap[0] for gap in selected.gaps] == [
        "--cpu-clock", "--axi-divider", "--dram-bus-clock", "--dram-ranks",
        "--dram-device-width", "--dram-tck"]


def _swap(argv, old, new):
    """argv with the option old (a prefix) replaced by new (None drops)."""
    out = [a for a in argv if not a.startswith(old)]
    return out + ([new] if new else [])


PARTIAL = [
    ("1GHz default", _swap(NEZHA, "--cpu-clock", None), ["--cpu-clock"]),
    ("1.2GHz", _swap(NEZHA, "--cpu-clock", "--cpu-clock=1.2GHz"),
     ["--cpu-clock"]),
    ("1.008GHz", _swap(NEZHA, "--cpu-clock", "--cpu-clock=1.008GHz"), []),
    ("992 ticks", _swap(NEZHA, "--cpu-clock", "--cpu-clock=992t"), []),
    ("no prefetch", NEZHA + ["--no-prefetch"], ["--no-prefetch"]),
    ("64kB L1D", NEZHA + ["--l1d-size=64kB"],
     ["--l1d-size", "C906 L1D line-fill interlock"]),
    ("8-way L1D", NEZHA + ["--l1d-assoc=8"],
     ["--l1d-assoc", "C906 L1D line-fill interlock"]),
    ("32-byte lines", NEZHA + ["--cacheline-size=32"],
     ["--cacheline-size", "C906 L1D line-fill interlock"]),
    ("16kB L1I", NEZHA + ["--l1i-size=16kB"], ["--l1i-size"]),
    ("32768B L1D", NEZHA + ["--l1d-size=32768B"], []),
    ("64 TLB entries", NEZHA + ["--tlb-entries=64"], ["--tlb-entries"]),
    ("32kHz RTC", NEZHA + ["--rtc-frequency=32kHz"], ["--rtc-frequency"]),
    ("no AXI port", _swap(NEZHA, "--axi-divider", None), ["--axi-divider"]),
    ("AXI at CPU/1", _swap(NEZHA, "--axi-divider", "--axi-divider=1"),
     ["--axi-divider"]),
    ("generic DRAM", [a for a in NEZHA if a not in NEZHA_DRAM], ["--dram-*"]),
    ("tCK 1250ps", _swap(NEZHA, "--dram-tck", "--dram-tck=1250ps"),
     ["--dram-tck"]),
    ("tCK as 792MHz", _swap(NEZHA, "--dram-tck", "--dram-tck=792MHz"), []),
    ("one rank", _swap(NEZHA, "--dram-ranks", "--dram-ranks=1"),
     ["--dram-ranks"]),
    ("x8 devices", _swap(NEZHA, "--dram-device-width",
                         "--dram-device-width=8"), ["--dram-device-width"]),
    ("400MHz bus", _swap(NEZHA, "--dram-bus-clock",
                         "--dram-bus-clock=400MHz"), ["--dram-bus-clock"]),
    ("no caches", _swap(NEZHA, "--axi-divider", None) + ["--no-caches"],
     ["--no-caches", "--axi-divider"]),
]


@pytest.mark.parametrize("argv, gaps", [p[1:] for p in PARTIAL],
                         ids=[p[0] for p in PARTIAL])
def test_a_partial_profile_never_claims_the_calibration(board, argv, gaps,
                                                        capsys):
    selected = profile(board, argv)
    assert [gap[0] for gap in selected.gaps] == gaps
    assert selected.calibrated is (gaps == [])
    machine = record(board, argv)
    assert capsys.readouterr().out == selected.describe() + "\n"
    if "--no-caches" not in argv:
        lfb = "C906 L1D line-fill interlock" not in gaps
        assert selected.c906_lfb is lfb
        assert machine["system.cpu.dcache"]["c906_lfb"] is lfb
    if not gaps:
        assert machine == record(board, NEZHA)


def test_the_memory_options_on_a_generic_cpu_say_what_they_built(board,
                                                                capsys):
    argv = ["--cpu-type=MinorCPU"] + NEZHA_PORT + NEZHA_DRAM
    selected = profile(board, argv)
    assert not selected.c906 and not selected.calibrated
    assert selected.gaps == [] and selected.describe() is not None
    stub.build(board, argv)
    assert capsys.readouterr().out == selected.describe() + "\n"


# --------------------------------------------- refused before building


def _dram(**values):
    given = dict(o[2:].split("=", 1) for o in NEZHA_DRAM)
    given.update(values)
    return ["--%s=%s" % kv for kv in given.items() if kv[1] is not None]


INVALID = [
    ("unknown cpu", ["--cpu-type=C906"], "--cpu-type"),
    ("cpu clock", ["--cpu-clock=fast"], "--cpu-clock"),
    ("cpu clock without unit", ["--cpu-clock=1008"], "--cpu-clock"),
    ("CPU period exceeds MaxTick", ["--cpu-clock=18446744073709551616t"],
     "--cpu-clock"),
    ("divider 0", ["--axi-divider=0"], "--axi-divider"),
    ("divider 5", ["--axi-divider=5"], "--axi-divider"),
    ("port without caches", ["--axi-divider=2", "--no-caches"],
     "--axi-divider"),
    ("tCK alone", ["--dram-tck=1263ps"], "--dram-bus-clock"),
    ("no bus clock", _dram(**{"dram-bus-clock": None}), "--dram-bus-clock"),
    ("three ranks", _dram(**{"dram-ranks": "3"}), "--dram-ranks"),
    ("x4 devices", _dram(**{"dram-device-width": "4"}),
     "--dram-device-width"),
    ("tCK too short", _dram(**{"dram-tck": "500ps"}), "--dram-tck"),
    ("tCK too long", _dram(**{"dram-tck": "3ns"}), "--dram-tck"),
    ("non-finite tCK", _dram(**{"dram-tck": "1e309s"}), "--dram-tck"),
    ("tCK without unit", _dram(**{"dram-tck": "1263"}), "--dram-tck"),
    ("bus clock", _dram(**{"dram-bus-clock": "fast"}), "--dram-bus-clock"),
    ("bus faster than DDR", _dram(**{"dram-bus-clock": "1GHz"}),
     "--dram-bus-clock"),
    ("C906 RTC", ["--cpu-type=C906MinorCPU", "--rtc-frequency=often"],
     "--rtc-frequency"),
    ("zero RTC", ["--cpu-type=C906MinorCPU", "--rtc-frequency=0Hz"],
     "--rtc-frequency"),
    ("RTC needs a frequency", ["--cpu-type=C906MinorCPU", "--rtc-frequency=40ns"],
     "--rtc-frequency"),
    ("an L2", ["--l2-size=256kB"], "L2"),
]


@pytest.mark.parametrize("argv, option", [i[1:] for i in INVALID],
                         ids=[i[0] for i in INVALID])
def test_an_invalid_option_stops_before_any_object_exists(board, argv,
                                                          option, capsys):
    with pytest.raises(SystemExit) as stop:
        stub.build(board, argv)
    assert stop.value.code == 1
    assert stub.created == []
    assert option in capsys.readouterr().err


# --------------------------------------------- the fs23 runs themselves


def _probe_command(kind):
    root = os.environ.get("HFIM_C906_PROBES")
    if not root:
        pytest.skip("set HFIM_C906_PROBES to the paired server and RTL results")
    m5out = Path(root) / kind / "m5out"
    log = (m5out / "gem5_stdout.log").read_text().splitlines()
    line = next(l for l in log if l.startswith("command line:"))
    argv = shlex.split(line[len("command line:"):])
    script = next(i for i, a in enumerate(argv) if a.endswith(".py"))
    return argv[script + 1:], m5out / "config.ini"


def _machine_of_command(argv):
    import d1_board
    import d1_run_args

    args, _ = d1_run_args.run_parser("replay").parse_known_args(argv)
    return stub.machine(d1_board.build_d1_system(args, args.cmd))


@pytest.mark.parametrize("kind", sorted(EXIT))
def test_an_fs23_run_replays_on_this_builder(board, kind):
    """Match the historical config with exactly the new opt-ins absent.
    The original command line now builds the generic MinorCPU."""
    argv, config_ini = _probe_command(kind)
    assert "--cpu-type=MinorCPU" in argv
    replayed = _machine_of_command(fs23_replay(argv))
    expected = [(section, key, True, "missing")
                for section, key in _error_fields(True)]
    for section, key in _error_fields(True):
        assert replayed[section][key] is True
    assert sorted(stub.ini_mismatches(replayed, config_ini)) == sorted(expected)
    assert stub.ini_mismatches(_machine_of_command(argv), config_ini) != []
