# SPDX-License-Identifier: MIT

"""Board and process checks with the normal recording stub and no simulator."""

import importlib
import subprocess
import sys
import types
from pathlib import Path

import gem5_stub as stub
import pytest

STUDY = [
    "--cpu-type=C906MinorCPU", "--cpu-clock=1008MHz",
    "--axi-divider=2", "--dram-bus-clock=396MHz", "--dram-ranks=2",
    "--dram-device-width=16", "--dram-tck=1263ps", "--stop-at-fim-exit",
]
REASONS = (
    "FIM_SIMULATOR_STOP_V1 unmodeled_data_response",
    "FIM_SIMULATOR_STOP_V1 unmodeled_store_response",
    "FIM_SIMULATOR_STOP_V1 unmodeled_cache_response",
)


def test_study_selects_terminal_response_handling(monkeypatch):
    monkeypatch.syspath_prepend(str(stub.CONFIGS))
    with stub.stub_gem5():
        for name in ("d1_board", "d1_run_args"):
            monkeypatch.delitem(sys.modules, name, raising=False)
        from d1_run_args import run_parser

        parser = run_parser("record study selection")
        for model in ("C906MinorCPU", "MinorCPU"):
            options = [f"--cpu-type={model}", *STUDY[1:]]
            args = parser.parse_args(["--cmd=unused.elf", *options])
            assert args.stop_at_fim_exit
            import d1_board

            system = d1_board.build_d1_system(args, args.cmd)
            on = model == "C906MinorCPU"
            assert system.cpu._params.get(
                "executeStopOnUnmodeledMemoryResponse", False) is on
            # The modelled bus error and the stop for what is left of
            # it come with the same core.
            assert system.cpu._params.get(
                "executeC906BusError", False) is on
            for cache in (system.cpu.icache, system.cpu.dcache):
                assert cache._params.get("stop_on_unmodeled_response",
                                         False) is on
            assert system.cpu.icache._params.get(
                "retire_empty_ifetch_invalidation", False) is on
            assert "retire_empty_ifetch_invalidation" not in                 system.cpu.dcache._params


def wrapper_child(out, reason, event_code, wrapper):
    """Pass one recorded event through the actual Python wrapper."""
    sys.path.insert(0, str(stub.CONFIGS))
    with stub.stub_gem5(out):
        import d1_board

        d1_board.elf_symbols = lambda _path: {}
        d1_board.terminal_path = lambda: str(out / "terminal")
        assert d1_board.single_run_cause(reason) == reason or             reason == "fim_exit_at_pc"
        m5 = sys.modules["m5"]
        m5.disableAllListeners = lambda: None
        m5.instantiate = lambda *_args: None

        def next_event(_step):
            assert not (out / "terminal").exists()
            (out / "terminal").write_bytes(b"partial output\n")
            if reason in REASONS and event_code == 86:
                print(reason, file=sys.stderr, flush=True)
            return types.SimpleNamespace(getCause=lambda: reason,
                                         getCode=lambda: event_code)

        m5.simulate = next_event
        m5.stats = types.SimpleNamespace(
            dump=lambda: (out / "stats.txt").write_text("stats\n"))
        sys.modules["_m5"] = types.ModuleType("_m5")
        core = types.ModuleType("_m5.core")

        def cleanup():
            assert (out / "uart.txt").read_bytes() == b"partial output\n"
            assert (out / "simout").read_bytes() == b"partial output\n"
            assert (out / "stats.txt").read_text() == "stats\n"
            (out / "cleanup").touch()

        core.doExitCleanup = cleanup
        sys.modules["_m5"].core = core
        sys.modules["_m5.core"] = core
        sys.argv = [f"{wrapper}.py", "--cmd=unused.elf",
                    "--fim-exit-addr=0x1000", *STUDY]
        if wrapper == "fim_inject_d1":
            # The imported controller and the event source are recorders.
            sys.argv.extend(("--fault-type=register", "--fault-target=unused"))
        script = importlib.import_module(wrapper)

        # No gem5 process or guest is launched. The outer Python interpreter
        # can observe the real wrapper's SystemExit and its artifact writes.
        orig = d1_board.build_d1_system

        def build(args, elf):
            system = orig(args, elf)
            system.cpu.totalInsts = lambda: 5
            return system

        script.build_d1_system = build
        script.main()


