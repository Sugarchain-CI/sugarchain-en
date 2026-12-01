#!/usr/bin/env python3
"""Verify one current-source native Intel reference without modelled speed claims."""
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
from native_inputs import command, digest, qt_inventory, require, tree_identity, write

SOURCE = '7e06690dbb717508324870a80b7272f565aa4aff'
TREE = '0cdea54941b162d86ce93577fc61535aa74a62d4'
UNITS = {
    "tests-validationinterface": "validationinterface_tests:blockmanager_tests",
    "tests-scheduler": "scheduler_tests",
    "tests-yield": "scheduler_tests/serial_callbacks_yield_to_ready_scheduler_tasks",
    "tests-blocked-wake": "scheduler_tests/scheduler_wakes_other_worker_while_callback_blocked",
    "tests-exception-stop": "scheduler_tests/serial_callbacks_resume_after_exception_and_stop",
    "tests-message-wakes": 'net_tests/message_handler_pending_wakes_are_latched:net_tests/message_handler_signal_wakes_and_interrupts:net_tests/message_batches_bound_work_and_respect_termination:net_tests/accepted_peer_wakes_message_handler',
    "tests-getdata-lock-scope": "net_tests/sendmessages_getdata_reservations_and_socket_lock_scope",
}
NEW_UNIT_CASES = {'scheduler_idle_spin_dispatches_enqueued_work': 'tests-scheduler', 'scheduler_idle_spin_wait_registration_handoff': 'tests-scheduler', 'scheduler_idle_spin_future_head_and_mock_forward': 'tests-scheduler', 'scheduler_idle_spin_future_deadline_not_early': 'tests-scheduler', 'scheduler_idle_spin_stop_and_drain': 'tests-scheduler', 'scheduler_idle_spin_budget_expires_to_wait': 'tests-scheduler', 'scheduler_idle_spin_exception_accounting': 'tests-scheduler', 'scheduler_idle_spin_preserves_other_worker_wakeup': 'tests-scheduler', 'message_handler_pending_wakes_are_latched': 'tests-message-wakes', 'message_handler_signal_wakes_and_interrupts': 'tests-message-wakes', 'message_batches_bound_work_and_respect_termination': 'tests-message-wakes', 'accepted_peer_wakes_message_handler': 'tests-message-wakes', 'buffered_write_exception_is_sticky': 'tests-validationinterface', 'buffered_large_record_is_readable': 'tests-validationinterface'}
NEW_UNIT_CASES["sendmessages_getdata_reservations_and_socket_lock_scope"] = "tests-getdata-lock-scope"


def source_identity(work):
    root = work / "source"
    require(command("git", "-C", str(root), "rev-parse", "HEAD") == SOURCE, "Source SHA differs")
    require(command("git", "-C", str(root), "rev-parse", "HEAD^{tree}") == TREE, "Source tree differs")
    require(not command("git", "-C", str(root), "status", "--porcelain", "--untracked-files=normal"), "Source is dirty")
    write(work / "source-identity.json", {"source": SOURCE, "tree": TREE, "status": "passed", "product_edits": False})


def host(work):
    require(platform.system() == "Darwin" and platform.machine() == "x86_64", "Native Intel Mac required")
    result = {"platform": platform.platform(), "sw_vers": command("/usr/bin/sw_vers"),
              "kernel_release": platform.release(), "kernel_version": command("/usr/bin/uname", "-v"),
              "run_id": os.environ.get("GITHUB_RUN_ID"), "runner_image": os.environ.get("ImageVersion"),
              "free_disk_bytes": shutil.disk_usage(work).free, "sysctl": {}}
    for key in ("hw.model", "machdep.cpu.brand_string", "hw.logicalcpu", "hw.physicalcpu", "hw.memsize", "sysctl.proc_translated"):
        response = subprocess.run(["/usr/sbin/sysctl", "-n", key], text=True, capture_output=True)
        result["sysctl"][key] = {"value": response.stdout.strip(), "returncode": response.returncode,
                                 "error": response.stderr.strip()[:160] if response.returncode else None}
    require(result["sysctl"]["sysctl.proc_translated"]["value"] != "1", "Translated execution is forbidden")
    write(work / "host.json", result)


