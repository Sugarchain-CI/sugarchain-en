#!/usr/bin/env python3
"""Expose bounded evidence in ordinary job logs, without artifact storage."""
import json
import hashlib
import os
from pathlib import Path
import sys

root = Path(sys.argv[1])
summary = ["# Native Intel macOS callback batch measurement", "",
           "Matched native Xcode builds; published En.12 is the independent sender.",
           "100,000-block Regtest samples do not predict total Mainnet IBD hours.", ""]
for name in ("host-receipt.json", "acceptance-criteria.json", "source-scope.json", "qt-inventory.json", "input-identity.json", "build-profile.json",
             "configure-A-verified.json", "configure-B-verified.json",
             "build-A-verified.json", "build-B-verified.json", "gui-symbols-A.json", "gui-symbols-B.json",
             "test-presence-A.json", "test-presence-B.json", "unit-gates.json", "pins.json"):
    path = root / name
    if path.is_file():
        payload = json.loads(path.read_text())
        print("INTEL_NATIVE_EVIDENCE_JSON " + json.dumps({"file": name, "value": payload}, separators=(",", ":")))

stage_path = root / "stages.jsonl"
stage_rows = [json.loads(line) for line in stage_path.read_text().splitlines()] if stage_path.is_file() else []
for row in stage_rows:
    print("INTEL_NATIVE_STAGE_EXIT_JSON=" + json.dumps(row, separators=(",", ":")))
    if row["stage"].startswith("tests-"):
        print("INTEL_NATIVE_UNIT_EXIT_JSON=" + json.dumps(row, separators=(",", ":")))

case_records_emitted = False
for name in ("tests-A-validationinterface", "tests-A-scheduler", "tests-B-validationinterface", "tests-B-scheduler", "tests-B-yield", "paired-timing"):
    path = root / "logs" / (name + ".log")
    if not path.is_file():
        summary.append("- " + name + ": not reached")
        continue
    data = path.read_text(errors="replace")
    if name.startswith("tests-"):
        selected = [line for line in data.splitlines()
                    if any(marker in line for marker in ("No errors detected", "Test module", "test case", "error:", "fatal error"))]
        print("INTEL_NATIVE_TEST_LOG " + name + "\n" + "\n".join(selected)[-6000:])
    else:
        for line in data.splitlines():
            if line.startswith(("INTEL_AB_CASE_JSON=", "INTEL_AB_RESULT_JSON=", "INTEL_AB_PROFILE_JSON=")):
                print(line)
                case_records_emitted |= line.startswith("INTEL_AB_CASE_JSON=")
                if line.startswith("INTEL_AB_RESULT_JSON="):
                    summary.extend(["```json", line.split("=", 1)[1], "```"])

measurement = root / "measurement"
# Full /usr/bin/sample outputs remain ordinary runner logs. They are never
# uploaded to artifact storage or included in source control.
if measurement.is_dir():
    report_path = measurement / "summary.json"
    if report_path.is_file() and not case_records_emitted:
        report = json.loads(report_path.read_text())
        for case in report.get("scored", []) + report.get("unscored_profiles", []):
            print("INTEL_AB_CASE_JSON=" + json.dumps(case, separators=(",", ":")))
    profiles = sorted(measurement.rglob("receiver-sample.txt"))
    for path in profiles[:2]:
        payload = path.read_bytes()
        limit = 4 * 1024 * 1024
        marker = b"\n[EXPLICITLY TRUNCATED]\n"
        exported = payload if len(payload) <= limit else payload[:limit - 65536 - len(marker)] + marker + payload[-65536:]
        print("INTEL_NATIVE_SAMPLE_EXPORT_JSON=" + json.dumps({
            "path": str(path.relative_to(root)), "original_bytes": len(payload),
            "exported_bytes": len(exported), "truncated": len(payload) > limit,
            "original_sha256": hashlib.sha256(payload).hexdigest()}, separators=(",", ":")))
        print("INTEL_NATIVE_SAMPLE_BEGIN " + str(path.relative_to(root)))
        print(exported.decode("utf-8", errors="replace"))
        print("INTEL_NATIVE_SAMPLE_END")
if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write("\n".join(summary) + "\n")