def drain_child(out, reason, event_code):
    """Stage 1 of the golden: the checkpoint symbol commits, then the drain
    before the checkpoint meets the recorded events."""
    sys.path.insert(0, str(stub.CONFIGS))
    with stub.stub_gem5(out):
        import d1_board

        d1_board.elf_symbols = lambda _path: {"fim_init": 0x1000}
        d1_board.terminal_path = lambda: str(out / "terminal")
        m5 = sys.modules["m5"]
        m5.disableAllListeners = lambda: None
        m5.instantiate = lambda *_args: None

        def event(cause, code=0):
            return types.SimpleNamespace(getCause=lambda: cause,
                                         getCode=lambda: code)

        # The run to the symbol, then what the drain simulates.
        events = [event("fim_exit_at_pc"), event("an unrelated exit")]
        if reason in REASONS:
            events.append(event(reason, event_code))
        events.append(event("Finished drain"))

        def next_event(*_step):
            found = events.pop(0)
            if found.getCause() in REASONS and found.getCode() == 86:
                print(found.getCause(), file=sys.stderr, flush=True)
            return found

        m5.simulate = next_event
        m5.stats = types.SimpleNamespace(
            dump=lambda: (out / "stats.txt").write_text("stats\n"))

        def checkpoint(_dir):
            assert manager.isDrained() and not events
            (out / "checkpointed").touch()
            raise SystemExit(0)      # stage 2 is another process

        m5.checkpoint = checkpoint

        class Manager:
            tries = 0

            def isDrained(self):
                return self.tries > 1

            def tryDrain(self):
                # Objects still busy on the first try, done on the second.
                self.tries += 1
                assert self.tries == 1 or not events
                return self.tries > 1

        manager = Manager()
        sys.modules["_m5"] = types.ModuleType("_m5")
        core = types.ModuleType("_m5.core")
        core.doExitCleanup = lambda: (out / "cleanup").touch()
        drain = types.ModuleType("_m5.drain")
        drain.DrainManager = types.SimpleNamespace(instance=lambda: manager)
        sys.modules["_m5"].core, sys.modules["_m5.core"] = core, core
        sys.modules["_m5"].drain, sys.modules["_m5.drain"] = drain, drain
        sys.argv = ["fim_golden_d1.py", "--cmd=unused.elf", *STUDY[:-1],
                    "--checkpoint-dir", str(out / "cpt"),
                    "--checkpoint-symbol", "fim_init"]
        script = importlib.import_module("fim_golden_d1")
        orig = d1_board.build_d1_system

        def build(args, elf):
            system = orig(args, elf)
            system.cpu.totalInsts = lambda: 5
            return system

        script.build_d1_system = build
        script.main()


def start_child(out, reason, event_code, wrapper):
    return subprocess.run(
        [sys.executable, "-B", __file__, str(out), reason, str(event_code),
         wrapper],
        capture_output=True, text=True, timeout=15, check=False,
    )


@pytest.mark.parametrize("wrapper", ["fim_golden_d1", "fim_inject_d1"])
def test_wrappers_finish_artifacts_before_terminal_exit(tmp_path, wrapper):
    for index, reason in enumerate((*REASONS, "fim_exit_at_pc")):
        out = tmp_path / str(index)
        out.mkdir()
        special = index < len(REASONS)
        result = start_child(out, reason, 86 if special else 0, wrapper)
        assert result.returncode == (86 if special else 0), result.stderr
        assert result.stderr == (reason + "\n" if special else "")
        assert (out / "cleanup").is_file()
        assert "FIM_TOTAL_INSTRUCTIONS: 5\n" in result.stdout
        expected = reason if special else "fim_exit"
        assert f"FIM_EXIT_CAUSE: {expected}\n" in result.stdout


def test_golden_keeps_a_stop_met_while_draining_for_the_checkpoint(tmp_path):
    """m5.drain() would discard the stop and never finish the drain."""
    for index, reason in enumerate((*REASONS, "none")):
        out = tmp_path / str(index)
        out.mkdir()
        special = index < len(REASONS)
        result = start_child(out, reason, 86, "drain")
        assert result.returncode == (86 if special else 0), result.stderr
        assert result.stderr == (reason + "\n" if special else "")
        assert (out / "checkpointed").exists() is not special
        assert (out / "cleanup").exists() is special
        if special:
            assert f"FIM_EXIT_CAUSE: {reason}\n" in result.stdout
            assert "FIM_TOTAL_INSTRUCTIONS: 5\n" in result.stdout
    result = start_child(tmp_path, REASONS[1], 0, "drain")
    assert result.returncode == 1
    assert "Invalid unmodeled memory stop code" in result.stderr
    assert not (tmp_path / "checkpointed").exists()


def test_bad_event_code_refuses_terminal_status(tmp_path):
    result = start_child(tmp_path, REASONS[0], 0, "fim_inject_d1")
    assert result.returncode == 1
    assert "Invalid unmodeled memory stop code" in result.stderr
    assert not (tmp_path / "cleanup").exists()


if __name__ == "__main__":
    if sys.argv[4] == "drain":
        drain_child(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))
    else:
        wrapper_child(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]),
                      sys.argv[4])
