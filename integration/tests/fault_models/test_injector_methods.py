# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""The fault models without gem5: see check_injector_methods.py."""

import subprocess
import sys
from pathlib import Path


def test_injector_methods():
    subprocess.run([sys.executable, str(
        Path(__file__).with_name("check_injector_methods.py"))],
        check=True, timeout=100)
