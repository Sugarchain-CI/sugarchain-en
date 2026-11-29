#!/usr/bin/env python3
"""Prepare or execute a fixed native Intel A/B comparison. Preparation does not run nodes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import time

BASELINE = "12ed17dbb76b3d260aa24a1323ad43c91628eeb6"
BASELINE_TREE = "a1c24722ca83e284a2215d7b660987aa210f5314"
CANDIDATE = "91b52b9bc3abef870b1b9f07538acbc60e1012be"
CANDIDATE_TREE = "ba4896784f8e77426617ac3b65ab14d65a6e00f0"
OLD_COMMENT = "    // Share each scheduler turn among ready callbacks without starving other tasks."
NEW_COMMENT = "    // Amortize short callback bursts while preserving the deadline for other tasks."
OLD_CAP = "    for (size_t processed{1}; processed < 8; ++processed) {"
NEW_CAP = "    for (size_t processed{1}; processed < 16; ++processed) {"
INTEL_GUARD = "#if defined(__APPLE__) && defined(__x86_64__)"
EXPECTED_PATCH_SHA = "1602cdcd34cf08ca7360f691f70a02454d31677be7a2df78ba2579cc30409cb4"
EXPECTED_FILES = {
    "src/scheduler.cpp": {"baseline_sha256": "1dc7c775cd41587826aab8693f3b21f6ae5278d33713f5b4c5ee877f3299bf0e", "candidate_sha256": "89b4a056f3dd9e452c038b02f100eb0c5fd5236386ec5cf5c8633714a73d7e70"},
    "src/test/scheduler_tests.cpp": {"baseline_sha256": "ecce3e1bfbaff0b605a8e4877bef84e31b3005e0faf2602fca9a4c18127b0991", "candidate_sha256": "35ef2d31c350890b3793b645b6822609bca4a1f2a91bc11ddeb34dd6538b26e1"},
}
FIXTURE_SHA = "93dd96da0a4cefa7895639f8aa64e10daf04b6f57b01e7299fd76e7b7bb5e1a6"
HERE = Path(__file__).resolve().parent


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, value):
    stage = path.with_suffix(path.suffix + ".tmp")
    stage.write_text(json.dumps(value, indent=2) + "\n")
    stage.replace(path)


def pin(value, size):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{" + str(size) + "}", value),
            "Invalid immutable source or digest pin")
    return value


def beneath(root, member):
    root = root.resolve(strict=True)
    path = (root / member).resolve(strict=True)
    require(path.is_relative_to(root) and path.is_file(), "Executable escapes its prepared binary root")
    return path


def validate_source_scope(pinfile, guard):
    guard_path = (pinfile.parent / guard["receipt"]).resolve(strict=True)
    patch_path = (pinfile.parent / guard["patch"]).resolve(strict=True)
    require(digest(guard_path) == pin(guard["receipt_sha256"], 64), "Reviewed scope receipt differs")
    require(digest(patch_path) == pin(guard["patch_sha256"], 64), "Reviewed product patch differs")
    require(guard["patch_sha256"] == EXPECTED_PATCH_SHA, "Unreviewed candidate patch pin")
    scope = json.loads(guard_path.read_text())
    require(scope["status"] == "passed" and scope["baseline"] == BASELINE
            and scope["baseline_tree"] == BASELINE_TREE and scope["source"] == CANDIDATE
            and scope["tree"] == CANDIDATE_TREE and scope["only_new_platform"] == "Intel macOS",
            "Scope receipt refers to different source/tree/platform")
    require(scope["product_files"] == ["src/scheduler.cpp"] and
            scope["test_files"] == ["src/test/scheduler_tests.cpp"], "Unexpected product or test paths")
    for assertion in ("deadline_stop_fifo_watermark_unchanged", "other_platforms_unchanged", "worker_candidate_changes_absent"):
        require(scope[assertion] is True, "Scope review did not preserve existing behavior")
    require(scope["files"] == EXPECTED_FILES, "Source byte identities differ from the reviewed two files")
    require(scope["patch_sha256"] == EXPECTED_PATCH_SHA, "Scope receipt patch differs")
    sections = {}
    current = None
    for line in patch_path.read_text().splitlines():
        if line.startswith("diff --git "):
            match = re.fullmatch(r"diff --git a/(.+?) b/(.+)", line)
            require(match is not None and match[1] == match[2] and match[1] in EXPECTED_FILES,
                    "Product patch changes an unexpected or renamed path")
            current = match[1]
            require(current not in sections, "Repeated patch section")
            sections[current] = {"removed": [], "added": [], "context": []}
        elif line.startswith("--- ") or line.startswith("+++ "):
            continue
        elif line.startswith("-"):
            require(current is not None, "Change before a reviewed file section")
            sections[current]["removed"].append(line[1:])
        elif line.startswith("+"):
            require(current is not None, "Change before a reviewed file section")
            sections[current]["added"].append(line[1:])
        elif line.startswith(" ") and current is not None:
            sections[current]["context"].append(line[1:])
    require(set(sections) == set(EXPECTED_FILES), "Patch must change exactly the reviewed two files")
    product = sections["src/scheduler.cpp"]
    require(product["removed"] == [OLD_COMMENT, OLD_CAP] and product["added"] == [NEW_COMMENT, NEW_CAP],
            "Product change must be exactly the reviewed Intel callback cap8-to16 and comment")
    require(INTEL_GUARD in product["context"] and
            "        if (std::chrono::steady_clock::now() >= deadline || m_scheduler.StopRequested()) break;" in product["context"],
            "Existing Intel guard/deadline/stop context differs")
    test = sections["src/test/scheduler_tests.cpp"]
    require(not test["removed"] and INTEL_GUARD in test["context"], "Test must be an addition inside the existing Intel guard")
    require(test["added"][0] == "BOOST_AUTO_TEST_CASE(serial_callbacks_yield_to_ready_scheduler_tasks)" and
            len(test["added"]) == 41 and not any(x.startswith("#") for x in test["added"]),
            "Unexpected test addition or preprocessor scope")
    return scope


def validate(args):
    pins = json.loads(args.pins.read_text())
    variants = pins["variants"]
    require(variants["A"]["source"] == BASELINE, "A must be a fresh build of current En.12 source")
    require(variants["A"]["tree"] == BASELINE_TREE, "Baseline tree changed")
    require(variants["B"]["source"] == CANDIDATE and variants["B"]["tree"] == CANDIDATE_TREE, "Candidate source/tree changed")
    required = {"compiler", "sdk_sha256", "dependencies_sha256", "optimization", "link_flags", "deployment_target", "qt_profile"}
    profile_a, profile_b = (variants[v]["build_profile"] for v in ("A", "B"))
    require(required.issubset(profile_a) and all(profile_a[k] for k in required), "Incomplete compiler/build identity")
    require(profile_a == profile_b, "Baseline and candidate must have identical build settings and tool inputs")
    validate_source_scope(args.pins, pins["source_scope"])
    resolved = {}
    for name, root in (("A", args.baseline_bin), ("B", args.candidate_bin)):
        v = variants[name]
        pin(v["source"], 40)
        pin(v["tree"], 40)
        resolved[name] = {}
        for mode in ("cli", "gui"):
            entry = v[mode]
            executable = beneath(root, entry["member"])
            require(digest(executable) == pin(entry["executable_sha256"], 64), "Executable identity differs")
            archive = beneath(root, entry["archive"])
            require(digest(archive) == pin(entry["archive_sha256"], 64), "Build archive identity differs")
            if mode == "gui":
                app = next((x for x in executable.parents if x.name.endswith(".app")), None)
                require(app is not None, "Use the packaged native Cocoa app, not an unbundled GUI")
                subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True, capture_output=True)
            else:
                subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(executable)], check=True, capture_output=True)
            resolved[name][mode] = executable
    sender = args.sender_bin.resolve(strict=True)
    require(pins["sender"]["source"] == BASELINE and pins["sender"]["label"] == "v31.1.2-en.12",
            "The fixed sender must be the separately pinned published En.12 daemon")
    require(digest(sender) == pin(pins["sender"]["executable_sha256"], 64), "Published sender executable differs")
    pin(pins["sender"]["archive_sha256"], 64)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(sender)], check=True, capture_output=True)
    require(digest(args.fixture) == FIXTURE_SHA, "Regtest100k fixture changed")
    return pins, resolved, sender


def schedule():
    rows = []
    for pair in range(1, 5):
        for mode in (("cli", "gui") if pair % 2 else ("gui", "cli")):
            for variant in (("A", "B") if pair % 2 else ("B", "A")):
                rows.append({"pair": pair, "interface": mode, "variant": variant,
                             "case": f"pair-{pair:02}-{mode}-{variant}"})
    return rows


def clean(case):
    states = list(case.get("cleanup", {}).values())
    return len(states) == 2 and all(x.get("rpc_ack") and not x.get("forced") and x.get("reaped")
        and x.get("returncode") == 0 and x.get("clean_shutdown") and not x.get("errors") for x in states)


def compact(case):
    timing = case.get("timing", {})
    phases = {k: timing[k]["seconds_since_launch"] for k in ("first_rpc", "presync", "first_full_headers", "endpoint") if k in timing}
    result = {"status": case.get("status", "missing"), "phases": phases, "clean_stop": clean(case),
              "two_header_passes_verified": case.get("two_header_passes_verified", False),
              "tip_proof": case.get("tip_proof"), "verifychain": case.get("verifychain"), "utxo": case.get("utxo"),
              "process_resources": case.get("process_resources"), "error": case.get("error"),
              "observations": {k: timing[k] for k in ("first_rpc", "presync", "first_full_headers", "endpoint", "final_peer") if k in timing},
              "launch_utc_ns": timing.get("launch_utc_ns"), "info_log": case.get("info_log"),
              "cleanup": case.get("cleanup"),
              "resource_counter_semantics": "CPU and task-attributed disk counters cover receiver lifecycle through endpoint; endpoint resident/footprint values are not peak memory."}
    if "endpoint" in phases and "first_rpc" in phases and "first_full_headers" in phases:
        result["seconds"] = phases["endpoint"]
        result["phase_durations"] = {"startup": phases["first_rpc"],
            "first_rpc_to_full_headers": phases["first_full_headers"] - phases["first_rpc"],
            "full_headers_to_endpoint": phases["endpoint"] - phases["first_full_headers"]}
    if "profile" in case:
        result["profile"] = {k: v for k, v in case["profile"].items() if k != "call_graph_excerpt"}
    # No pending-callback value is invented if the binary does not expose it.
    result["peak_pending_callbacks"] = case.get("peak_pending_callbacks")
    return result


def analyze(rows):
    result = {}
    for mode in ("cli", "gui"):
        members = [x for x in rows if x["interface"] == mode and x.get("scored") is True and x.get("profiled") is False]
        values = {v: [x["seconds"] for x in members if x["variant"] == v and x["status"] == "passed"] for v in ("A", "B")}
        valid = (len(members) == 8 and all(len(values[v]) == 4 for v in ("A", "B"))
                 and all(x["status"] == "passed" for x in members)
                 and all(len([x for x in members if x["pair"] == n]) == 2 and
                         {x["variant"] for x in members if x["pair"] == n} == {"A", "B"}
                         for n in range(1, 5)))
        entry = {"qualified": valid, "all_scored_seconds": values}
        if valid:
            medians = {v: statistics.median(values[v]) for v in ("A", "B")}
            pairs = []
            for number in range(1, 5):
                pair = {x["variant"]: x["seconds"] for x in members if x["pair"] == number}
                pairs.append({"pair": number, **pair, "duration_reduction_percent": 100 * (1 - pair["B"] / pair["A"])})
            entry.update(median_seconds=medians, duration_reduction_percent=100 * (1 - medians["B"] / medians["A"]), pairs=pairs)
        result[mode] = entry
    return result


def run_one(args, pins, paths, sender, row, profiled=False):
    variant, mode = row["variant"], row["interface"]
    identity = pins["variants"][variant]
    work = args.output / row["case"]
    cmd = [sys.executable, "-B", str(HERE / "regtest-native-ab.py"),
        "--common", str(HERE / "en8-regtest-presync.py"), "--resources", str(HERE / "resource_metrics.py"),
        "--sender", str(sender), "--receiver", str(paths[variant][mode]),
        "--fixture", str(args.fixture.resolve()), "--fixture-info", str(args.fixture_info.resolve()),
        "--work-dir", str(work), "--platform", "macos", "--arch", "x86_64", "--trials", "1",
        "--archive-sha256", identity[mode]["archive_sha256"],
        "--runtime-label", identity["label"], "--runtime-source", identity["source"], "--runtime-tree", identity["tree"],
        "--sender-runtime-source", pins["sender"]["source"],
        "--sender-sha256", pins["sender"]["executable_sha256"],
        "--receiver-sha256", identity[mode]["executable_sha256"], "--trial-seconds", "300"]
    if mode == "gui":
        cmd += ["--gui", "--gui-arg=-choosedatadir=0"]
    if profiled:
        cmd += ["--profiler", str(HERE / "sample-owned-macos.py")]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "QT_", "XDG_"))}
    isolated_home = args.output / (row["case"] + "-home")
    isolated_home.mkdir(mode=0o700)
    env.update(HOME=str(isolated_home), CFFIXED_USER_HOME=str(isolated_home), QT_QPA_PLATFORM="cocoa")
    with (args.output / (row["case"] + "-driver.log")).open("wb") as log:
        finished = subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
    receipt = json.loads((work / "result.json").read_text())
    require(len(receipt.get("cases", [])) == 1, "Harness returned no unique trial; stop before starting other processes")
    case = receipt["cases"][0]
    require(receipt.get("profiled") is profiled, "Harness profiling mode differs from scoring designation")
    require(profiled or "profile" not in case, "A sampled case cannot contribute to scored timings")
    result = {**row, **compact(case), "profiled": profiled, "scored": not profiled,
              "driver_exit_code": finished.returncode, "receipt": str(work / "result.json")}
    if receipt.get("status") != "passed" or finished.returncode:
        result["status"] = "failed"
    save(args.output / (row["case"] + "-compact.json"), result)
    print("INTEL_AB_CASE_JSON=" + json.dumps(result, separators=(",", ":")), flush=True)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline-bin", "candidate-bin", "sender-bin", "pins", "fixture", "fixture-info", "output"):
        ap.add_argument("--" + name, type=Path, required=True)
    ap.add_argument("--execute", action="store_true", help="Run only after the coordinating agent has obtained native execution authorization")
    ap.add_argument("--profiles", choices=("none", "gui", "both"), default="gui")
    args = ap.parse_args()
    rows = schedule()
    if not args.execute:
        print(json.dumps({"status": "prepared_only", "native_execution_started": False, "scored_trials": len(rows),
                          "profiles": args.profiles, "required_pins": str(args.pins), "schedule": rows}, indent=2))
        return 0
    require(platform.system() == "Darwin" and platform.machine() == "x86_64", "Native Intel macOS required; no emulation")
    require(args.output.is_absolute() and not args.output.exists(), "Use an unused absolute owned output directory")
    translated = subprocess.run(["/usr/sbin/sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True)
    require(translated.stdout.strip() != "1", "Translated execution is not allowed")
    pins, paths, sender = validate(args)
    args.output.mkdir(mode=0o700)
    report = {"schema": 1, "status": "running", "baseline_source": BASELINE,
              "candidate_source": pins["variants"]["B"]["source"], "pins_sha256": digest(args.pins),
              "scored": [], "unscored_profiles": [], "mainnet_projection": None,
              "host": {"platform": platform.platform(), "architecture": platform.machine(),
                       "logical_cpus": os.cpu_count(), "runner_image": os.environ.get("ImageVersion"),
                       "runner": os.environ.get("RUNNER_NAME"), "run_id": os.environ.get("GITHUB_RUN_ID"),
                       "native_translation_probe": translated.stdout.strip(),
                       "free_disk_bytes_at_start": shutil.disk_usage(args.output.parent).free}}
    try:
        save(args.output / "summary.json", report)
        for row in rows:
            report["scored"].append(run_one(args, pins, paths, sender, row))
            require(report["scored"][-1]["clean_stop"], "Unverified owned-node cleanup; no next trial will launch")
            save(args.output / "summary.json", report)
        report["comparison"] = analyze(report["scored"])
        for mode in (() if args.profiles == "none" else ("gui",) if args.profiles == "gui" else ("cli", "gui")):
            for variant in ("A", "B"):
                row = {"variant": variant, "interface": mode, "case": f"unscored-profile-{mode}-{variant}"}
                report["unscored_profiles"].append(run_one(args, pins, paths, sender, row, profiled=True))
                require(report["unscored_profiles"][-1]["clean_stop"], "Unverified owned-node cleanup; no next profile will launch")
                print("INTEL_AB_PROFILE_JSON=" + json.dumps(report["unscored_profiles"][-1].get("profile"), separators=(",", ":")), flush=True)
                save(args.output / "summary.json", report)
        report["status"] = "passed" if all(x["status"] == "passed" for x in report["scored"] + report["unscored_profiles"]) else "failed"
    except Exception as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        report["comparison"] = analyze(report["scored"])
        save(args.output / "summary.json", report)
        small = {k: v for k, v in report.items() if k not in ("scored", "unscored_profiles")}
        small["trials"] = [{k: r.get(k) for k in ("case", "status", "seconds", "phase_durations", "peak_pending_callbacks")} for r in report["scored"]]
        save(args.output / "small-result.json", small)
        print("INTEL_AB_RESULT_JSON=" + json.dumps(small, separators=(",", ":")), flush=True)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
