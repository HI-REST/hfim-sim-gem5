# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT

"""Reproduce the recorded board parameters from two archived D1 builders."""

import argparse
import hashlib
import json
from pathlib import Path

import gem5_stub as stub


def reproduce(released, fs23):
    source = Path(__file__).with_name("d1_board_machines.json")
    data = json.loads(source.read_text())
    paths = {"23.5.0": released, "fs23": fs23}
    for label, path in paths.items():
        if hashlib.sha256(path.read_bytes()).hexdigest() != data["builders"][label]["sha256"]:
            raise ValueError(f"{path} does not match the recorded {label} builder")
    for run in data["runs"]:
        with stub.stub_gem5():
            builder = stub.load_builder(paths[run["builder"]])
            run["machine"] = stub.machine(stub.build(builder, run["argv"]))
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("released", type=Path, help="23.5.0 d1_board.py")
    parser.add_argument("fs23", type=Path, help="study d1_board.py before the explicit selection")
    args = parser.parse_args()
    print(json.dumps(reproduce(args.released, args.fs23), sort_keys=True, indent=1))
