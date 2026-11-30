"""Execute the predeclared native Windows32case A/B protocol without retries."""
import argparse
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import winreg

PAIR_ORDERS = ("AB", "BA", "BA", "AB")
GROUPS = (("ucrt", "cli"), ("ucrt", "gui"), ("msvcrt", "cli"), ("msvcrt", "gui"))
SOURCE_ATTESTATION_SHA = "1de7612b5baec8a952fdc8322d3e79b2e6594cb5dbb96739c4bde5e0b3bac9e0"
SOURCES = {"A": "4972fa975359436dae815a7214fc6a4eb66c0859", "B": "d02fb439371bcbafd957e8bc4426dc1bfc24fae4"}
FOCUSED_SHA = "ffbd8023ac7b3d5f56c642b26f5056e0ee6bc2747e5226da05e181d134f6f633"
INPUT_PINS = {"normal-regtest-message-probe.py": "4b1edf74b9ae26fb222d363d29686d2c802bb66afe5cd28cb45124ef03937f33",
              "probe-thread-v2.py": "b381dcb37c5c486f617d8c6ad69fac7b7ee61794fc7ff42a32d96918b5703af2",
              "cpu-calibrator-ucrt.exe": "0f31ed36010ac5bc913915be5075df89b8717a412f161a94a440a6fef512e1e1"}
REGTEST_KEY = r"Software\Sugarchain\Sugarchain En-regtest"
BASE_KEY = r"Software\Sugarchain\Sugarchain En"
FREE_FLOOR = 2 * 1024**3


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, value):
    stage = path.with_suffix(path.suffix + ".tmp")
    stage.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    stage.replace(path)


def owned(path, root, exists=True):
    lexical = Path(os.path.abspath(path))
    require(lexical.is_relative_to(root) and lexical != root, "Path is outside the exact task-owned root")
    current = lexical
    while current != root:
        require(not current.is_symlink() and not current.is_junction(), "Owned path is a link or junction")
        current = current.parent
    path = lexical.resolve(strict=exists)
    require(path.is_relative_to(root), "Resolved path escaped owned root")
    return path


def registry_snapshot(key_name):
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name, 0, winreg.KEY_READ)
    except FileNotFoundError:
        return dict(exists=False)
    def collect(key):
        values, children = [], []
        for index in range(winreg.QueryInfoKey(key)[1]):
            name, value, kind = winreg.EnumValue(key, index)
            values.append((name, kind, value.hex() if isinstance(value, bytes) else value))
        for index in range(winreg.QueryInfoKey(key)[0]):
            name = winreg.EnumKey(key, index)
            with winreg.OpenKey(key, name) as child:
                children.append((name, collect(child)))
        return sorted(values), sorted(children)
    with key:
        data = collect(key)
    return dict(exists=True, sha256=hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest())


def delete_created_registry(key_name):
    require(key_name == REGTEST_KEY, "Registry cleanup key mismatch")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name, 0, winreg.KEY_READ) as key:
            children = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    except FileNotFoundError:
        return
    def remove_children(name):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name, 0, winreg.KEY_READ) as key:
            children = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
        for child in children:
            remove_children(name + "\\" + child)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, name)
    for child in children:
        remove_children(key_name + "\\" + child)
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_name)


def gui_pids(probe):
    kernel = probe.api()
    return sorted(int(row.pid) for row in probe.snapshot(kernel, 2, probe.ProcessEntry, "Process32FirstW", "Process32NextW")
                  if row.exe.lower() == "sugarchain-qt.exe")


def strict_stop(receipt):
    return (receipt.get("rpc_ack") is True and receipt.get("forced") is False and receipt.get("reaped") is True
            and receipt.get("returncode") == 0 and receipt.get("clean_shutdown") is True and not receipt.get("errors"))


