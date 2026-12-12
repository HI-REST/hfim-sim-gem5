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


class _Params:
    """Records parameter writes; a SimObject parameter refuses None as
    gem5's ParamDesc.convert does (BaseCache(None) is a TypeError)."""

    def __setattr__(self, name, value):
        if value is None:
            raise TypeError("%s = None" % name)
        object.__setattr__(self, name, value)


def _single_run_args(**extra):
    args = dict(fim_exit_addr=0x400009c6, fim_init_addr=0, window_start="",
                checkpoint_symbol="", observable_vars="counter:0x40000040:4")
    args.update(extra)
    return types.SimpleNamespace(**args)


def test_a_cacheless_board_single_run_reads_memory(board):
    import d1_run_args
    fim = _Params()
    system = types.SimpleNamespace(cpu=types.SimpleNamespace())  # --no-caches
    d1_run_args.arm_single_run(fim, system, _single_run_args(), {})
    assert fim.exit_at_pc == fim.fim_exit_addr == 0x400009c6
    assert fim.observable_names == ["counter"]
    assert not hasattr(fim, "observe_cache")


def test_a_single_run_reads_through_the_l1d(board):
    import d1_run_args
    fim = _Params()
    l1d = object()
    system = types.SimpleNamespace(cpu=types.SimpleNamespace(dcache=l1d))
    d1_run_args.arm_single_run(fim, system, _single_run_args(), {})
    assert fim.observe_cache is l1d


def test_the_exit_record_is_on_disk_before_gem5_tears_down(board, tmp_path,
                                                          monkeypatch):
    log = tmp_path / "gem5_stdout.log"
    with open(log, "w", buffering=1 << 16) as out:
        monkeypatch.setattr(sys, "stdout", out)
        board.report_exit("fim_exit", 1234)
        on_disk = log.read_text()          # what a teardown crash leaves
        monkeypatch.undo()
    assert "FIM_EXIT_CAUSE: fim_exit" in on_disk
    assert "FIM_TOTAL_INSTRUCTIONS: 1234" in on_disk