def inputs(work, sdk, prefix, cc, cxx):
    qt_inventory(work, prefix)
    sdk_id, dependencies = tree_identity(sdk), tree_identity(prefix)
    write(work / "build-profile.json", {"source": SOURCE, "tree": TREE,
          "compiler": command(str(cxx), "--version"), "compiler_sha256": digest(cxx),
          "c_compiler_sha256": digest(cc), "sdk": sdk_id, "dependencies": dependencies,
          "optimization": "O3; ThinLTO; no added debug or instrumentation flags",
          "minimum_macos": "14.0", "qt": "static Qt6.8.3; native Cocoa; full function symbols",
          "compile_jobs": 2, "link_pool": 1,
          "limitation": "Fresh native Xcode build; source identity matches En.13, but published packages may use a different cross compiler."})


def verify_build(work, prefix, configured_only=False):
    source_identity(work)
    build = work / "build"
    required = {"src/init.cpp", "src/scheduler.cpp", "src/validationinterface.cpp", "src/validation.cpp", "src/qt/bitcoin.cpp"}
    seen = set()
    for entry in json.loads((build / "compile_commands.json").read_text()):
        try:
            relative = Path(entry["file"]).relative_to(work / "source").as_posix()
        except ValueError:
            continue
        if relative in required:
            flags = entry.get("arguments") or shlex.split(entry["command"])
            require("-O3" in flags and "-flto=thin" in flags, "O3/ThinLTO missing")
            require(any(re.fullmatch(r"-mmacosx?-version-min=14\.0(?:\.0)?", flag) for flag in flags), "macOS14 minimum missing")
            seen.add(relative)
    require(seen == required and "pool = link" in (build / "build.ninja").read_text(), "Incomplete compile/link profile")
    profile = json.loads((work / "build-profile.json").read_text())
    require(tree_identity(prefix)["sha256"] == profile["dependencies"]["sha256"], "Dependency prefix changed")
    if not configured_only:
        require('#define BUILD_GIT_COMMIT "' + SOURCE[:12] + '"' in (build / "src/bitcoin-build-info.h").read_text(), "Build identity is stale")
    write(work / ("configure-verified.json" if configured_only else "build-verified.json"), {"status": "passed", "sources": sorted(seen)})


def discover(work, binary):
    response = subprocess.run([str(binary), "--list_content"], text=True, capture_output=True)
    require(response.returncode == 0, "Unit discovery failed")
    content = response.stdout + response.stderr
    (work / "unit-discovery-full.log").write_text(content)
    names = {name.rsplit("/", 1)[-1] for selector in UNITS.values() for name in selector.split(":")} | set(NEW_UNIT_CASES)
    require(all(len(re.findall(r"^\s*" + re.escape(name) + r"\*\s*$", content, re.MULTILINE)) == 1 for name in names),
            "A required enabled unit is absent")
    write(work / "unit-discovery.json", {"status": "passed", "required_names": sorted(names), "exit_code": response.returncode})


def units(work):
    stages = [json.loads(line) for line in (work / "stages.jsonl").read_text().splitlines()]
    selected = [row for row in stages if row["stage"] in UNITS]
    require(len(selected) == len(UNITS) and {row["stage"] for row in selected} == set(UNITS), "Missing or duplicated unit exit receipts")
    require(all(row["exit_code"] == 0 and "--run_test=" + UNITS[row["stage"]] in row["argv"] for row in selected), "A unit failed or used the wrong filter")
    require(json.loads((work / "unit-discovery.json").read_text())["status"] == "passed", "Unit discovery did not pass")
    covered = {}
    for name, stage in NEW_UNIT_CASES.items():
        content = (work / "logs" / (stage + ".log")).read_text()
        counts = {phase: len(re.findall(r'\b' + phase + r' test case "' + re.escape(name) + r'"', content))
                  for phase in ("Entering", "Leaving")}
        require(counts == {"Entering": 1, "Leaving": 1}, "A new enabled unit was not completed exactly once: " + name)
        covered[name] = {"stage": stage, **counts}
    write(work / "unit-results.json", {"status": "passed", "required_invocations": selected,
          "new_coalescing_cases_completed": covered})


