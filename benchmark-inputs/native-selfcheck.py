"""Unscored Windows dependency, known-answer and owned-thread API checks."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys


def execute(argv):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError("Self-check failed: " + Path(argv[0]).name + ": " + result.stderr[:1000])
    return json.loads(result.stdout)


def main():
    root = Path(__file__).resolve(strict=True).parent
    manifest = json.loads((root / "transport-manifest.json").read_text(encoding="utf-8-sig"))
    for item in manifest["files"]:
        path = (root / item["name"]).resolve(strict=True)
        if not path.is_relative_to(root):
            raise RuntimeError("Manifest entry escapes owned directory")
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if digest != item["sha256"] or path.stat().st_size != item["bytes"]:
            raise RuntimeError("Transferred file mismatch: " + item["name"])
    report = dict(status="failed", scored_benchmark_executed=False, manifest_sha256=hashlib.sha256((root / "transport-manifest.json").read_bytes()).hexdigest(), files_verified=len(manifest["files"]))
    try:
        report["calibrator_known_answer"] = execute([str(root / "cpu-calibrator-ucrt.exe"), "--kat"])
        report["owned_thread_api_selftest"] = execute([sys.executable, "-I", str(root / "probe-thread.py"), "--selftest"])
        if report["calibrator_known_answer"].get("kat") != "passed" or report["owned_thread_api_selftest"].get("status") != "passed":
            raise RuntimeError("Native self-check did not report successful evidence")
        sys.path.insert(0, str(root))
        spec = importlib.util.spec_from_file_location("resource_metrics", root / "resource_metrics.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not callable(module.sample):
            raise RuntimeError("Native resource reader import failed")
        check = subprocess.run([sys.executable, "-I", str(root / "run-normal-harness.py"), str(root / "normal-regtest-message-probe.py"), str(root), "--help"], capture_output=True, text=True, timeout=15)
        if check.returncode or "--message-probe" not in check.stdout:
            raise RuntimeError("Canonical adapter command preflight failed")
        report["resource_import"] = "passed"
        report["canonical_adapter_cli"] = "passed"
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)
    output = root / "native-selfcheck-result.json"
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, separators=(",", ":")))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
