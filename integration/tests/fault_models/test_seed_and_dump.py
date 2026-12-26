# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Every random draw of an injection has a seed of its own, and the SE
scripts write the state dump before the interpreter goes down. gem5 is
replaced by a stand-in. Run with pytest."""

import re
import runpy
import sys
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
CONFIGS = ROOT / "integration" / "configs"
CONTROLLER = ROOT / "integration/simobjects-fim/fim/fim_controller.cc"


def methods():
    """name -> body of each FIMController method."""
    text = CONTROLLER.read_text()
    parts = re.split(r"^FIMController::(\w+)\(", text, flags=re.M)
    return {name: body.split("\n}\n", 1)[0]
            for name, body in zip(parts[1::2], parts[2::2])}


def test_every_draw_comes_after_a_seed():
    seed = "random_mt.init("
    drawing = [name for name, body in methods().items()
               if "random_mt.random" in body or "UltraInjector::inject" in body]
    assert {"injectCacheFault", "injectMemoryFault", "injectDramFault",
            "injectUltraFault", "injectRubyControllerFault"} == set(drawing)
    for name in drawing:
        body = methods()[name]
        first = min(body.index(text) for text in
                    ("random_mt.random", "UltraInjector::inject")
                    if text in body)
        assert seed in body and body.index(seed) < first, name


class Anything:
    """Accepts every attribute, call and assignment."""

    def __init__(self, *_args, **_kwargs):
        pass

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Anything()

    def __call__(self, *_args, **_kwargs):
        return Anything()

    def __iter__(self):
        return iter(())


def run_script(name, argv):
    """The gem5 calls that end the script, in order."""
    calls = []
    source = (CONFIGS / name).read_text()
    m5 = types.ModuleType("m5")
    m5.MaxTick = 1
    m5.instantiate = lambda *_: None
    m5.curTick = lambda: 0
    m5.simulate = lambda *_: calls.append("simulate") or Anything()
    m5.stats = types.SimpleNamespace(dump=lambda: calls.append("stats"))
    m5.util = types.ModuleType("m5.util")
    m5.util.addToPath = lambda *_: None
    objects = types.ModuleType("m5.objects")
    for word in set(re.findall(r"\b[A-Z]\w+\b", source)):
        setattr(objects, word, type(word, (Anything,), {}))
    m5.objects = objects
    core = types.ModuleType("_m5.core")
    core.doExitCleanup = lambda: calls.append("cleanup")
    _m5 = types.ModuleType("_m5")
    _m5.core = core
    system = types.ModuleType("fim_system")
    system.add_common_args = lambda parser: [
        parser.add_argument(option, default="") for option in
        ("--cmd", "--cpu-type", "--mem-size")]
    system.add_guest_output_arg = lambda _parser: None
    system.build_system = lambda _args: (Anything(), Anything())
    common = types.ModuleType("common")
    common.Options = types.SimpleNamespace(
        addNoISAOptions=lambda parser: parser.add_argument(
            "--num-cpus", type=int, default=2))
    ruby = types.ModuleType("ruby")
    ruby.Ruby = types.SimpleNamespace(define_options=lambda _parser: None)
    fakes = {"m5": m5, "m5.objects": objects, "m5.util": m5.util,
             "_m5": _m5, "_m5.core": core, "fim_system": system,
             "common": common, "ruby": ruby}
    with mock.patch.dict(sys.modules, fakes), \
            mock.patch.object(sys, "argv", [name, *argv]), \
            mock.patch.object(sys, "path", list(sys.path)):
        module = runpy.run_path(str(CONFIGS / name), run_name="script")
        names = module["main"].__globals__
        # The Ruby system is not under test here.
        if "build_ruby_system" in names:
            names["build_ruby_system"] = (
                lambda _args: (Anything(), Anything()))
        module["main"]()
    return calls


def test_the_se_scripts_run_the_exit_callbacks_once_at_the_end():
    fault = ["--fault-type=register", "--fault-target=a0"]
    for name, argv in (("fim_golden.py", []), ("fim_inject.py", fault),
                       ("fim_inject_ruby.py", fault)):
        assert run_script(name, ["--cmd=a.elf", *argv]) == [
            "simulate", "stats", "cleanup"], name
