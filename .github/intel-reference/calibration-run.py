#!/usr/bin/env python3
"""Execute one fixed calibration phase with actual before/after binary hashes."""
import datetime
import json
from pathlib import Path
import subprocess
import sys
import time
from native_inputs import digest, require, write

HERE = Path(__file__).resolve().parent


def main():
    work, phase = Path(sys.argv[1]), sys.argv[2]
    require(phase in ("warmup-1", "warmup-2", "warmup-3", "precheck", "calibration-before", "calibration-after"), "Unknown fixed phase")
    binary = HERE / "calibration/cpu-calibrator-macos-x86_64"
    expected = json.loads((work / "calibrator-verified.json").read_text())["qualified_build"]["binary_sha256"]
    before = digest(binary)
    require(before == expected, "Calibration executable changed before its phase")
    started, utc = time.perf_counter_ns(), datetime.datetime.now(datetime.timezone.utc).isoformat()
    raw_directory = work / "calibration-raw"
    raw_directory.mkdir(exist_ok=True)
    stdout_path, stderr_path = raw_directory / (phase + ".stdout"), raw_directory / (phase + ".stderr")
    # Write raw bytes directly while the child runs. Failure must not erase
    # captured output, and the valid stage log must remain the raw JSON alone.
    with stdout_path.open("xb") as output, stderr_path.open("xb") as errors:
        completed = subprocess.run([str(binary), "--run"], stdout=output, stderr=errors)
    finished, after = time.perf_counter_ns(), digest(binary)
    directory = work / "calibration-identities"
    directory.mkdir(exist_ok=True)
    receipt = {"phase": phase, "observed_binary_sha256": before, "observed_binary_sha256_after": after,
               "exit_code": completed.returncode, "started_perf_ns": started, "finished_perf_ns": finished,
               "started_utc": utc, "command": [str(binary), "--run"], "workload_modified": False,
               "stdout": {"path": str(stdout_path), "bytes": stdout_path.stat().st_size, "sha256": digest(stdout_path)},
               "stderr": {"path": str(stderr_path), "bytes": stderr_path.stat().st_size, "sha256": digest(stderr_path)}}
    write(directory / (phase + ".json"), receipt)
    require(completed.returncode == 0 and before == after == expected, "Calibration failed or executable changed")
    raw_stdout = stdout_path.read_bytes()
    json.loads(raw_stdout)
    sys.stdout.buffer.write(raw_stdout)


if __name__ == "__main__": main()
