#!/usr/bin/env python3
"""Bounded read-only native-host diagnostics. Never collect process arguments."""
import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

STOP = threading.Event()
INTERVAL = 5.0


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


def snapshot(index):
    result = {"sequence": index, "observed_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "monotonic_ns": time.perf_counter_ns(), "loadavg": list(os.getloadavg()), "processes": processes()}
    result["vm_stat"] = run(["/usr/bin/vm_stat"], 2400)
    if index % 3 == 0:
        result["thermal_status"] = run(["/usr/bin/pmset", "-g", "therm"], 1200)
        result["nominal_frequency_and_thermal_sysctl"] = run(["/usr/sbin/sysctl", "hw.cpufrequency",
            "hw.cpufrequency_min", "hw.cpufrequency_max", "machdep.xcpm.cpu_thermal_level"], 1200)
        result["frequency_semantics"] = "Nominal/configuration sysctl values only; actual per-core frequency and hypervisor steal time are not measured."
    return result


def main():
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    target = Path(sys.argv[1])
    with target.open("x") as output:
        index = 0
        while not STOP.is_set():
            start = time.monotonic()
            try: value = snapshot(index)
            except Exception as exc: value = {"sequence": index, "error": type(exc).__name__ + ": " + str(exc)[:240]}
            output.write(json.dumps(value, separators=(",", ":")) + "\n")
            output.flush()
            index += 1
            STOP.wait(max(0, INTERVAL - (time.monotonic() - start)))
        output.write(json.dumps({"status": "stopped", "snapshots": index, "pid": os.getpid(), "read_only": True}) + "\n")
        output.flush()


if __name__ == "__main__": main()
