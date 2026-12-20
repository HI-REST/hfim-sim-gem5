# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""A recording stand-in for the gem5 objects d1_board.py builds, so the
real build_d1_system runs without gem5.

Every parameter a builder sets is recorded on its object, and objects get
gem5's names (a SimObject assigned to an attribute becomes that child,
vector children are numbered as gem5 numbers them). machine() returns the
board as {object path: {parameter: value}}, with sizes, clocks and times
read by gem5's own m5/util/convert.py from this repository, so 1.008GHz
and 1008MHz are the same clock. ini_mismatches() compares such a machine
with the config.ini of a real gem5 run.

    with stub_gem5():
        board = load_builder(CONFIGS / "d1_board.py")
        system = build(board, ["--cpu-type=C906MinorCPU"])
        recorded = machine(system)
"""

import argparse
import configparser
import contextlib
import decimal
import importlib.util
import re
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CONFIGS = REPO / "integration" / "configs"
CONVERT_PY = REPO / "gem5" / "src" / "python" / "m5" / "util" / "convert.py"
NAMES = ("m5", "m5.objects", "m5.objects.BaseMinorCPU", "m5.objects.RiscvCPU",
         "m5.util", "m5.util.convert")

created = []          # every stand-in object, in creation order


def _load_convert():
    spec = importlib.util.spec_from_file_location("m5.util.convert", CONVERT_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


convert = _load_convert()


def ticks(seconds):
    """gem5's ticks.fromSeconds at 1 THz (round half up)."""
    return int(decimal.Decimal(seconds * 1e12).to_integral_value(
        decimal.ROUND_HALF_UP))


class Port:
    def __init__(self, owner, name):
        self.owner = owner
        self.name = name


class _Text(str):
    """A string parameter read back; int() reads it as gem5 reads a
    MemorySize (int(cache.size) in a builder)."""

    def __int__(self):
        return convert.toMemorySize(str(self))


class SimObject:
    _stub = True      # a stand-in class; a builder's subclass is not one

    def __init__(self, **params):
        state = self.__dict__
        state["_params"] = {}
        state["_calls"] = []
        state["_parent"] = None
        state["_name"] = None
        created.append(self)
        self._default_children()
        # Class attributes of a builder's subclass (class L1(Cache)) are
        # parameter values, as in gem5.
        for klass in reversed(type(self).__mro__):
            if klass is object or "_stub" in vars(klass):
                continue
            for key, value in vars(klass).items():
                if not key.startswith("_") and not callable(value):
                    self._set(key, value)
        for key, value in params.items():
            self._set(key, value)

    def _default_children(self):
        pass

    def __setattr__(self, name, value):
        self._set(name, value)

    def _set(self, name, value):
        objects = value if isinstance(value, list) else [value]
        if objects and all(isinstance(o, SimObject) for o in objects):
            width = len(str(len(objects) - 1))
            for index, child in enumerate(objects):
                if child._parent is None and child is not self:
                    child.__dict__["_parent"] = self
                    child.__dict__["_name"] = (
                        name if len(objects) == 1
                        else "%s%0*d" % (name, width, index))
        self._params[name] = value

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        params = self.__dict__["_params"]
        if name in params:
            value = params[name]
            return _Text(value) if isinstance(value, str) else value
        if name in GEM5_DEFAULTS.get(stub_type(self), {}):
            return GEM5_DEFAULTS[stub_type(self)][name]
        return Port(self, name)


# gem5 defaults a builder reads back without setting them (Clint.py,
# AllwinnerD1.py). Read only: they are not recorded.
GEM5_DEFAULTS = {
    "RiscvMinorCPU": {"fetch1RaiseAccessFault": False,
                      "executeStopOnUnmodeledMemoryResponse": False},
    "Clint": {"pio_size": 0xC000},
    "AllwinnerD1Uart": {"pio_size": 0x400},
}


class AddrRange:
    def __init__(self, start=0, size=None, end=None):
        self.start = int(start)
        self.end = (int(end) if end is not None
                    else self.start + convert.toMemorySize(str(size))
                    if isinstance(size, str) else self.start + int(size))


class Frequency:
    def __init__(self, value):
        self.value = str(value)


def _classes(names, base=SimObject):
    return {name: type(name, (base,), {"_stub": True}) for name in names}


class RiscvTLB(SimObject):
    _stub = True

    def _default_children(self):
        self.walker = RiscvPagetableWalker()


class RiscvMMU(SimObject):
    _stub = True

    def _default_children(self):
        self.itb = RiscvTLB()
        self.dtb = RiscvTLB()

    def connectWalkerPorts(self, iport, dport):
        self.itb.walker.port = iport
        self.dtb.walker.port = dport