def clean_case(case_root, case, task_root):
    require(case.get("status") == "passed", "Do not clean a failed case")
    require(all(strict_stop(case["cleanup"][name]) for name in ("sender", "receiver")), "Do not clean an unreaped case")
    receipt = dict(status="in-progress", removed=[])
    save(case_root / "owned-data-cleanup.json", receipt)
    for role in ("sender", "receiver"):
        for name in ("blocks", "chainstate"):
            target = owned(case_root / "trial-01" / role / "data" / "regtest" / name, task_root)
            require(target.is_dir() and target.is_relative_to(case_root.resolve(strict=True)), "Expected case-owned data directory missing or escaped case")
            total = 0
            for parent, directories, files in os.walk(target, followlinks=False):
                for child in [*(Path(parent) / d for d in directories), *(Path(parent) / f for f in files)]:
                    owned(child, task_root)
                total += sum((Path(parent) / f).stat().st_size for f in files)
            shutil.rmtree(target)
            receipt["removed"].append(dict(path=str(target), file_bytes=total))
            save(case_root / "owned-data-cleanup.json", receipt)
    receipt["status"] = "passed"
    save(case_root / "owned-data-cleanup.json", receipt)
    return receipt


def source_identity(path, expected_version, expected_image_sha256):
    helper_path = Path(__file__).resolve(strict=True).parent / "win_source_attestation.py"
    require(digest(helper_path) == SOURCE_ATTESTATION_SHA, "Source attestation helper changed")
    spec = importlib.util.spec_from_file_location("pinned_windows_source_identity", helper_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.attest_image(path, expected_version, expected_image_sha256)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    args = parser.parse_args()
    task_root = (Path(os.environ["LOCALAPPDATA"]) / "Temp" / "codex-en13-windows-20261130-164216").resolve(strict=True)
    owned(Path(__file__), task_root)
    plan_path = owned(args.plan, task_root)
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    require(os.environ.get("COMPUTERNAME", "").upper() == "SUMI-W11", "Fixed scored host is SUMI-W11")
    require(plan["protocol"] == "r14-windows-physical-v2", "Unexpected plan protocol")
    output = owned(plan["output"], task_root, exists=False)
    require(not output.exists(), "Fixed batch output already exists; never overwrite or retry")
    inputs = owned(plan["inputs"], task_root)
    original_manifest = inputs / "transport-manifest.json"
    require(digest(original_manifest) == "776135986ec9b8871ef5467f7c0783f65e459757acdc26f47f278e87033d8c6e", "Original13 input manifest changed")
    original_inputs = json.loads(original_manifest.read_text(encoding="utf-8-sig"))
    require(len(original_inputs["files"]) == 13, "Original input file count changed")
    for frozen_item in original_inputs["files"]:
        require(Path(frozen_item["name"]).name == frozen_item["name"], "Frozen input is not a leaf name")
        frozen_path = owned(inputs / frozen_item["name"], task_root)
        require(frozen_path.stat().st_size == frozen_item["bytes"] and digest(frozen_path) == frozen_item["sha256"], "Frozen harness/helper/fixture changed")
    build_path = owned(plan["calibrator_build"], task_root)
    require(digest(build_path) == plan["calibrator_build_sha256"], "Calibrator build receipt changed")
    calibration_build = json.loads(build_path.read_text())
    require(calibration_build["binary_sha256"] == INPUT_PINS["cpu-calibrator-ucrt.exe"] and calibration_build["source_sha256"] == "59fe3c1b439391c912b42685632457d3222e4f34a5ea905cbd47f8b7d1585d00" and calibration_build["compiler_core_version"] == "19.1.7" and calibration_build["calibration_build_qualified"] is True, "Unqualified calibrator provenance")
    probe_path = owned(plan["probe"], task_root)
    for name, path in (("normal-regtest-message-probe.py", inputs / "normal-regtest-message-probe.py"),
                       ("cpu-calibrator-ucrt.exe", inputs / "cpu-calibrator-ucrt.exe"), ("probe-thread-v2.py", probe_path)):
        require(digest(path) == INPUT_PINS[name], "Frozen input hash mismatch: " + name)
    import importlib.util
    spec = importlib.util.spec_from_file_location("owned_win_probe", probe_path)
    probe = importlib.util.module_from_spec(spec); spec.loader.exec_module(probe)
    runtimes = {}
    for crt in ("ucrt", "msvcrt"):
        packet = plan["packets"][crt]
        directory = owned(packet["directory"], task_root)
        manifest_path = directory / "runtime-manifest.json"
        require(digest(manifest_path) == packet["manifest_sha256"], "Runtime manifest hash mismatch")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        require(manifest["schema"] == 1 and len(manifest["files"]) == 4, "Unexpected runtime manifest")
        require({(item["kind"], item["variant"]) for item in manifest["files"]} == {(kind, arm) for kind in ("product-zip", "focused-test-zip") for arm in ("A", "B")}, "Missing exact runtime/test variant set")
        for item in manifest["files"]:
            require(item["variant"] in SOURCES and item["crt"] == crt and item["source"] == SOURCES[item["variant"]], "Runtime source/CRT mismatch")
            require(Path(item["name"]).name == item["name"], "Runtime archive is not a leaf name")
            archive = owned(directory / "archives" / item["name"], task_root)
            require(archive.stat().st_size == item["bytes"] and digest(archive) == item["sha256"], "Runtime archive hash mismatch")
            extracted = owned(directory / "extracted" / Path(item["name"]).stem, task_root)
            programs = {}
            for entry in item["executables"]:
                exe = owned(extracted / entry["relative_path"], task_root)
                require(exe.is_relative_to(extracted) and digest(exe) == entry["sha256"], "Runtime executable hash mismatch")
                programs[entry["name"]] = dict(path=str(exe), sha256=entry["sha256"])
            if item["kind"] == "product-zip":
                runtimes[(crt, item["variant"])] = dict(item=item, programs=programs)
            elif item["kind"] == "focused-test-zip":
                require(item["mapped_non_debug_sections_identical"] is True, "Unproven stripped test image")
                unit = json.loads((directory / ("focused-" + item["variant"]) / "focused-result.json").read_text())
                require(unit["status"] == "passed" and unit["source"] == item["source"] and unit["variant"] == item["variant"], "Focused unit evidence missing")
                require(unit["executable_sha256"] == programs["test_bitcoin.exe"]["sha256"] and not unit["missing_cases"], "Focused executable/case evidence mismatch")
                require(unit.get("launcher_sha256") == FOCUSED_SHA and unit.get("all_case_entry_exit_proofs_passed") is True,
                        "Focused launcher or entry/finish proof differs")
                semantic = unit.get("case_entry_exit_proofs", {}).get("queued_empty_removals_preserve_fifo_and_registration", {})
                require(semantic == dict(entered=True, skipped=False, left=True, report_passed=True), "Mandatory empty-removal semantic case proof differs")
            else:
                raise RuntimeError("Unexpected runtime artifact kind")
        require(runtimes[(crt, "A")]["programs"]["sugarchaind.exe"]["sha256"] != runtimes[(crt, "B")]["programs"]["sugarchaind.exe"]["sha256"], "A/B daemon is identical")
        require(runtimes[(crt, "A")]["programs"]["sugarchain-qt.exe"]["sha256"] != runtimes[(crt, "B")]["programs"]["sugarchain-qt.exe"]["sha256"], "A/B GUI is identical")
    require(not registry_snapshot(REGTEST_KEY)["exists"], "Pre-existing user Regtest profile must not be modified")
    for location in ("LOCALAPPDATA", "APPDATA"):
        journal = Path(os.environ[location]) / "Sugarchain" / ".en-settings-migration"
        require(not journal.exists() or not list(journal.glob("*.journal")), "Existing migration journal must not be replayed by tests")
    require(shutil.disk_usage(task_root).free >= FREE_FLOOR, "Free space below 2GiB")
    version_receipts = []
    for (crt, arm), runtime in runtimes.items():
        daemon = Path(runtime["programs"]["sugarchaind.exe"]["path"])
        version = subprocess.run([str(daemon), "-version"], capture_output=True, timeout=15)
        text = version.stdout.decode("utf-8", errors="replace")
        expected_version = "v31.1.2-" + SOURCES[arm][:12]
        require(version.returncode == 0 and expected_version in text, "Native daemon version/source mismatch")
        daemon_attestation = source_identity(daemon, expected_version, runtime["programs"]["sugarchaind.exe"]["sha256"])
        gui = Path(runtime["programs"]["sugarchain-qt.exe"]["path"])
        gui_attestation = source_identity(gui, expected_version, runtime["programs"]["sugarchain-qt.exe"]["sha256"])
        version_receipts.append(dict(crt=crt, arm=arm, daemon_version_output=text, static_source_attestation=dict(daemon=daemon_attestation, gui=gui_attestation)))
    output.mkdir()
    before_gui = gui_pids(probe)
    base_before = registry_snapshot(BASE_KEY)
    report = dict(status="running", protocol=plan["protocol"], plan_sha256=digest(plan_path), cases=[],
                  existing_gui_pids_before=before_gui, base_profile_before=base_before, scored_cases_expected=32)
    report["native_version_receipts"] = version_receipts
    save(output / "result.json", report)
    freeze = dict(plan=plan, pair_orders=PAIR_ORDERS, groups=GROUPS, sources=SOURCES, input_pins=INPUT_PINS, focused_helper_sha256=FOCUSED_SHA,
                  runner_sha256=digest(Path(__file__)), source_attestation_helper_sha256=SOURCE_ATTESTATION_SHA, root_policy="PHYSICAL_INTERVAL_CLARIFICATION_V2", created_utc_ns=time.time_ns())
    save(output / "input-freeze.json", freeze)
    report["input_freeze_sha256"] = digest(output / "input-freeze.json")
    raw = output / "regtest-100000.dat"
    try:
        with gzip.open(inputs / "regtest-100000.dat.gz", "rb") as source, raw.open("xb") as destination:
            shutil.copyfileobj(source, destination)
        info = json.loads((inputs / "fixture-info.json").read_text())
        require(raw.stat().st_size == 23767090 and digest(raw) == info["fixture_sha256"], "Expanded fixture mismatch")
    except Exception as exc:
        report.update(status="failed", error="Pre-data fixture: " + type(exc).__name__ + ": " + str(exc))
        save(output / "result.json", report)
        raise
    def calibration(phase):
        observed_sha = digest(inputs / "cpu-calibrator-ucrt.exe")
        require(observed_sha == INPUT_PINS["cpu-calibrator-ucrt.exe"], "Calibrator binary changed before invocation")
        started_perf = time.perf_counter_ns()
        process = subprocess.run([str(inputs / "cpu-calibrator-ucrt.exe"), "--run"], capture_output=True, timeout=180)
        finished_perf = time.perf_counter_ns()
        (output / (phase + "-calibration.stdout")).write_bytes(process.stdout)
        (output / (phase + "-calibration.stderr")).write_bytes(process.stderr)
        require(process.returncode == 0, "Calibrator failed")
        result = json.loads(process.stdout)
        require(result.get("kat") == "passed" and len(result.get("results", [])) == 20, "Calibrator record count mismatch")
        receipt = dict(observed_binary_sha256=observed_sha, started_perf_counter_ns=started_perf, finished_perf_counter_ns=finished_perf, result=result)
        save(output / (phase + "-calibration.json"), receipt)
        return dict(status="passed", path=str(output / (phase + "-calibration.json")))
    pre_ok, safe_stopped = False, True
    owned_gui_pids = []
    try:
        report["pre_calibration"] = calibration("pre"); pre_ok = True
        for crt, interface in GROUPS:
            sender = runtimes[(crt, "A")]
            sender_exe = sender["programs"]["sugarchaind.exe"]
            for pair, order in enumerate(PAIR_ORDERS, 1):
                for arm in order:
                    require(shutil.disk_usage(task_root).free >= FREE_FLOOR, "Free space below 2GiB before next case")
                    runtime = runtimes[(crt, arm)]
                    item = runtime["item"]
                    executable = runtime["programs"]["sugarchain-qt.exe" if interface == "gui" else "sugarchaind.exe"]
                    require(digest(Path(executable["path"])) == executable["sha256"], "Receiver executable changed before arm selection")
                    require(digest(Path(sender_exe["path"])) == sender_exe["sha256"], "Common A sender changed before arm selection")
                    name = f"{crt}-{interface}-pair{pair}-{arm}"
                    work = output / name
                    argv = [sys.executable, "-I", str(inputs / "run-normal-harness.py"), str(inputs / "normal-regtest-message-probe.py"), str(inputs),
                            "--common", str(inputs / "en8-regtest-presync.py"), "--resources", str(inputs / "resource_metrics.py"),
                            "--message-probe", str(probe_path), "--sender", sender_exe["path"], "--receiver", executable["path"],
                            "--fixture", str(raw), "--fixture-info", str(inputs / "fixture-info.json"), "--work-dir", str(work),
                            "--platform", "windows", "--arch", "x86_64", "--archive-sha256", item["sha256"],
                            "--runtime-source", item["source"], "--sender-runtime-source", sender["item"]["source"],
                            "--runtime-label", "r14-native-" + crt + "-" + arm, "--runtime-tree", item["tree"],
                            "--receiver-sha256", executable["sha256"], "--sender-sha256", sender_exe["sha256"], "--trials", "1", "--trial-seconds", "300"]
                    if interface == "gui":
                        argv += ["--gui", "--gui-arg=-choosedatadir=0"]
                    safe_stopped = False
                    with (output / (name + ".stdout-stderr.log")).open("wb") as log:
                        process = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT)
                    value = json.loads((work / "result.json").read_text())
                    require(len(value.get("cases", [])) == 1, "Missing exact one-case receiver proof")
                    case = value["cases"][0]
                    safe_stopped = all(strict_stop(case.get("cleanup", {}).get(role, {})) for role in ("sender", "receiver"))
                    if interface == "gui" and case.get("cleanup", {}).get("receiver", {}).get("pid") is not None:
                        owned_gui_pids.append(case["cleanup"]["receiver"]["pid"])
                    entry = dict(name=name, crt=crt, interface=interface, pair=pair, order=order, arm=arm,
                                 status=value.get("status"), driver_exit_code=process.returncode, source=item["source"], sender_source=sender["item"]["source"],
                                 archive_sha256=item["sha256"], receiver_sha256=executable["sha256"], result_path=str(work / "result.json"))
                    report["cases"].append(entry); save(output / "result.json", report)
                    require(process.returncode == 0 and value["status"] == "passed" and case["status"] == "passed" and safe_stopped, "Case failed or owned children did not stop cleanly")
                    cpu = case["message_handler_user_cpu"]
                    entry["timing"] = case["timing"]
                    entry["message_handler_user_cpu"] = cpu
                    save(output / "result.json", report)
                    require(cpu["status"] == "qualified" and cpu.get("qualification_kind") == "owned_identity_and_physical_envelope", "CPU identity/envelope not qualified")
                    require(cpu["user_cpu_interval_seconds"][0] == 0.0 and cpu["user_cpu_seconds"] == cpu["user_cpu_interval_seconds"][1] / 2, "CPU envelope/point semantics mismatch")
                    entry["cleanup"] = clean_case(work, case, task_root)
                    entry["free_bytes_after_cleanup"] = shutil.disk_usage(task_root).free
                    save(output / "result.json", report)
        require(len(report["cases"]) == 32, "Fixed batch case count mismatch")
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=type(exc).__name__ + ": " + str(exc))
    finally:
        if pre_ok and safe_stopped:
            try:
                report["post_calibration"] = calibration("post")
            except Exception as exc:
                report.update(status="failed", post_calibration_error=type(exc).__name__ + ": " + str(exc))
        else:
            report["post_calibration"] = dict(status="not-run", reason="No successful pre-calibration or an owned child may remain unreaped")
        report["owned_gui_pids"] = owned_gui_pids
        try:
            report["existing_gui_pids_after"] = gui_pids(probe)
        except Exception as exc:
            report["existing_gui_pids_after"] = None
            report["gui_snapshot_error"] = type(exc).__name__ + ": " + str(exc)
        report["regtest_profile_after"] = registry_snapshot(REGTEST_KEY)
        if not owned_gui_pids:
            report["regtest_registry_cleanup"] = dict(status="not-needed", reason="No owned GUI process was launched; no registry deletion attempted")
        elif safe_stopped and report["existing_gui_pids_after"] is not None and set(report["existing_gui_pids_after"]).issubset(before_gui):
            try:
                delete_created_registry(REGTEST_KEY)
                report["regtest_registry_cleanup"] = dict(status="passed", exact_key=REGTEST_KEY, initial_state="absent", final_state=registry_snapshot(REGTEST_KEY))
            except Exception as exc:
                report["regtest_registry_cleanup"] = dict(status="deferred", reason=type(exc).__name__ + ": " + str(exc))
        else:
            report["regtest_registry_cleanup"] = dict(status="deferred", reason="Unexpected GUI process or incomplete owned cleanup; no registry deletion attempted")
        report["base_profile_after"] = registry_snapshot(BASE_KEY)
        report["base_profile_snapshot_unchanged"] = report["base_profile_after"] == base_before
        if not report["base_profile_snapshot_unchanged"]:
            report.update(status="inconclusive", base_profile_change="Observed base-profile change; do not attribute or restore concurrent user activity")
        report["host_contracts"] = []
        if len(report["cases"]) == 32 and report.get("post_calibration", {}).get("status") == "passed":
            pre = json.loads((output / "pre-calibration.json").read_text())
            post = json.loads((output / "post-calibration.json").read_text())
            for crt, interface in GROUPS:
                for arm in ("A", "B"):
                    runtime = runtimes[(crt, arm)]
                    rows = [entry for entry in report["cases"] if (entry["crt"], entry["interface"], entry["arm"]) == (crt, interface, arm)]
                    require(len(rows) == 4, "Host contract requires exactly4 original cases")
                    original_cases = []
                    for entry in rows:
                        canonical = json.loads(Path(entry["result_path"]).read_text())
                        case = canonical["cases"][0]
                        case = dict(case, case=entry["name"], profiled=False, scored=True, driver_exit_code=entry["driver_exit_code"])
                        original_cases.append(case)
                    executable = runtime["programs"]["sugarchain-qt.exe" if interface == "gui" else "sugarchaind.exe"]
                    contract = dict(status="passed" if report["status"] == "passed" else "inconclusive", profile="SUMI-W11 " + crt + " " + interface + " " + arm,
                                    source=runtime["item"]["source"], tree=runtime["item"]["tree"], archive_sha256=runtime["item"]["sha256"], executable_sha256=executable["sha256"],
                                    calibration=dict(build=calibration_build, pre=pre, post=post), cases=original_cases,
                                    mainnet_forecast=False, physical_interval_policy="V2; measured USER counters auxiliary only", input_freeze_sha256=report["input_freeze_sha256"])
                    contract_path = output / ("host-" + crt + "-" + interface + "-" + arm + ".json")
                    save(contract_path, contract)
                    report["host_contracts"].append(dict(path=str(contract_path), sha256=digest(contract_path), cases=4))
        report["finished_utc_ns"] = time.time_ns()
        save(output / "result.json", report)
    print(json.dumps(dict(status=report["status"], completed_cases=len(report["cases"]), report=str(output / "result.json"), error=report.get("error"))))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
