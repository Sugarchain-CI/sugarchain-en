#!/usr/bin/env python3
"""Fixed same-host shipping A/B; preserve every observation and qualification."""
import json
import importlib.util
import os
from pathlib import Path
import statistics
import subprocess
import sys
from native_inputs import digest, require, write
from normal_receipts import clean, compact

HERE = Path(__file__).resolve().parent
A_SOURCE = "12ed17dbb76b3d260aa24a1323ad43c91628eeb6"
A_TREE = "a1c24722ca83e284a2215d7b660987aa210f5314"
B_SOURCE = '7e06690dbb717508324870a80b7272f565aa4aff'
B_TREE = '0cdea54941b162d86ce93577fc61535aa74a62d4'
spec = importlib.util.spec_from_file_location("boundary_telemetry", HERE / "host-telemetry.py")
telemetry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(telemetry)


def schedule():
    rows = []
    for pair, arms in enumerate(("AB", "BA", "BA", "AB"), 1):
        for mode in (("cli", "gui") if pair % 2 else ("gui", "cli")):
            for arm in arms:
                rows.append({"pair": pair, "interface": mode, "arm": arm,
                             "name": f"pair-{pair:02}-{mode}-{arm}", "schedule_index": len(rows)})
    return rows


def identities(work):
    baseline = json.loads((work / "baseline-identities.json").read_text())
    candidate = json.loads((work / "shipping-identities.json").read_text())
    require(baseline["source"] == A_SOURCE and baseline["tree"] == A_TREE and baseline["resigned"] is False,
            "Wrong baseline shipping identity")
    require(candidate["source"] == B_SOURCE and candidate["tree"] == B_TREE and candidate["scored_binaries_resigned"] is False,
            "Wrong candidate shipping identity")
    pins = {"A": {"source": A_SOURCE, "tree": A_TREE}, "B": {"source": B_SOURCE, "tree": B_TREE}}
    for arm, receipt in (("A", baseline), ("B", candidate)):
        for mode in ("cli", "gui"):
            row = receipt[mode]
            require(digest(Path(row["path"])) == row["sha256"], "Shipping executable changed")
            archive_sha = row["archive_sha256"] if arm == "A" else digest(work / "packet" / row["archive"])
            pins[arm][mode] = {"path": row["path"], "sha256": row["sha256"], "archive_sha256": archive_sha}
    pins["sender"] = pins["A"]["cli"]
    write(work / "controlled-pins.json", pins)
    write(work / "fixed-schedule.json", schedule())