class _CPU(SimObject):
    """BaseCPU's port helpers as RISC-V has them: the walker ports are
    cached ports and there is no uncached interrupt port."""
    _stub = True

    def _default_children(self):
        self.mmu = RiscvMMU()

    def createThreads(self):
        self.isa = [RiscvISA()]
        self.decoder = [RiscvDecoder(isa=self.isa[0])]

    def createInterruptController(self):
        self.interrupts = [RiscvInterrupts()]

    def connectCachedPorts(self, in_ports):
        self.icache_port = in_ports
        self.dcache_port = in_ports
        self.mmu.itb.walker.port = in_ports
        self.mmu.dtb.walker.port = in_ports

    def connectUncachedPorts(self, in_ports, out_ports):
        self._calls.append(["connectUncachedPorts", in_ports, out_ports])

    def connectAllPorts(self, cached_in, uncached_in, uncached_out):
        self.connectCachedPorts(cached_in)
        self.connectUncachedPorts(uncached_in, uncached_out)


_minor_fus = _classes((
    "MinorDefaultIntFU", "MinorDefaultIntMulFU", "MinorDefaultIntDivFU",
    "MinorDefaultFloatSimdFU", "MinorDefaultPredFU", "MinorDefaultMemFU",
    "MinorDefaultMiscFU", "MinorDefaultVecFU"))
MINOR_FU_ORDER = ("MinorDefaultIntFU", "MinorDefaultIntFU",
                  "MinorDefaultIntMulFU", "MinorDefaultIntDivFU",
                  "MinorDefaultFloatSimdFU", "MinorDefaultPredFU",
                  "MinorDefaultMemFU", "MinorDefaultMiscFU",
                  "MinorDefaultVecFU")      # MinorDefaultFUPool.funcUnits
# The units BaseMinorCPU.py gives a MinorFUTiming.
MINOR_FU_TIMED = ("MinorDefaultIntFU", "MinorDefaultIntMulFU",
                  "MinorDefaultFloatSimdFU", "MinorDefaultPredFU",
                  "MinorDefaultMemFU")


class RiscvMinorCPU(_CPU):
    _stub = True

    def _default_children(self):
        super()._default_children()
        units = []
        for name in MINOR_FU_ORDER:
            unit = _minor_fus[name]()
            if name in MINOR_FU_TIMED:
                unit.timings = [MinorFUTiming()]
            units.append(unit)
        self.executeFuncUnits = MinorFUPool(funcUnits=units)


_plain = _classes((
    "System", "SrcClockDomain", "VoltageDomain", "DerivedClockDomain",
    "RiscvBareMetal", "SystemXBar", "BadAddr", "IOXBar",
    "AllwinnerD1Platform", "Terminal", "AllwinnerD1RegFile",
    "AllwinnerD1Uart", "Clint", "RiscvRTC", "Bridge", "PMAChecker", "Cache",
    "FIFORP", "TaggedPrefetcher", "StridePrefetcher", "L2XBar", "MemCtrl",
    "DDR3_1600_8x8", "BiModeBP", "RiscvISA", "RiscvDecoder",
    "RiscvInterrupts", "RiscvPagetableWalker", "MinorFUPool", "MinorFUTiming",
    "C906MulDelay", "FIMController", "Root"))
globals().update(_plain)
_cpus = {name: type(name, (_CPU,), {"_stub": True}) for name in (
    "RiscvAtomicSimpleCPU", "RiscvTimingSimpleCPU", "RiscvO3CPU")}
_cpus["RiscvMinorCPU"] = RiscvMinorCPU


def _modules(outdir):
    m5 = types.ModuleType("m5")
    objects = types.ModuleType("m5.objects")
    for name, value in list(_plain.items()) + list(_cpus.items()):
        setattr(objects, name, value)
    objects.AddrRange = AddrRange
    objects.Frequency = Frequency
    base_minor = types.ModuleType("m5.objects.BaseMinorCPU")
    for name, value in _minor_fus.items():
        setattr(base_minor, name, value)
    riscv_cpu = types.ModuleType("m5.objects.RiscvCPU")
    riscv_cpu.C906MulDelay = _plain["C906MulDelay"]
    util = types.ModuleType("m5.util")
    util.convert = convert
    m5.objects = objects
    m5.util = util
    m5.options = types.SimpleNamespace(outdir=str(outdir))
    m5.curTick = lambda: 0
    return dict(zip(NAMES, (m5, objects, base_minor, riscv_cpu, util,
                            convert)))


