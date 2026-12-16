"""The SE scripts write the program's output to its own files only when the
core asks with the manifest's guest_output option; without it the process
writes into gem5's console, as 23.4.0 does, so a released core that never
passes the option (hfim 1.18.3 and earlier) reads what it always read.
gem5 is replaced by a stand-in. Run with pytest from this directory."""

import argparse
import re
import runpy
import sys
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIGS = ROOT / "integration" / "configs"


@pytest.fixture
def fim_system(monkeypatch):
    m5 = types.ModuleType("m5")
    m5.objects = types.ModuleType("m5.objects")
    m5.util = types.ModuleType("m5.util")
    m5.util.addToPath = lambda *_: None
    # Every gem5 class the module names at import is a plain stand-in class;
    # Process records the parameters it is built with.
    source = (CONFIGS / "fim_system.py").read_text()
    names = sorted(set(re.findall(r"\b([A-Z][A-Za-z0-9_]+)\b", source)))
    for name in names:
        setattr(m5.objects, name, type(name, (), {}))
    m5.objects.Process = lambda **kw: kw
    m5.objects.__all__ = names + ["Process"]
    for name, mod in (("m5", m5), ("m5.objects", m5.objects), ("m5.util", m5.util)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.syspath_prepend(str(CONFIGS))
    sys.modules.pop("fim_system", None)
    import fim_system
    monkeypatch.setattr(fim_system, "staged_executable", lambda path: "/staged/" + path)
    return fim_system


def _manifest():
    return yaml.safe_load((ROOT / "manifest.yaml").read_text())


def _process(fim_system, argv):
    parser = argparse.ArgumentParser()
    fim_system.add_common_args(parser)
    args = parser.parse_args(["--cmd", "bench.elf"] + argv)
    return fim_system.benchmark_process(args.cmd, args.guest_output)


def test_with_the_option_the_program_writes_to_the_files_the_manifest_names(fim_system):
    declared = _manifest()["guest_output"]
    assert declared["option"] == fim_system.GUEST_OUTPUT_OPTION
    process, exe = _process(fim_system, [declared["option"]])
    assert [process["output"], process["errout"]] == declared["files"]
    assert process["cmd"] == ["bench.elf"] and exe == "/staged/bench.elf"


def test_without_it_the_process_is_23_4_0s(fim_system):
    """The command line of a core that does not know the option, such as
    hfim 1.18.3: the process keeps gem5's defaults (output and errout to
    gem5's console), the 23.4.0 process."""
    process, _ = _process(fim_system, [])
    assert "output" not in process and "errout" not in process
    assert process == {"cmd": ["bench.elf"], "executable": "/staged/bench.elf", "env": []}


def test_every_se_script_takes_the_option():
    for script in ("fim_golden.py", "fim_inject.py", "fim_inject_ruby.py"):
        source = (CONFIGS / script).read_text()
        assert "add_common_args(parser)" in source or "add_guest_output_arg(parser)" in source, script
    ruby = (CONFIGS / "fim_inject_ruby.py").read_text()
    assert "benchmark_process(args.cmd, args.guest_output)" in ruby


@pytest.mark.parametrize("ruby", [False, True])
def test_se_rejects_the_full_system_cpu_before_building(fim_system, ruby, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["gem5-se", "--cmd=bench.elf", "--cpu-type=C906MinorCPU"])
    if ruby:
        # The package's own parser declares the CPU choices. Leave out
        # gem5's unrelated system and protocol options.
        options = types.SimpleNamespace(addNoISAOptions=lambda p: None)
        protocol = types.SimpleNamespace(define_options=lambda p: None)
        monkeypatch.setitem(sys.modules, "common", types.SimpleNamespace(Options=options))
        monkeypatch.setitem(sys.modules, "ruby", types.SimpleNamespace(Ruby=protocol))
        parse = runpy.run_path(str(CONFIGS / "fim_inject_ruby.py"))["parse_args"]
    else:
        parser = argparse.ArgumentParser()
        fim_system.add_common_args(parser)
        parse = parser.parse_args
    with pytest.raises(SystemExit) as exc:
        parse()
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "--cpu-type" in error and "C906MinorCPU" in error
