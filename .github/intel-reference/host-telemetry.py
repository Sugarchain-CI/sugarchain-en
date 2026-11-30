#!/usr/bin/env python3
"""Fixed boundary-only host snapshots. No background or timed-work sampling."""
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time



def run(argv, limit=4096):
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=2)
        return {"exit_code": completed.returncode, "stdout": completed.stdout[:limit], "stderr": completed.stderr[:240],
                "truncated": len(completed.stdout) > limit}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"unavailable": type(exc).__name__ + ": " + str(exc)[:240]}


def processes():
    response = run(["/bin/ps", "-axo", "pid=,ppid=,%cpu=,comm="], 65536)
    if response.get("exit_code") != 0 or response.get("truncated"):
        return {"status": "unavailable", "detail": response}
    rows = []
    for line in response["stdout"].splitlines():
        values = line.strip().split(None, 3)
        if len(values) != 4: continue
        try: pid, ppid, cpu = int(values[0]), int(values[1]), float(values[2])
        except ValueError: continue
        rows.append({"pid": pid, "ppid": ppid, "displayed_cpu_percent": cpu, "comm": Path(values[3]).name})
    selected = sorted(rows, key=lambda row: (-row["displayed_cpu_percent"], row["pid"]))[:20]
    ids = {row["pid"] for row in selected}
    selected += [row for row in rows if row["pid"] not in ids and "sugarchain" in row["comm"].lower()]
    return {"status": "available", "rows": selected, "all_process_count": len(rows),
            "semantics": "OS displayed ps %CPU; not a proved phase CPU counter. comm is basename only; argv is never queried."}


def snapshot(label):
    result = {"boundary": label, "observed_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "monotonic_ns": time.perf_counter_ns(), "loadavg": list(os.getloadavg()), "processes": processes()}
    result["vm_stat"] = run(["/usr/bin/vm_stat"], 2400)
    result["thermal_status"] = run(["/usr/bin/pmset", "-g", "therm"], 1200)
    result["nominal_frequency_and_thermal_sysctl"] = run(["/usr/sbin/sysctl", "hw.cpufrequency",
        "hw.cpufrequency_min", "hw.cpufrequency_max", "machdep.xcpm.cpu_thermal_level"], 1200)
    result["frequency_semantics"] = "Nominal/configuration sysctl values only; actual per-core frequency and hypervisor steal time are not measured."
    result["read_only_boundary_only"] = True
    return result


def record(work, label):
    require_label = re.fullmatch(r"[A-Za-z0-9._-]+", label)
    if not require_label: raise ValueError("Invalid fixed boundary label")
    target = Path(work) / "host-telemetry.jsonl"
    previous = [json.loads(line) for line in target.read_text().splitlines()] if target.exists() else []
    if any(item.get("boundary") == label for item in previous): raise ValueError("Never resample a recorded boundary")
    try: value = snapshot(label)
    except Exception as exc: value = {"boundary": label, "error": type(exc).__name__ + ": " + str(exc)[:240]}
    with target.open("a") as output: output.write(json.dumps(value, separators=(",", ":")) + "\n")


if __name__ == "__main__": record(Path(sys.argv[1]), sys.argv[2])