def one(work, pins, row):
    runtime = pins[row["arm"]]
    receiver, sender = runtime[row["interface"]], pins["sender"]
    require(digest(Path(receiver["path"])) == receiver["sha256"] and digest(Path(sender["path"])) == sender["sha256"],
            "An immutable executable changed before its case")
    telemetry.record(work, row["name"] + "-before")
    isolated = work / (row["name"] + "-home")
    isolated.mkdir(mode=0o700)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("DYLD_", "QT_", "XDG_"))}
    env.update(CFFIXED_USER_HOME=str(isolated), QT_QPA_PLATFORM="cocoa")
    command = [sys.executable, "-B", str(HERE / "frozen/regtest-native-ab-completion-v2.py"), "--completion-audit",
        "--common", str(HERE / "frozen/en8-regtest-presync.py"), "--resources", str(HERE / "frozen/resource_metrics.py"),
        "--sender", sender["path"], "--receiver", receiver["path"], "--fixture", str(work / "regtest-100000.dat"),
        "--fixture-info", str(HERE / "fixture/fixture-info.json"), "--work-dir", str(work / row["name"]),
        "--platform", "macos", "--arch", "x86_64", "--trials", "1", "--trial-seconds", "300",
        "--archive-sha256", receiver["archive_sha256"], "--runtime-label", "fixed-shipping-native-ab-v8-" + row["arm"],
        "--runtime-source", runtime["source"], "--runtime-tree", runtime["tree"], "--sender-runtime-source", A_SOURCE,
        "--sender-sha256", sender["sha256"], "--receiver-sha256", receiver["sha256"],
        "--message-probe", str(HERE / "message_thread_macos.py")]
    if row["interface"] == "gui": command += ["--gui", "--gui-arg=-choosedatadir=0"]
    with (work / "logs" / (row["name"] + ".log")).open("wb") as output:
        completed = subprocess.run(command, env=env, stdout=output, stderr=subprocess.STDOUT)
    receipt = json.loads((work / row["name"] / "result.json").read_text())
    require(len(receipt.get("cases", [])) == 1, "Case did not produce one unique receipt")
    raw = receipt["cases"][0]
    result = {**row, "profiled": False, "scored": True, "runtime_source": runtime["source"], "runtime_tree": runtime["tree"],
              "receiver_sha256": receiver["sha256"], "sender_sha256": sender["sha256"], "exit_code": completed.returncode,
              **compact(raw), "timing": raw.get("timing"), "message_handler_user_cpu": raw.get("message_handler_user_cpu")}
    write(work / (row["name"] + "-compact.json"), result)
    telemetry.record(work, row["name"] + "-after")
    require(clean(raw), "Owned cleanup is unproved; stop before the next case")
    require(digest(Path(receiver["path"])) == receiver["sha256"] and digest(Path(sender["path"])) == sender["sha256"],
            "An immutable executable changed during its case")
    require(completed.returncode == 0 and receipt.get("status") == "passed" and receipt.get("profiled") is False,
            "Normal correctness gates failed")
    require(raw.get("two_header_passes_verified") is True, "Normal PRESYNC proof missing")
    cpu = raw.get("message_handler_user_cpu", {})
    if cpu.get("status") == "qualified":
        identity = cpu["identity"]
        require(identity["pid"] == raw["cleanup"]["receiver"]["pid"] and identity["unique_tid"] and
                identity["process_start_identity"] and identity["counter_unit"] == "ns" and
                cpu.get("thread_name", identity.get("thread_name")) == "b-msghand",
                "Qualified CPU receipt contradicts the actual owned process/thread identity")
    audit = raw.get("completion_audit", {"status": "missing"})
    wrapper = {"schema": 1, **row, "workflow_head": os.environ.get("GITHUB_SHA"),
               "run_id": int(os.environ.get("GITHUB_RUN_ID", "0")),
               "run_attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", "0")),
               "completion_audit": audit, "original_case_status": raw.get("status"),
               "original_case_source_prefix": raw.get("info_log", {}).get("receiver", {}).get("runtime_source_prefix"),
               "original_case_compact_sha256": digest(work / (row["name"] + "-compact.json"))}
    write(work / (row["name"] + "-completion-audit.json"), wrapper)
    require(audit.get("status") == "passed", "Required completion audit failed: " +
            str(audit.get("failure_phase", "missing")) + "/" + str(audit.get("error_class", "missing")))
    return result


def comparison(cases):
    result = {}
    for mode in ("cli", "gui"):
        rows = [row for row in cases if row["interface"] == mode]
        pairs = []
        for pair in range(1, 5):
            values = {row["arm"]: row["seconds"] for row in rows if row["pair"] == pair}
            require(set(values) == {"A", "B"}, "Missing paired case")
            pairs.append({"pair": pair, **values, "B_faster": values["B"] < values["A"],
                          "reduction_percent": 100 * (1 - values["B"] / values["A"])})
        medians = {arm: statistics.median(row["seconds"] for row in rows if row["arm"] == arm) for arm in ("A", "B")}
        result[mode] = {"pairs": pairs, "median_seconds": medians,
                        "median_reduction_percent": 100 * (1 - medians["B"] / medians["A"]),
                        "pairs_B_faster": sum(row["B_faster"] for row in pairs)}
    result["predeclared_raw_acceptance"] = {"GUI_median_reduction_at_least_5_percent": result["gui"]["median_reduction_percent"] >= 5,
        "GUI_at_least_3_of_4_pairs_faster": result["gui"]["pairs_B_faster"] >= 3,
        "CLI_median_regression_at_most_5_percent": result["cli"]["median_seconds"]["B"] <= 1.05 * result["cli"]["median_seconds"]["A"]}
    result["raw_acceptance_passed"] = all(result["predeclared_raw_acceptance"].values())
    result["mainnet_duration_forecast"] = None
    return result


