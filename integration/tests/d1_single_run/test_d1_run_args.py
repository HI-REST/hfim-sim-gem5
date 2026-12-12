"""The D1 scripts' single-run stops, without gem5: m5 is replaced by a
stand-in. Run with pytest from this directory."""

import sys
import types
from pathlib import Path

import pytest

CONFIGS = Path(__file__).resolve().parents[2] / "configs"


@pytest.fixture
def board(tmp_path, monkeypatch):
    m5 = types.ModuleType("m5")
    m5.objects = types.ModuleType("m5.objects")
    m5.options = types.SimpleNamespace(outdir=str(tmp_path))
    m5.curTick = lambda: 10
    m5.simulate = lambda _: types.SimpleNamespace(getCause=lambda: "simulate() limit reached")
    monkeypatch.setitem(sys.modules, "m5", m5)
    monkeypatch.setitem(sys.modules, "m5.objects", m5.objects)
    monkeypatch.syspath_prepend(str(CONFIGS))
    for name in ("d1_board", "d1_run_args"):
        sys.modules.pop(name, None)
    import d1_board
    return d1_board


def test_a_uart_line_stop_before_fim_exit_is_a_limit(board):
    Path(board.terminal_path()).write_text("log line\n")
    counts = iter([1, 2])
    cause, _ = board.run(stop_after_lines=1, chunk_ticks=10, progress=lambda: next(counts))
    assert cause == board.CAUSE_UART_LINES
    assert board.single_run_cause(cause) == "max_uart_lines"
    assert board.single_run_cause("fim_exit") == "fim_exit"
    assert board.single_run_cause("something else").startswith("abort")


def test_the_scripts_refuse_a_line_stop_in_a_single_run(board):
    import d1_run_args
    args = types.SimpleNamespace(stop_at_fim_exit=True, stop_after_lines=3)
    with pytest.raises(SystemExit):
        d1_run_args.refuse_line_stop_in_single_run(args, "fim_inject_d1")
    d1_run_args.refuse_line_stop_in_single_run(
        types.SimpleNamespace(stop_at_fim_exit=False, stop_after_lines=3), "x")
    d1_run_args.refuse_line_stop_in_single_run(
        types.SimpleNamespace(stop_at_fim_exit=True, stop_after_lines=0), "x")