def calibrator_inputs(work, directory):
    provenance = json.loads((directory / "cpu-calibrator-macos-x86_64.provenance.json").read_text())
    vectors = json.loads((directory / "known-answer-vectors.json").read_text())
    build = json.loads((directory / "cpu-calibrator-macos-x86_64.build.json").read_text())
    require(provenance["compiler_core_version"] == "19.1.7", "Independent calibrator compiler differs")
    require(digest(directory / "cpu-calibrator.cpp") == vectors["source_sha256"] == provenance["source_sha256"] ==
            "59fe3c1b439391c912b42685632457d3222e4f34a5ea905cbd47f8b7d1585d00", "Calibrator source changed")
    require(digest(directory / "cpu-calibrator-macos-x86_64") == provenance["binary_sha256"] ==
            "6eb94aa8c82c824d53a51fae43874622fe04695119b0426722b51f90b0f909b4", "Calibrator executable changed")
    require(build["compiler_core_version"] == "19.1.7" and build["calibration_build_qualified"] is True,
            "Calibrator build profile is not qualified")
    require(all(flag in build["command"] for flag in ["-std=c++17", "-O2", "-fno-lto", "-march=x86-64", "-mtune=generic"]),
            "Fixed calibrator compiler flags differ")
    write(work / "calibrator-inputs.json", {"status": "passed", "provenance": provenance, "build": build,
          "native_execution": "pending KAT; compiler qualification does not imply native runtime success"})
    return provenance, vectors


def calibrator(work, directory):
    provenance, vectors = calibrator_inputs(work, directory)
    kat = json.loads((work / "logs/calibrator-kat.log").read_text())
    require(kat["kat"] == "passed" and kat["vectors"] == vectors["vectors"], "Native calibrator KAT failed")
    write(work / "calibrator-verified.json", {"status": "passed", "native_KAT": kat, "provenance": provenance,
          "qualified_build": {"source_sha256": provenance["source_sha256"], "compiler_core_version": "19.1.7",
                              "calibration_build_qualified": True, "binary_sha256": provenance["binary_sha256"]},
          "compiler_scope": "Calibrator and exact shipping product cross-built with frozen Clang19. Native execution; no emulation."})


def thread_abi(work):
    abi = json.loads((work / "logs/thread-api-abi.log").read_text())
    require(abi == {"bytes": 112, "user_offset": 0, "system_offset": 8, "name_offset": 48, "id64_flavor": 15}, "SDK thread ABI differs")
    sanity = json.loads((work / "logs/thread-api-selftest.log").read_text())
    require(sanity["status"] == "passed" and sanity["counter_unit"] == "ns", "Native thread counter sanity failed")
    write(work / "thread-api-evidence.json", {"status": "passed", "SDK_ABI": abi, "native_identity_unit_sanity": sanity,
          "list_ids_API": "PROC_PIDLISTTHREADIDS(28), verified against pthread_threadid_np",
          "thread_info_API": "PROC_PIDTHREADID64INFO(15)", "time_unit": "nanoseconds; no Mach timebase conversion",
          "USER_separation_source_proof": {"tag": "xnu-11417.140.69", "architecture": "x86_64",
              "source_config_PRECISE_USER_KERNEL_TIME": 1,
              "source_config_sha256": "4e832679f7901f4051853e22b0463723f99848e95d240601869d0d62353af2dc",
              "runtime_kernel_version_recorded_in": "host.json"},
          "primary_sources": ["https://github.com/apple-oss-distributions/xnu/blob/xnu-11417.140.69/osfmk/kern/bsd_kern.c",
                              "https://github.com/apple-oss-distributions/xnu/blob/xnu-11417.140.69/osfmk/mach/thread_info.h",
                              "https://github.com/apple-oss-distributions/xnu/blob/xnu-11417.140.69/bsd/kern/proc_info.c"]})


if __name__ == "__main__":
    action, root, *args = sys.argv[1:]
    work = Path(root)
    if action == "host": host(work)
    elif action == "source": source_identity(work)
    elif action == "inputs": inputs(work, *map(Path, args))
    elif action in ("verify-config", "verify-build"): verify_build(work, Path(args[0]), action == "verify-config")
    elif action == "discover": discover(work, Path(args[0]))
    elif action == "units": units(work)
    elif action == "calibrator": calibrator(work, Path(args[0]))
    elif action == "calibrator-inputs": calibrator_inputs(work, Path(args[0]))
    elif action == "thread-abi": thread_abi(work)
    else: raise SystemExit("Unknown action")