def run(work):
    prelude = json.loads((work / "prelude-stability.json").read_text())
    require(prelude["status"] == "collected" and type(prelude["model_eligible"]) is bool,
            "Prelude integrity/quality evidence is missing")
    pins = json.loads((work / "controlled-pins.json").read_text())
    result = {"status": "running", "baseline_source": A_SOURCE, "candidate_source": B_SOURCE,
              "schedule": schedule(), "cases": [], "comparison": None, "mainnet_duration_forecast": None}
    result.update(evidence_protocol="v6", prelude_model_eligible=prelude["model_eligible"],
                  performance_quality_does_not_replace_fixed_cases=True)
    try:
        for row in schedule():
            result["cases"].append(one(work, pins, row))
            write(work / "controlled-result.json", result)
        result["comparison"] = comparison(result["cases"])
        result["status"] = "evidence-collected-correctness-passed"
    except Exception as exc:
        result.update(status="failed", error=type(exc).__name__ + ": " + str(exc))
        raise
    finally:
        write(work / "controlled-result.json", result)


def event(kind, value):
    line = "INTEL_CONTROLLED_" + kind + "_JSON=" + json.dumps(value, separators=(",", ":"))
    require(len(line.encode()) < 60000, "Evidence record exceeds the bounded log-line transport")
    print(line, flush=True)


def emit(work):
    files = ["host.json", "thread-api-evidence.json", "calibrator-verified.json", "packet-verification.json",
        "shipping-build-profile.json", "shipping-identities.json", "test-identity.json", "baseline-identities.json",
        "unit-discovery.json", "unit-results.json", "prelude-stability.json", "post-stability.json", "controlled-pins.json", "fixed-schedule.json"]
    for name in files:
        path = work / name
        if path.is_file(): event("EVIDENCE", {"file": name, "value": json.loads(path.read_text())})
    count = 0
    for name in ("warmup-1", "warmup-2", "warmup-3", "precheck", "calibration-before", "calibration-after"):
        path = work / "logs" / (name + ".log")
        if path.is_file():
            raw_stdout = work / "calibration-raw" / (name + ".stdout")
            raw_stderr = work / "calibration-raw" / (name + ".stderr")
            source = raw_stdout if raw_stdout.is_file() else path
            try: value = json.loads(source.read_bytes())
            except (ValueError, UnicodeError):
                raw = source.read_bytes()
                value = {"invalid_json": True, "bytes": len(raw), "sha256": digest(source),
                         "tail": raw[-2000:].decode("utf-8", "replace"), "tail_truncated": len(raw) > 2000}
            identity_path = work / "calibration-identities" / (name + ".json")
            identity = json.loads(identity_path.read_text()) if identity_path.is_file() else {"missing": True}
            stderr = {"missing": True}
            if raw_stderr.is_file():
                raw = raw_stderr.read_bytes()
                stderr = {"bytes": len(raw), "sha256": digest(raw_stderr), "tail": raw[-2000:].decode("utf-8", "replace"),
                          "tail_truncated": len(raw) > 2000}
            event("CALIBRATION", {"phase": name, "value": value, "identity": identity, "stderr": stderr, "scored": False}); count += 1
    stages = work / "stages.jsonl"
    stage_count = 0
    if stages.is_file():
        for line in stages.read_text().splitlines(): event("STAGE", json.loads(line)); stage_count += 1
    cases = []
    for row in schedule():
        path = work / (row["name"] + "-compact.json")
        if path.is_file():
            value = json.loads(path.read_text()); cases.append(value); event("CASE", value)
    result = work / "controlled-result.json"
    if result.is_file():
        value = json.loads(result.read_text())
        event("RESULT", {key: value[key] for key in value if key != "cases"})
    telemetry = work / "host-telemetry.jsonl"
    telemetry_count = 0
    if telemetry.is_file():
        for line in telemetry.read_text().splitlines(): event("TELEMETRY", json.loads(line)); telemetry_count += 1
    event("END", {"workflow_sha": os.environ.get("GITHUB_SHA"), "baseline_source": A_SOURCE, "candidate_source": B_SOURCE,
        "fixed_schedule_cases": 16, "exported_cases": len(cases), "calibration_records": count,
        "stage_records": stage_count, "telemetry_records": telemetry_count, "profiles": 0,
        "all_records_bounded_below_bytes": 60000, "mainnet_duration_forecast": None,
        "evidence_protocol": "v6", "quality_or_performance_retries": 0,
        "telemetry_scope": "Fixed before/after boundaries only; never during a timed kernel or complete case"})


if __name__ == "__main__":
    action, root = sys.argv[1:]
    work = Path(root)
    if action == "identities": identities(work)
    elif action == "run": run(work)
    elif action == "emit": emit(work)
    else: raise SystemExit("Unknown controlled action")
