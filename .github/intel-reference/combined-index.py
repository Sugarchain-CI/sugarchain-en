#!/usr/bin/env python3
"""Apply predeclared model eligibility without changing the frozen engine."""
import argparse
import json
from pathlib import Path


def combine(engine, prelude, post):
    for name, receipt in (("prelude", prelude), ("post", post)):
        if receipt.get("status") != "collected" or receipt.get("integrity_verified") is not True or type(receipt.get("model_eligible")) is not bool:
            raise ValueError("Missing valid " + name + " integrity/eligibility receipt")
    reasons = []
    if not prelude["model_eligible"]: reasons.append("Precheck/pre serial median ratio exceeds the fixed 10% eligibility limit")
    if not post["model_eligible"]: reasons.append("Original 20% serial pre/post model drift qualification failed")
    if engine.get("status") != "qualified": reasons.append(engine.get("reason", "Frozen engine did not qualify"))
    eligible = not reasons
    result = dict(engine) if eligible else {"status": "inconclusive", "reason": "; ".join(reasons)}
    result.update(collection_protocol="v6", prelude_model_eligible=prelude["model_eligible"],
        post_model_eligible=post["model_eligible"], combined_model_eligible=eligible,
        under20_index_gate=bool(eligible and engine.get("under20_index_gate") is True),
        frozen_engine_result=engine, unchanged_factor_weights_and_threshold=True,
        mainnet_duration_forecast=None, quality_or_performance_retries=0)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True, type=Path)
    parser.add_argument("--prelude", required=True, type=Path)
    parser.add_argument("--post", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = combine(json.loads(args.engine.read_text()), json.loads(args.prelude.read_text()), json.loads(args.post.read_text()))
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({key: result.get(key) for key in ("status", "combined_model_eligible", "under20_index_gate", "reason")}, separators=(",", ":")))


if __name__ == "__main__": main()
