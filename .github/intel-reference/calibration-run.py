#!/usr/bin/env python3
"""Execute one fixed calibration phase with actual before/after binary hashes."""
import datetime
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from native_inputs import digest, require, write

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("calibration_policy", HERE / "frozen-compute-index.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
spec = importlib.util.spec_from_file_location("boundary_telemetry", HERE / "host-telemetry.py")
telemetry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(telemetry)


def time_diagnostics(path):
    text = path.read_text(errors="replace")
    match = re.search(r"([0-9.]+)\s+real\s+([0-9.]+)\s+user\s+([0-9.]+)\s+sys", text)
    result = {"status": "available" if match else "unavailable", "factor_input": False,
              "scope": "Whole unchanged calibrator child including setup/KAT; outside its timed kernel workload",
              "precision": "BSD time printed decimal precision; not per-kernel CPU measurement"}
    if match: result.update(real_seconds=float(match[1]), user_seconds=float(match[2]), system_seconds=float(match[3]))
    for field, label in (("voluntary_context_switches", "voluntary context switches"),
                         ("involuntary_context_switches", "involuntary context switches")):
        item = re.search(r"^\s*(\d+)\s+" + label + r"\s*$", text, re.MULTILINE)
        result[field] = int(item[1]) if item else None
    return result


def main():
    work, phase = Path(sys.argv[1]), sys.argv[2]
    require(phase in ("warmup-1", "warmup-2", "warmup-3", "precheck", "calibration-before", "calibration-after"), "Unknown fixed phase")
    binary = HERE / "calibration/cpu-calibrator-macos-x86_64"
    build = json.loads((work / "calibrator-verified.json").read_text())["qualified_build"]
    expected = build["binary_sha256"]
    before = digest(binary)
    require(before == expected, "Calibration executable changed before its phase")
    telemetry.record(work, phase + "-before")
    started, utc = time.perf_counter_ns(), datetime.datetime.now(datetime.timezone.utc).isoformat()
    raw_directory = work / "calibration-raw"
    raw_directory.mkdir(exist_ok=True)
    stdout_path, stderr_path = raw_directory / (phase + ".stdout"), raw_directory / (phase + ".stderr")
    # Write raw bytes directly while the child runs. Failure must not erase
    # captured output, and the valid stage log must remain the raw JSON alone.
    with stdout_path.open("xb") as output, stderr_path.open("xb") as errors:
        completed = subprocess.run(["/usr/bin/time", "-l", str(binary), "--run"], stdout=output, stderr=errors)
    finished, after = time.perf_counter_ns(), digest(binary)
    telemetry.record(work, phase + "-after")
    directory = work / "calibration-identities"
    directory.mkdir(exist_ok=True)
    receipt = {"phase": phase, "observed_binary_sha256": before, "observed_binary_sha256_after": after,
               "exit_code": completed.returncode, "started_perf_ns": started, "finished_perf_ns": finished,
               "started_utc": utc, "command": ["/usr/bin/time", "-l", str(binary), "--run"],
               "unchanged_workload_command": [str(binary), "--run"], "workload_modified": False,
               "time_tool_sha256": digest(Path("/usr/bin/time")), "time_l_diagnostics": time_diagnostics(stderr_path),
               "workload_validation": {"status": "pending"},
               "stdout": {"path": str(stdout_path), "bytes": stdout_path.stat().st_size, "sha256": digest(stdout_path)},
               "stderr": {"path": str(stderr_path), "bytes": stderr_path.stat().st_size, "sha256": digest(stderr_path)}}
    write(directory / (phase + ".json"), receipt)
    require(completed.returncode == 0 and before == after == expected, "Calibration failed or executable changed")
    raw_stdout = stdout_path.read_bytes()
    try:
        value = json.loads(raw_stdout)
        phase_input = {"observed_binary_sha256": before, "result": value}
        policy.calibration({"calibration": {"build": build, "pre": phase_input, "post": phase_input}})
    except (ValueError, KeyError, TypeError) as exc:
        receipt["workload_validation"] = {"status": "failed", "error": str(exc)}
        write(directory / (phase + ".json"), receipt)
        raise
    receipt["workload_validation"] = {"status": "passed"}
    write(directory / (phase + ".json"), receipt)
    sys.stdout.buffer.write(raw_stdout)


if __name__ == "__main__": main()
