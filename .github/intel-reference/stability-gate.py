#!/usr/bin/env python3
"""Preserve quality observations separately from hard calibration integrity."""
import importlib.util
import json
from pathlib import Path
import statistics
import sys
from native_inputs import require, write

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("frozen_policy", HERE / "frozen-compute-index.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


def check(work):
    build = json.loads((work / "calibrator-verified.json").read_text())["qualified_build"]
    phases, checksums = {}, None
    for name in ("warmup-1", "warmup-2", "warmup-3", "precheck", "calibration-before"):
        raw = json.loads((work / "logs" / (name + ".log")).read_text())
        identity = json.loads((work / "calibration-identities" / (name + ".json")).read_text())
        require(identity["exit_code"] == 0 and identity["observed_binary_sha256"] ==
                identity["observed_binary_sha256_after"] == build["binary_sha256"], "Calibration phase identity failed")
        phases[name] = {"observed_binary_sha256": identity["observed_binary_sha256"], "result": raw}
        # Validate every fixed result, checksum, execution order, and KAT;
        # warmups are retained diagnostics, never substituted for scored data.
        validated = policy.calibration({"calibration": {"build": build, "pre": phases[name], "post": phases[name]}})
        require(checksums is None or validated["checksums"] == checksums, "Fixed checksums changed across prelude phases")
        checksums = validated["checksums"]
    precheck, pre = phases["precheck"], phases["calibration-before"]
    report = {"status": "collected", "integrity_verified": True, "scope": "Serial primary kernels only; parallel2 remains diagnostic",
              "median_ratio_limit": 1.10, "within_phase_serial_max_min_limit": 1.20,
              "fixed_unscored_warmups": 3, "scored_nodes_started": False, "kernels": {},
              "model_eligible": True, "ineligibility_reasons": [], "spread_warnings": [],
              "quality_flags_do_not_stop_fixed_collection": True}
    for kernel in policy.KERNELS:
        rows = {}
        for label, phase in (("precheck", precheck), ("pre", pre)):
            values = [row["seconds"] for row in phase["result"]["results"] if row["kernel"] == kernel and row["mode"] == "serial"]
            require(len(values) == 5, "Missing fixed serial trials")
            rows[label] = {"all_serial_seconds": values, "median": statistics.median(values),
                           "max_min_ratio": max(values) / min(values)}
            if rows[label]["max_min_ratio"] > 1.20: report["spread_warnings"].append(label + " " + kernel + " serial variability exceeds 1.20")
        ratio = max(rows["precheck"]["median"], rows["pre"]["median"]) / min(rows["precheck"]["median"], rows["pre"]["median"])
        rows["precheck_pre_median_ratio"] = ratio
        if ratio > 1.10: report["ineligibility_reasons"].append(kernel + " serial precheck/pre median ratio exceeds 1.10")
        report["kernels"][kernel] = rows
    report["model_eligible"] = not report["ineligibility_reasons"]
    write(work / "prelude-stability.json", report)
    print(json.dumps(report, separators=(",", ":")))


def post(work):
    build = json.loads((work / "calibrator-verified.json").read_text())["qualified_build"]
    calibration = {"build": build}
    for key, name in (("pre", "calibration-before"), ("post", "calibration-after")):
        raw = json.loads((work / "logs" / (name + ".log")).read_text())
        identity = json.loads((work / "calibration-identities" / (name + ".json")).read_text())
        require(identity["exit_code"] == 0 and identity["observed_binary_sha256"] ==
                identity["observed_binary_sha256_after"] == build["binary_sha256"], "Calibration phase identity failed")
        calibration[key] = {"observed_binary_sha256": identity["observed_binary_sha256"], "result": raw}
    # Integrity and deterministic-workload failures remain hard stops. Only
    # the unchanged model's performance-quality rejection is nonfatal here.
    before = policy.calibration({"calibration": {"build": build, "pre": calibration["pre"], "post": calibration["pre"]}})
    after = policy.calibration({"calibration": {"build": build, "pre": calibration["post"], "post": calibration["post"]}})
    require(before["checksums"] == after["checksums"], "Calibration deterministic results changed across the collection")
    try:
        result = policy.calibration({"calibration": calibration})
        report = {"status": "collected", "integrity_verified": True, "model_eligible": True, "original_serial_drift_limit": 1.20,
                  "phase_medians": result["phase_medians"], "drift_ratios": result["drift_ratios"]}
    except ValueError as exc:
        if str(exc) != "Pre/post calibration median drift exceeds20%": raise
        report = {"status": "collected", "integrity_verified": True, "model_eligible": False, "original_serial_drift_limit": 1.20,
                  "reason": str(exc), "phase_medians": {"pre": before["phase_medians"]["pre"], "post": after["phase_medians"]["pre"]}}
    write(work / "post-stability.json", report)
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    work = Path(sys.argv[1])
    if len(sys.argv) == 2: check(work)
    elif sys.argv[2] == "post": post(work)
    else: raise SystemExit("Unknown stability action")
