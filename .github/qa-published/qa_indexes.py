"""Readiness for explicitly enabled indexes on disposable QA nodes only."""
import time

QA_INDEX_FLAGS = ("-txindex=1", "-blockfilterindex=1", "-coinstatsindex=1")
REQUIRED_INDEXES = ("txindex", "basic block filter index", "coinstatsindex")
INDEX_READY_TIMEOUT_SECONDS = 300
INDEX_RPC_TIMEOUT_SECONDS = 10


def wait_for_indexes(a, b, report, timeout_seconds=INDEX_READY_TIMEOUT_SECONDS):
    """Return readiness; record FAIL, rather than an external blocker, on timeout."""
    result = {"ready": False, "required_indexes": list(REQUIRED_INDEXES),
              "deadline_seconds": timeout_seconds, "per_rpc_timeout_seconds": INDEX_RPC_TIMEOUT_SECONDS,
              "last_observed": {}}
    with report.case("required-QA-indexes-synced-at-both-current-tips", fatal=False) as row:
        if timeout_seconds <= 0:
            raise AssertionError("Index readiness deadline must be positive")
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            observed = {}
            for label, node in (("A", a), ("B", b)):
                def rpc(method):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("QA index readiness deadline reached")
                    return node.rpc(method, timeout=min(INDEX_RPC_TIMEOUT_SECONDS, remaining))

                try:
                    chain = rpc("getblockchaininfo")
                    indexes = rpc("getindexinfo")
                    stable_tip = rpc("getbestblockhash") == chain["bestblockhash"]
                    statuses = {name: indexes.get(name) for name in REQUIRED_INDEXES}
                    synced = stable_tip and all(
                        isinstance(value, dict) and value.get("synced") is True and
                        value.get("best_block_height") == chain["blocks"] for value in statuses.values())
                    observed[label] = {"tip": chain["bestblockhash"], "height": chain["blocks"],
                                       "indexes": statuses, "ready": bool(synced)}
                except Exception as error:
                    # Keep only bounded type/code diagnostics; never RPC parameters or outputs.
                    observed[label] = {"ready": False, "error": type(error).__name__}
                    if isinstance(getattr(error, "code", None), int):
                        observed[label]["code"] = error.code
            result["last_observed"] = observed
            row.update(result)
            if all(observed.get(label, {}).get("ready") for label in ("A", "B")):
                if observed["A"]["tip"] == observed["B"]["tip"] and observed["A"]["height"] == observed["B"]["height"]:
                    result["ready"] = True
                    row.update(result)
                    return result
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
        raise AssertionError("Explicitly configured QA indexes did not synchronize at both current tips within the declared deadline")
    return result
