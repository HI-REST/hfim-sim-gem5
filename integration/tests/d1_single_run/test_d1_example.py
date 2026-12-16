# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Keep the copyable project and both D1 command lines in agreement."""

import runpy
import sys

import yaml

import gem5_stub as stub


def test_example_includes_select_the_same_measured_machine(monkeypatch):
    root = stub.CONFIGS.parent / "examples" / "d1-c906"
    board = yaml.safe_load((root / "board.yaml").read_text())
    shared = root / "campaigns" / "_timing.yaml"
    timing = yaml.safe_load(shared.read_text())
    single = yaml.safe_load((shared.parent / "_timing-single-run.yaml").read_text())
    assert timing["simulator_backend"] == "gem5"
    assert timing["gem5_platform"] == "d1"
    assert single["include"] == shared.name
    # HFIM replaces a supplied list in full. An edit to either copy must
    # keep the single-run stop and the same bus and memory options.
    assert single["gem5_args"] == timing["gem5_args"] + ["--stop-at-fim-exit"]

    cache = board["cache"]
    assert cache["l2"]["enabled"] is False
    machine = [
        "--cmd=image.elf", "--no-l2",
        f"--cpu-type={board['cpu']['model']}",
        f"--cpu-clock={board['cpu']['clock']}",
        f"--mem-size={board['memory']['size']}",
        f"--cacheline-size={cache['line_size']}",
    ]
    for level in ("l1i", "l1d"):
        for field in ("size", "assoc"):
            machine.append(f"--{level}-{field}={cache[level][field]}")
    with stub.stub_gem5():
        builder = stub.load_builder(stub.CONFIGS / "d1_board.py")
        monkeypatch.setitem(sys.modules, "d1_board", builder)
        controls = runpy.run_path(str(stub.CONFIGS / "d1_run_args.py"))
        parser = controls["run_parser"]("D1 example")
        for settings in (timing, single):
            args = parser.parse_args(machine + settings["gem5_args"])
            assert args.stop_at_fim_exit is (settings is single)
            assert builder.board_profile(args).calibrated