@contextlib.contextmanager
def stub_gem5(outdir="."):
    """The stand-in m5 in sys.modules for the duration, then the previous
    modules back."""
    saved = {name: sys.modules.get(name) for name in NAMES}
    sys.modules.update(_modules(outdir))
    del created[:]
    try:
        yield
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def load_builder(path):
    """A fresh d1_board module from path (under stub_gem5)."""
    spec = importlib.util.spec_from_file_location("d1_board", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse(board, argv):
    return board.add_board_args(argparse.ArgumentParser()).parse_args(argv)


def build(board, argv, elf="image.elf"):
    return board.build_d1_system(parse(board, argv), elf)


# ------------------------------------------------------------- recording


def path(obj):
    names = []
    while obj._parent is not None:
        names.append(obj._name)
        obj = obj._parent
    if type(obj).__name__ != "System":
        raise ValueError("%s is not under the System" % type(obj).__name__)
    return ".".join(["system"] + names[::-1])


def stub_type(obj):
    for klass in type(obj).__mro__:
        if "_stub" in vars(klass):
            return klass.__name__
    raise TypeError(obj)


_CLOCK_OR_TIME = re.compile(r"^[0-9.]+(e-?[0-9]+)?[a-zA-Z]*(s|Hz)$")
_SIZE = re.compile(r"^[0-9]+[a-zA-Z]*B$")


def _quantity(text):
    """A string parameter as gem5 reads it: a clock or a time in ticks
    (gem5 turns a Clock's frequency into its period), a size in bytes."""
    text = str(text)
    if text.endswith("t") and text[:-1].isdigit():
        return "ticks:%d" % int(text[:-1])
    if _CLOCK_OR_TIME.match(text):
        return "ticks:%d" % ticks(convert.anyToLatency(text))
    if _SIZE.match(text):
        return "bytes:%d" % convert.toMemorySize(text)
    return text


def encode(value):
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return _quantity(value)
    if isinstance(value, SimObject):
        return "@" + path(value)
    if isinstance(value, Port):
        return "port:%s.%s" % (path(value.owner), value.name)
    if isinstance(value, AddrRange):
        return "range:%d:%d" % (value.start, value.end)
    if isinstance(value, Frequency):
        return "ticks:%d" % ticks(1.0 / convert.anyToFrequency(value.value))
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    raise TypeError("cannot record %r" % (value,))


def machine(system):
    """{object path: {"type": stand-in class, parameter: value}} of every
    object under system, as the builder left them."""
    out = {}

    def visit(obj):
        here = path(obj)
        if here in out:
            return
        entry = {"type": stub_type(obj)}
        for key, value in obj._params.items():
            entry[key] = encode(value)
        if obj._calls:
            entry["calls"] = encode(obj._calls)
        out[here] = entry
        for value in obj._params.values():
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, SimObject) and child._parent is obj:
                    visit(child)

    visit(system)
    return out


def changes(before, after):
    """{(path, parameter): (before, after)} of what differs."""
    out = {}
    for section in set(before) | set(after):
        a, b = before.get(section, {}), after.get(section, {})
        for key in set(a) | set(b):
            if a.get(key, "<unset>") != b.get(key, "<unset>"):
                out[(section, key)] = (a.get(key, "<unset>"),
                                       b.get(key, "<unset>"))
    return out


# --------------------------------------------------- against a config.ini


def _ini(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return " ".join(_ini(v) for v in value)
    value = str(value)
    for prefix in ("ticks:", "bytes:", "range:", "@", "port:"):
        if value.startswith(prefix):
            return value[len(prefix):]
    return value


def ini_mismatches(recorded, config_ini, skip=("type", "calls", "bootloader")):
    """[(section, parameter, recorded, config.ini)] where a gem5 config.ini
    does not hold what the builder set. A port matches its peer with or
    without the vector index; a child that is not a parameter must be in
    the section's children."""
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    with open(config_ini) as stream:
        ini.read_file(stream)
    out = []
    for section, params in recorded.items():
        if section not in ini:
            out.append((section, None, "present", "missing"))
            continue
        children = ini[section].get("children", "").split()
        for key, value in params.items():
            if key in skip:
                continue
            if key not in ini[section]:
                child = value == "@%s.%s" % (section, key) or (
                    isinstance(value, list) and value
                    and value[0] == "@%s.%s" % (section, key))
                if not (child and key in children):
                    out.append((section, key, value, "missing"))
                continue
            actual, expected = ini[section][key], _ini(value)
            if isinstance(value, str) and value.startswith("port:"):
                same = actual == expected or actual.startswith(expected + "[")
            else:
                same = actual == expected
            if not same:
                out.append((section, key, expected, actual))
    return out
