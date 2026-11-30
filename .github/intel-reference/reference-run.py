#!/usr/bin/env python3
"""Run a fixed current-source reference; no A/B or Mainnet-hour claim."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from native_inputs import digest, require, write
from normal_receipts import clean, compact

HERE = Path(__file__).resolve().parent
SOURCE = "fc120c0a412a7a6d142483a124a1b8f8f267e1ef"
TREE = "6409cda74f74b174b1b5aab64475e6f6629fda58"
SENDER_SOURCE = "12ed17dbb76b3d260aa24a1323ad43c91628eeb6"
SENDER_SHA = "3ad355587749716c2aa38bc4747e0a31ec044515087b9b4d22b5d2f0e2a4bdd0"
SENDER_ARCHIVE_SHA = "af0509f58fdd1cb4b4ab01c36d70694ded68ee27d3c620bc7145b2b020bcc742"
CALIBRATOR_SHA = "6eb94aa8c82c824d53a51fae43874622fe04695119b0426722b51f90b0f909b4"


def identities(work):
    sender = work / "sender/sugarchain-en-31.1.2-macos-x86_64-cli/bin/sugarchaind"
    require(digest(sender) == SENDER_SHA and digest(work / "sender.tar.gz") == SENDER_ARCHIVE_SHA, "Fixed sender differs")
    require(digest(HERE / "calibration/cpu-calibrator-macos-x86_64") == CALIBRATOR_SHA, "Calibrator test executable differs")
    shipping = json.loads((work / "shipping-identities.json").read_text())
    profile = json.loads((work / "profile-identity.json").read_text())
    require(shipping["source"] == SOURCE and shipping["tree"] == TREE and shipping["scored_binaries_resigned"] is False,
            "Exact shipping receipt is missing")
    pins = {"source": SOURCE, "tree": TREE, "sender": str(sender), "sender_sha256": SENDER_SHA}
    for mode in ("cli", "gui"):
        entry = shipping[mode]
        require(digest(Path(entry["path"])) == entry["sha256"], "Shipping executable changed")
        pins[mode] = {"path": entry["path"], "sha256": entry["sha256"],
                      "archive_sha256": digest(work / "packet" / entry["archive"])}
    pins["gui_profile"] = {"path": profile["path"], "sha256": profile["sha256"], "archive_sha256": profile["archive_sha256"]}
    require(profile["source"] == SOURCE and Path(profile["path"]).resolve() != Path(pins["gui"]["path"]).resolve(),
            "Profile app must be separate from scored shipping app")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(sender)], check=True, capture_output=True)
    write(work / "runtime-pins.json", pins)


def one(work, pins, mode, name, profiled=False):
    receiver = pins["gui_profile" if profiled else mode]
    require(digest(Path(receiver["path"])) == receiver["sha256"], "Receiver bytes changed before launch")
    isolated = work / (name + "-home")
    isolated.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "QT_", "XDG_"))}
    env.update(HOME=str(isolated), CFFIXED_USER_HOME=str(isolated), QT_QPA_PLATFORM="cocoa")
    command = [sys.executable, "-B", str(HERE / "frozen/regtest-native-ab.py"),
        "--common", str(HERE / "frozen/en8-regtest-presync.py"), "--resources", str(HERE / "frozen/resource_metrics.py"),
        "--sender", pins["sender"], "--receiver", receiver["path"],
        "--fixture", str(work / "regtest-100000.dat"), "--fixture-info", str(HERE / "fixture/fixture-info.json"),
        "--work-dir", str(work / name), "--platform", "macos", "--arch", "x86_64", "--trials", "1", "--trial-seconds", "300",
        "--archive-sha256", receiver["archive_sha256"], "--runtime-label", "shipping-cross-llvm19-native-reference",
        "--runtime-source", SOURCE, "--runtime-tree", TREE, "--sender-runtime-source", SENDER_SOURCE,
        "--sender-sha256", SENDER_SHA, "--receiver-sha256", receiver["sha256"],
        "--message-probe", str(HERE / "message_thread_macos.py")]
    if mode == "gui": command += ["--gui", "--gui-arg=-choosedatadir=0"]
    if profiled: command += ["--profiler", str(HERE / "frozen/sample-owned-macos.py")]
    with (work / "logs" / (name + ".log")).open("wb") as log:
        finished = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
    require(digest(Path(receiver["path"])) == receiver["sha256"], "Receiver bytes changed during case")
    receipt = json.loads((work / name / "result.json").read_text())
    require(len(receipt.get("cases", [])) == 1, "Missing unique case; stop before another launch")
    case = receipt["cases"][0]
    result = {"name": name, "interface": mode, "profiled": profiled, "scored": not profiled,
              "exit_code": finished.returncode, **compact(case),
              "timing": case.get("timing"),
              "message_handler_user_cpu": case.get("message_handler_user_cpu")}
    write(work / (name + "-compact.json"), result)
    print("INTEL_REFERENCE_CASE_JSON=" + json.dumps(result, separators=(",", ":")), flush=True)
    require(clean(case), "Unverified owned-node cleanup; no next case")
    require(finished.returncode == 0 and receipt.get("status") == "passed" and receipt.get("profiled") is profiled,
            "Normal correctness/profiling gates did not pass")
    require(case.get("two_header_passes_verified") is True, "Missing normal PRESYNC proof")
    return result


def run(work, profiles=False):
    pins = json.loads((work / "runtime-pins.json").read_text())
    path = work / "reference-result.json"
    report = json.loads(path.read_text()) if profiles else {
        "status": "running", "kind": "exact-shipping-native-reference", "product_compiler": "cross LLVM19.1.7 O3 ThinLTO", "scored_shipping_bytes": True, "source": SOURCE, "tree": TREE,
        "reference_cases": [], "profiles": [], "comparison": None, "mainnet_hours": None,
        "hardware_adjusted_index": None, "model_application": "offline, under the separately frozen hardware policy"}
    try:
        if profiles:
            for index in (1, 2):
                report["profiles"].append(one(work, pins, "gui", "unscored-gui-profile-" + str(index), True))
                write(path, report)
            report["status"] = "passed"
        else:
            for index in range(1, 5):
                for mode in (("cli", "gui") if index % 2 else ("gui", "cli")):
                    report["reference_cases"].append(one(work, pins, mode, f"reference-{index:02}-{mode}"))
                    write(path, report)
            report["timing"] = {}
            for mode in ("cli", "gui"):
                values = [case["seconds"] for case in report["reference_cases"] if case["interface"] == mode]
                require(len(values) == 4, "Reference schedule incomplete")
                report["timing"][mode] = {"all_seconds": values, "median_seconds": statistics.median(values),
                    "min_seconds": min(values), "max_seconds": max(values), "outliers_removed": 0}
            report["status"] = "reference-passed"
    except Exception as exc:
        report.update(status="failed", error=type(exc).__name__ + ": " + str(exc))
        raise
    finally:
        write(path, report)


def emit(work):
    evidence = ["host.json", "thread-api-evidence.json", "calibrator-verified.json", "packet-verification.json", "shipping-build-profile.json", "shipping-identities.json", "test-identity.json", "profile-identity.json", "unit-discovery.json", "unit-results.json",
                "runtime-pins.json", "reference-result.json"]
    for name in evidence:
        path = work / name
        if path.is_file():
            try: value = json.loads(path.read_text())
            except ValueError: value = {"parse_error": True, "tail": path.read_text(errors="replace")[-1000:]}
            print("INTEL_REFERENCE_EVIDENCE_JSON=" + json.dumps({"file": name, "value": value}, separators=(",", ":")))
    for name in ("thread-api-selftest", "calibrator-kat", "calibration-before", "calibration-after"):
        path = work / "logs" / (name + ".log")
        if path.is_file():
            try: value = json.loads(path.read_text())
            except ValueError: value = {"invalid_json_tail": path.read_text(errors="replace")[-2000:]}
            print("INTEL_REFERENCE_PROBE_JSON=" + json.dumps({"probe": name, "value": value}, separators=(",", ":")))
    stages = work / "stages.jsonl"
    if stages.is_file():
        for line in stages.read_text().splitlines(): print("INTEL_REFERENCE_STAGE_JSON=" + line)
    for path in sorted(work.glob("*-compact.json")):
        try: value = json.loads(path.read_text())
        except ValueError: value = {"path": path.name, "parse_error": True}
        print("INTEL_REFERENCE_CASE_JSON=" + json.dumps(value, separators=(",", ":")))
    verified, result = work / "calibrator-verified.json", work / "reference-result.json"
    if verified.is_file() and result.is_file() and all((work / "logs" / (phase + ".log")).is_file() for phase in ("calibration-before", "calibration-after")):
        try:
            build = json.loads(verified.read_text())["qualified_build"]
            calibration = {"build": build}
            observed = digest(HERE / "calibration/cpu-calibrator-macos-x86_64")
            for key, phase in (("pre", "calibration-before"), ("post", "calibration-after")):
                calibration[key] = {"observed_binary_sha256": observed, "result": json.loads((work / "logs" / (phase + ".log")).read_text())}
            cases = json.loads(result.read_text())["reference_cases"]
            for mode in ("cli", "gui"):
                host_input = {"calibration": calibration, "cases": [case for case in cases if case["interface"] == mode]}
                write(work / ("hardware-input-" + mode + ".json"), host_input)
                print("INTEL_REFERENCE_HARDWARE_INPUT_JSON=" + json.dumps({"interface": mode, "host": host_input}, separators=(",", ":")))
        except Exception as exc:
            print("INTEL_REFERENCE_HARDWARE_INPUT_ERROR=" + json.dumps({"error": type(exc).__name__ + ": " + str(exc)}))
    for path in sorted(work.glob("unscored-gui-profile-*/**/receiver-sample.txt"))[:2]:
        raw = path.read_bytes(); limit = 4 * 1024 * 1024; marker = b"\n[EXPLICITLY TRUNCATED]\n"
        exported = raw if len(raw) <= limit else raw[:limit - 65536 - len(marker)] + marker + raw[-65536:]
        print("INTEL_REFERENCE_SAMPLE_JSON=" + json.dumps({"path": str(path.relative_to(work)), "original_bytes": len(raw),
            "sha256": digest(path), "exported_bytes": len(exported), "truncated": len(raw) > limit}, separators=(",", ":")))
        print("INTEL_REFERENCE_SAMPLE_BEGIN " + str(path.relative_to(work)))
        print(exported.decode("utf-8", errors="replace"))
        print("INTEL_REFERENCE_SAMPLE_END")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
            output.write("# Exact-shipping Intel reference\n\nExact cross-LLVM19 shipping CLI and GUI measured natively. Separate symbol app profiles are unscored. No Mainnet-hour claim or A/B comparison.\n")


if __name__ == "__main__":
    action, root = sys.argv[1:]; work = Path(root)
    if action == "identities": identities(work)
    elif action == "reference": run(work)
    elif action == "profiles": run(work, True)
    elif action == "emit": emit(work)
    else: raise SystemExit("Unknown action")
