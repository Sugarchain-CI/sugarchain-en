"""Run exact native focused suites; retain complete reports and owned temp data."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import xml.etree.ElementTree as ET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--variant", required=True, choices=("A", "B"))
    args = parser.parse_args()
    root = (Path(os.environ["LOCALAPPDATA"]) / "Temp" / "codex-en13-windows-20261130-164216").resolve(strict=True)
    if not Path(__file__).resolve(strict=True).is_relative_to(root):
        raise RuntimeError("Focused launcher must stay under the exact task-owned root")
    exe = args.exe.resolve(strict=True)
    output = args.output.resolve()
    if not exe.is_relative_to(root) or not output.is_relative_to(root) or output.exists():
        raise RuntimeError("Focused executable/output must be newly owned paths")
    with exe.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != args.sha256:
            raise RuntimeError("Focused executable SHA-256 mismatch")
    output.mkdir()
    temporary = output / "temp"
    temporary.mkdir()
    env = os.environ.copy()
    env.update(TMP=str(temporary), TEMP=str(temporary), TMPDIR=str(temporary))
    argv = [str(exe), "--run_test=scheduler_tests,validationinterface_tests,util_threadnames_tests",
            "--log_format=XML", "--log_level=test_suite", "--log_sink=" + str(output / "test-log.xml"),
            "--report_format=XML", "--report_level=detailed", "--report_sink=" + str(output / "test-report.xml"),
            "--", "-testdatadir=" + str(output / "unit-data")]
    result = dict(status="failed", variant=args.variant, source=args.source, executable_sha256=args.sha256, argv=argv, started_utc_ns=time.time_ns(), scored_benchmark=False)
    try:
        with (output / "stdout-stderr.log").open("wb") as log:
            process = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=exe.parent, timeout=600)
        result["returncode"] = process.returncode
        tree = ET.parse(output / "test-log.xml")
        names = {node.attrib["name"] for node in tree.iter("TestCase") if "name" in node.attrib}
        suites = {node.attrib["name"] for node in tree.iter("TestSuite") if "name" in node.attrib}
        required = {"util_threadnames_external_utf8"}
        if args.variant == "B":
            required.update(("serial_callbacks_resume_after_exception_and_stop", "serial_callbacks_yield_to_ready_scheduler_tasks",
                             "serial_callbacks_stop_before_next_callback", "serial_callbacks_wake_append_and_drain",
                             "serial_callbacks_destroy_heap_target_outside_queue_lock"))
        result.update(executed_case_names=sorted(names), executed_suites=sorted(suites), required_cases=sorted(required), missing_cases=sorted(required - names))
        if process.returncode or not required.issubset(names) or not {"scheduler_tests", "validationinterface_tests", "util_threadnames_tests"}.issubset(suites):
            raise RuntimeError("Focused suite failed or required native tests did not execute")
        result["status"] = "passed"
    except Exception as exc:
        result["error"] = type(exc).__name__ + ": " + str(exc)
    result["finished_utc_ns"] = time.time_ns()
    (output / "focused-result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(dict(status=result["status"], variant=args.variant, report=str(output / "focused-result.json"), cases=len(result.get("executed_case_names", [])), missing_cases=result.get("missing_cases"), error=result.get("error"))))
    return int(result["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
