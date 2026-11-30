"""Unchanged compact proof/cleanup readers from the frozen R13 harness."""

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
