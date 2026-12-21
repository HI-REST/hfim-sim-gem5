# SPDX-License-Identifier: MIT

"""Compile production queue methods against recording ports."""

from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
GEM5_SRC = HERE.parents[2] / "gem5" / "src"


def method(source, name, arguments=""):
    lines = source.splitlines(keepends=True)
    start, = (i for i, line in enumerate(lines)
              if line.startswith(name + "(" + arguments))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}\n")
    return "".join(lines[start - 1:end + 1])


def main():
    source = (GEM5_SRC / "cpu/minor/lsq.cc").read_text()
    # The fixture records penetration into the send path without emulating it.
    send_prefix, _ = method(source, "LSQ::tryToSendToTransfers").split(
        "    if (!execute.instIsRightStream", maxsplit=1)
    sources = [method(source, name) for name in (
        "LSQ::SplitDataRequest::retireResponse",
        "LSQ::recvReqRetry",
        "LSQ::recvTimingResp",
    )]
    covers = "LSQ::LSQRequest::containsAddrRangeOf"
    sources += [method(source, covers, "\n"),
                method(source, covers, "LSQRequestPtr")]
    with tempfile.TemporaryDirectory() as work:
        scratch = Path(work)
        (scratch / "unmodeled_queue_methods.inc").write_text(
            "\n".join(sources) + send_prefix + "    ++sendAttempts;\n}\n")
        exe = scratch / "lsq-test"
        subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-I", str(GEM5_SRC), "-I", str(scratch),
                        str(HERE / "unmodeled_queue_test.cc"), "-o", str(exe)],
                       timeout=60, check=True)
        subprocess.run([exe], timeout=10, check=True)


if __name__ == "__main__":
    main()
