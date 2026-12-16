# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""verify_c906_timing.py against a real calibrated run, without gem5.

nezha_config.ini holds the sections of a calibrated run's config.ini that
the verifier reads. Each command line of test_d1_board.PARTIAL is applied
to it as the builder changes the machine (gem5_stub), so the verifier
must accept exactly the command lines whose BoardProfile is calibrated.
Missing and altered fields that no builder option produces are edited in
directly.
"""

import configparser
from pathlib import Path

import pytest

import gem5_stub as stub
from test_d1_board import NEZHA, PARTIAL, board, profile, record  # noqa: F401
from verify_c906_timing import check

FIXTURE = Path(__file__).resolve().parent / "nezha_config.ini"
# The command line of the fixture's run.
FIXTURE_ARGV = NEZHA + ["--mem-size=256MB", "--no-l2"]


def _read(text=None):
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    ini.read_string(FIXTURE.read_text() if text is None else text)
    return ini


def _write(ini, tmp_path):
    out = tmp_path / "config.ini"
    with out.open("w") as stream:
        ini.write(stream)
    return out


def _as_run(board, argv):
    """The fixture as gem5 writes it for argv: each parameter the builder
    sets differently from FIXTURE_ARGV takes the new value, a parameter
    it no longer sets and an object it no longer builds are left out."""
    before, after = record(board, FIXTURE_ARGV), record(board, argv)
    ini = _read()
    for (section, key), (old, new) in sorted(stub.changes(before,
                                                          after).items()):
        if key in ("type", "calls"):
            continue
        if new == "<unset>":
            if ini.has_section(section):
                ini.remove_option(section, key)
            continue
        if not ini.has_section(section):
            ini.add_section(section)
        if old != "<unset>" and ini.has_option(section, key):
            held, expected = ini[section][key], stub._ini(old)
            assert held == expected or held.startswith(expected + "[")
        ini[section][key] = stub._ini(new)
    for section in set(before) - set(after):
        ini.remove_section(section)
    return ini


def test_the_retained_calibrated_run_passes():
    check(FIXTURE)


@pytest.mark.parametrize("argv, gaps", [p[1:] for p in PARTIAL],
                         ids=[p[0] for p in PARTIAL])
def test_the_verifier_accepts_only_a_calibrated_profile(board, argv, gaps,
                                                       tmp_path):
    assert profile(board, argv).calibrated is (gaps == [])
    config = _write(_as_run(board, argv), tmp_path)
    if gaps:
        with pytest.raises(ValueError):
            check(config)
    else:
        check(config)


@pytest.mark.parametrize("argv", [
    NEZHA + ["--tlb-entries=128"],
    NEZHA + ["--rtc-frequency=24000000Hz"],
    NEZHA + ["--rtc-frequency=0.024GHz"],
    NEZHA + ["--mem-size=512MB"],
], ids=lambda argv: argv[-1])
def test_another_spelling_or_unrelated_option_passes(board, argv, tmp_path):
    assert profile(board, argv).calibrated
    check(_write(_as_run(board, argv), tmp_path))


@pytest.mark.parametrize("argv", [
    NEZHA + ["--tlb-entries=64"],
    NEZHA + ["--tlb-entries=256"],
    NEZHA + ["--rtc-frequency=32kHz"],
    NEZHA + ["--rtc-frequency=32768Hz"],
    NEZHA + ["--rtc-frequency=25MHz"],
], ids=lambda argv: argv[-1])
def test_an_uncalibrated_tlb_or_rtc_fails(board, argv, tmp_path):
    assert not profile(board, argv).calibrated
    with pytest.raises(ValueError):
        check(_write(_as_run(board, argv), tmp_path))


MISSING = [
    ("system.cpu.mmu.itb", "size"),
    ("system.cpu.mmu.dtb", "size"),
    ("system.cpu.mmu.itb", "entry_type"),
    ("system.cpu.mmu.dtb", "entry_type"),
    ("system.platform.rtc", None),
    ("system.platform.rtc", "frequency"),
    ("system.platform.rtc", "int_pin"),
    ("system.platform.clint", None),
    ("system.platform.clint", "int_pin"),
    ("system.mem_ctrl", "clk_domain"),
    ("system.membus", "clk_domain"),
    ("system.cpu.icache", "mem_side"),
    ("system.cpu.dcache", "mem_side"),
] + [("system.mem_ctrl.dram", t)
     for t in ("tCK", "tBURST", "tCL", "tRCD", "tRP", "tRTW", "tCS")]


@pytest.mark.parametrize("section, key", MISSING,
                         ids=lambda v: str(v))
def test_a_missing_field_fails(section, key, tmp_path):
    ini = _read()
    if key is None:
        assert ini.remove_section(section)
    else:
        assert ini.remove_option(section, key)
    with pytest.raises(ValueError):
        check(_write(ini, tmp_path))


ALTERED = [
    ("system.cpu.mmu.itb", "size", "64"),
    ("system.cpu.mmu.dtb", "size", "64"),
    ("system.cpu.mmu.itb", "entry_type", "data"),
    ("system.cpu.mmu.dtb", "type", "X86TLB"),
    ("system.platform.rtc", "frequency", "41666"),
    ("system.platform.rtc", "type", "IntrControl"),
    ("system.platform.rtc", "int_pin", "system.platform.plic.int_pin"),
    ("system.platform.clint", "int_pin", "system.platform.uart0.int_pin"),
    ("system.platform.clint", "int_pin", "system.platform.rtc"),
    ("system.mem_ctrl", "clk_domain", "system.clk_domain"),
    ("system.membus", "clk_domain", "system.clk_domain"),
    # DDR3_1600_8x8 keeps 13.75ns for these at any tCK.
    ("system.mem_ctrl.dram", "tCL", "13750"),
    ("system.mem_ctrl.dram", "tRCD", "13750"),
    ("system.mem_ctrl.dram", "tRP", "13750"),
    ("system.mem_ctrl.dram", "tRTW", "2500"),
    ("system.mem_ctrl.dram", "tCS", "2500"),
]


@pytest.mark.parametrize("section, key, value", ALTERED,
                         ids=lambda v: str(v))
def test_an_altered_field_fails(section, key, value, tmp_path):
    ini = _read()
    assert ini[section][key] != value
    ini[section][key] = value
    with pytest.raises(ValueError):
        check(_write(ini, tmp_path))


def _second_rtc(ini, name, period):
    ini.add_section(name)
    for key, value in ini["system.platform.rtc"].items():
        ini[name][key] = value
    ini[name]["frequency"] = str(period)


def test_the_clint_must_count_the_calibrated_rtc(tmp_path):
    """A 32kHz RTC driving the CLINT fails even with a 24MHz one beside
    it; an unconnected second RTC does not change the timer."""
    ini = _read()
    _second_rtc(ini, "system.platform.rtc32k", 31250000)
    check(_write(ini, tmp_path))
    ini["system.platform.clint"]["int_pin"] = \
        "system.platform.rtc32k.int_pin[0]"
    with pytest.raises(ValueError):
        check(_write(ini, tmp_path))


def test_a_board_may_place_its_rtc_and_clint_elsewhere(tmp_path):
    text = (FIXTURE.read_text()
            .replace("system.platform.rtc", "system.soc.timer.rtc0")
            .replace("system.platform.clint", "system.soc.clint"))
    assert "system.platform" not in text
    check(_write(_read(text), tmp_path))
