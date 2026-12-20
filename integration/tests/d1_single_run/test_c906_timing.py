# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Run the C++ tables and replay paired RTL and real server traces."""

import os
from pathlib import Path
import shlex
import subprocess

import pytest

from verify_c906_bus_error import verify as verify_bus_error
from verify_c906_probe import EXIT, verify


HERE = Path(__file__).resolve().parent
INCLUDE = HERE.parents[2] / "gem5" / "src"


@pytest.mark.parametrize("table", ("btb", "bare_dtlb"))
def test_c906_table(table, tmp_path):
    exe = tmp_path / table
    compiler = shlex.split(os.environ.get("CXX", "c++"))
    subprocess.run([*compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-pedantic", "-I", INCLUDE,
                    HERE / ("test_c906_" + table + ".cc"), "-o", exe], check=True)
    subprocess.run([exe], check=True)


@pytest.mark.parametrize("kind", sorted(EXIT))
def test_real_probe(kind):
    root = os.environ.get("HFIM_C906_PROBES")
    if not root:
        pytest.skip("set HFIM_C906_PROBES to the paired server and RTL results")
    pair = Path(root) / kind
    verify(kind, pair / "m5out", pair / "rtl")


def test_real_bus_error_probe():
    root = os.environ.get("HFIM_C906_PROBES")
    if not root:
        pytest.skip("set HFIM_C906_PROBES to the paired server and RTL results")
    pair = Path(root) / "bus_error"
    verify_bus_error(pair / "m5out", pair / "rtl")
