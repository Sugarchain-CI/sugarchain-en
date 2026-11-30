"""Run the frozen model locally and emit one bounded complete numeric summary."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

ENGINE_SHA = "d5bc495624c3661f6945f0417f0867f7030b539793f3fad82816ee68a9ffb90d"
REFERENCE_SHA = "09b0d782bc3132f60a0eab2236c8d88818d3783e6a881a3635ae8f11abf741ac"
RAW_POLICY_SHA = "30c36206c4eec74203f7813c3ecfbb5102958b52edf35e0993ad333d9073d642"
PROFILES = tuple((crt, interface, arm) for crt in ("ucrt", "msvcrt") for interface in ("cli", "gui") for arm in ("A", "B"))


def require(value, message):
    if not value: raise RuntimeError(message)


def sha(path):
    with path.open("rb") as stream: return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True, type=Path)
    parser.add_argument("--model-directory", required=True, type=Path)
    args = parser.parse_args()
    root = (Path(os.environ["LOCALAPPDATA"]) / "Temp" / "codex-en13-windows-20261130-164216").resolve(strict=True)
    batch_path = args.batch.resolve(strict=True)
    model = args.model_directory.resolve(strict=True)
    for path in (Path(__file__).resolve(), batch_path, model):
        require(path.is_relative_to(root), "Summary input outside exact task root")
    directory = batch_path.parent
    require(not (directory / "public-summary.json").exists(), "Bounded summary already exists; retain it instead of overwriting")
    engine, reference = model / "compute_index.py", model / "reference-input-slim.json"
    require(sha(engine) == ENGINE_SHA and sha(reference) == REFERENCE_SHA, "Frozen model/reference hash mismatch")
    raw_policy = Path(__file__).resolve().parent / "TOTAL_TIME_GATE_CLARIFICATION.json"
    require(sha(raw_policy) == RAW_POLICY_SHA, "Raw software-gate clarification changed")
    batch = json.loads(batch_path.read_text())
    require(len(batch.get("cases", [])) == 32 and len(batch.get("host_contracts", [])) == 8, "Expected complete fixed32cases/eight contracts")
    freeze_path = directory / "input-freeze.json"
    require(sha(freeze_path) == batch["input_freeze_sha256"], "Batch input freeze changed")
    freeze = json.loads(freeze_path.read_text())
    models, profiles, proofs, contract_hashes = {}, {}, [], {}
    receiver_source_proofs, sender_source_proofs = [], []
    factor = None
    sources = {}
    for crt, interface, arm in PROFILES:
        key = crt + "-" + interface + "-" + arm
        contract_path = directory / ("host-" + key + ".json")
        matching = [row for row in batch["host_contracts"] if Path(row["path"]).resolve() == contract_path.resolve()]
        require(len(matching) == 1 and sha(contract_path) == matching[0]["sha256"], "Original host-contract SHA mismatch")
        contract = json.loads(contract_path.read_text())
        require(len(contract["cases"]) == 4, "Host contract does not contain all4 cases")
        sources[arm] = contract["source"]
        contract_hashes[key] = sha(contract_path)
        index_path = directory / ("index-" + key + ".json")
        require(not index_path.exists(), "Model output already exists; do not overwrite")
        with (directory / ("index-" + key + ".stdout-stderr.log")).open("wb") as log:
            process = subprocess.run([sys.executable, "-I", str(engine), "--reference", str(reference), "--target", str(contract_path), "--output", str(index_path)], stdout=log, stderr=subprocess.STDOUT, timeout=60)
        result = json.loads(index_path.read_text())
        models[key] = result
        samples = dict(startup_seconds=[], postRPC_seconds=[], total_seconds=[])
        for case in contract["cases"]:
            timing = case.get("observations", case.get("timing", {}))
            start, end = timing["first_rpc"]["seconds_since_launch"], timing["endpoint"]["seconds_since_launch"]
            samples["startup_seconds"].append(start)
            samples["postRPC_seconds"].append(end - start)
            samples["total_seconds"].append(end)
            receiver_source_proofs.append(case["info_log"]["receiver"]["runtime_source_prefix"] == contract["source"][:12])
            sender_source_proofs.append(case["info_log"]["sender"]["runtime_source_prefix"] == freeze["sources"]["A"][:12])
            proofs.append(receiver_source_proofs[-1] and sender_source_proofs[-1] and case["status"] == "passed" and case["two_header_passes_verified"] is True and case["verifychain"]["level"] == 4 and case["verifychain"]["blocks"] == 100000)
        samples.update(model_status=result["status"], index_hours=result.get("median_index_hours"), upper_index_hours=result.get("median_upper_index_hours"), under20=result.get("under20_index_gate", False))
        if result["status"] != "qualified":
            samples["reason"] = str(result.get("reason", "Model unqualified"))[:160]
        else:
            require(process.returncode == 0, "Qualified model returned a failure status")
            current_factor = dict(point=result["factor"]["point"], interval=result["factor"]["interval"])
            require(factor is None or current_factor == factor, "Shared calibration factor changed between profiles")
            factor = current_factor
        profiles[key] = samples
    raw = {}
    for crt in ("ucrt", "msvcrt"):
        for interface in ("cli", "gui"):
            key = crt + "-" + interface
            baseline, candidate = (profiles[key + "-" + arm] for arm in ("A", "B"))
            total_wins = sum(b < a for a, b in zip(baseline["total_seconds"], candidate["total_seconds"]))
            post_wins = sum(b < a for a, b in zip(baseline["postRPC_seconds"], candidate["postRPC_seconds"]))
            ratio = statistics.median(candidate["total_seconds"]) / statistics.median(baseline["total_seconds"])
            raw[key] = dict(total_wins=total_wins, postRPC_wins=post_wins, total_median_ratio=ratio, software_gate=total_wins >= 3 and ratio < 1, no_regression_over5pct=ratio <= 1.05)
    qualified = all(value["model_status"] == "qualified" for value in profiles.values())
    public_profiles = {}
    for key, value in profiles.items():
        public_profiles[key] = dict(samples=[list(row) for row in zip(value["startup_seconds"], value["postRPC_seconds"], value["total_seconds"])], index=[value["index_hours"], value["upper_index_hours"]], under20=value["under20"])
        if value["model_status"] != "qualified": public_profiles[key]["reason"] = value.get("reason")
    raw_columns = ["TOTAL_wins", "PostRPC_wins", "TOTAL_median_ratio", "primary_TOTAL_gate", "no_regression_over5pct"]
    public_raw = {key: [value["total_wins"], value["postRPC_wins"], value["total_median_ratio"], value["software_gate"], value["no_regression_over5pct"]] for key, value in raw.items()}
    summary = dict(schema=2, metric="Regtest CPU-component index; not actual Mainnet hours", status=batch["status"], sources=sources,
                   provenance=dict(engine_sha256=ENGINE_SHA, reference_sha256=REFERENCE_SHA, input_freeze_sha256=batch["input_freeze_sha256"], raw_policy_sha256=RAW_POLICY_SHA,
                                   runtime_manifest_sha256={crt: freeze["plan"]["packets"][crt]["manifest_sha256"] for crt in ("ucrt", "msvcrt")}, host_contract_sha256=contract_hashes),
                   all32_case_proofs_passed=len(proofs) == 32 and all(proofs), startup_source_proofs=dict(expected=32, receiver_passed=sum(receiver_source_proofs), sender_passed=sum(sender_source_proofs)), batch_passed=batch["status"] == "passed", factor=factor, sample_columns=["startup_seconds", "postRPC_seconds", "total_seconds"], index_columns=["median_point_hours", "median_upper_hours"], profiles=public_profiles, raw_pair_columns=raw_columns, raw_pair_comparison=public_raw,
                   all_models_qualified=qualified, all_candidate_under20=all(profiles[crt + "-" + interface + "-B"]["under20"] for crt in ("ucrt", "msvcrt") for interface in ("cli", "gui")),
                   all_primary_total_software_gates=all(value["software_gate"] for value in raw.values()), private_report_directory=str(directory))
    data = json.dumps(summary, separators=(",", ":"), allow_nan=False).encode()
    require(len(data) <= 8192, "Numeric summary exceeds8KiB; do not relay or chunk it")
    (directory / "public-summary.json").write_bytes(data)
    print(json.dumps(dict(status=summary["status"], summary=str(directory / "public-summary.json"), bytes=len(data), target4KiB_met=len(data) <= 4096, actual_Mainnet_duration_forecast=False)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
