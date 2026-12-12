"""The SE scripts' process writes the program's output to its own files in
the outdir, the files the manifest's guest_output names. gem5 is replaced
by a stand-in. Run with pytest from this directory."""

import re
import sys
import types
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIGS = ROOT / "integration" / "configs"


def test_the_program_writes_to_the_files_the_manifest_names(tmp_path, monkeypatch):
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
    process, exe = fim_system.benchmark_process("bench.elf")
    manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text())
    assert [process["output"], process["errout"]] == manifest["guest_output"]
    assert process["cmd"] == ["bench.elf"] and exe == "/staged/bench.elf"
