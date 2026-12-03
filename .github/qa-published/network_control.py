"""Bounded extra cases for already-owned loopback Testnet7 nodes; no mining."""
import hashlib
import ipaddress
import re
from pathlib import Path

GENESIS = "14f06e88eec9b21214a1eb54eee3cc03ceaf78ead1b16e40d8a383a5ff3e5e24"
NETWORK_WAIT_SECONDS = 20


def require(value, message):
    if not value:
        raise AssertionError(message)


def record_behavior(report, method, outcome):
    require(outcome in ("positive", "negative"), "Invalid behavioral outcome")
    row = report.rpc_results.setdefault(method, {"success_cases": [], "error_cases": [], "error_codes": []})
    key = outcome + "_behavior_cases"
    cases = row.setdefault(key, [])
    if report.current_case not in cases:
        cases.append(report.current_case)
    native = getattr(report, "behavior", None)
    if callable(native):
        native(method, outcome)


def loopback(endpoint):
    try:
        match = re.fullmatch(r"\[([^\]]+)\]:(\d+)", endpoint) if endpoint.startswith("[") else re.fullmatch(r"([^:]+):(\d+)", endpoint)
        return bool(match and 1 <= int(match[2]) <= 65535 and ipaddress.ip_address(match[1]).is_loopback)
    except ValueError:
        return False


def available(a, report, method, listed):
    if method in listed:
        return True
    # Some documented RPCs are hidden from the aggregate help listing.
    try:
        text = a.rpc("help", [method])
        if re.match(r"^" + re.escape(method) + r"(?:\s|$)", text):
            return True
    except Exception:
        pass
    report.cases.append({"id": "network-extra-" + method, "status": "NOT RUN",
                         "reason": "Method unavailable in runtime aggregate/per-method help; no behavior claimed"})
    return False


def ensure_connected(a, b):
    if not b.rpc("getconnectioncount"):
        b.rpc("addnode", [f"127.0.0.1:{a.p2pport}", "onetry"])
    b.wait(lambda: b.rpc("getconnectioncount") > 0, timeout=NETWORK_WAIT_SECONDS)
    a.wait(lambda: a.rpc("getconnectioncount") > 0, timeout=NETWORK_WAIT_SECONDS)


def network_toggle(a, b, report):
    with report.case("networkactive-off-on-and-reconnect", fatal=False):
        try:
            require(a.rpc("setnetworkactive", [False]) is False, "Network deactivation returned wrong state")
            a.wait(lambda: a.rpc("getconnectioncount") == 0, timeout=NETWORK_WAIT_SECONDS)
            require(a.rpc("getnetworkinfo")["networkactive"] is False, "Network remained active")
            record_behavior(report, "setnetworkactive", "positive")
        finally:
            with report.case("cleanup-networkactive-and-reconnect", fatal=False):
                require(a.rpc("setnetworkactive", [True]) is True, "Network reactivation failed")
                ensure_connected(a, b)


def added_nodes(a, b, report):
    target = f"127.0.0.1:{a.p2pport}"
    with report.case("persistent-added-node-add-query-remove", fatal=False):
        initial = {x["addednode"] for x in b.rpc("getaddednodeinfo")}
        try:
            if target in initial:
                b.rpc("addnode", [target, "remove"])
            b.rpc("addnode", [target, "add"])
            require(any(x["addednode"] == target for x in b.rpc("getaddednodeinfo", [target])),
                    "Added node was not listed")
            b.rpc("addnode", [target, "remove"])
            require(target not in {x["addednode"] for x in b.rpc("getaddednodeinfo")}, "Removed node remains listed")
            record_behavior(report, "addnode", "positive")
            record_behavior(report, "getaddednodeinfo", "positive")
        finally:
            with report.case("cleanup-original-added-node-set", fatal=False):
                current = {x["addednode"] for x in b.rpc("getaddednodeinfo")}
                if target in current and target not in initial:
                    b.rpc("addnode", [target, "remove"])
                if target in initial and target not in current:
                    b.rpc("addnode", [target, "add"])
                require({x["addednode"] for x in b.rpc("getaddednodeinfo")} == initial,
                        "Added-node baseline was not restored")
                ensure_connected(a, b)


def ping_disconnect(a, b, report):
    with report.case("ping-disconnect-nodeid-and-reconnect", fatal=False):
        try:
            ensure_connected(a, b)
            require(b.rpc("ping") is None, "Ping RPC returned unexpected result")
            b.wait(lambda: any("pingtime" in x and x["pingtime"] >= 0 for x in b.rpc("getpeerinfo")),
                   timeout=NETWORK_WAIT_SECONDS)
            peers = b.rpc("getpeerinfo")
            require(peers and all(loopback(x["addr"]) for x in peers), "Non-loopback peer encountered")
            nodeid = peers[0]["id"]
            require(b.rpc("disconnectnode", {"nodeid": nodeid}) is None, "Disconnect RPC returned unexpected result")
            b.wait(lambda: all(x["id"] != nodeid for x in b.rpc("getpeerinfo")), timeout=NETWORK_WAIT_SECONDS)
            record_behavior(report, "ping", "positive")
            record_behavior(report, "disconnectnode", "positive")
            record_behavior(report, "getpeerinfo", "positive")
        finally:
            with report.case("cleanup-disconnected-loopback-peer", fatal=False):
                ensure_connected(a, b)


def ban_candidate(existing):
    networks = [ipaddress.ip_network(x["address"], strict=False) for x in existing]
    for suffix in range(254, 0, -1):
        ip = ipaddress.ip_address(f"192.0.2.{suffix}")
        if not any(ip.version == n.version and ip in n for n in networks):
            return str(ip) + "/32"
    raise AssertionError("TEST-NET-1 range already covered; no safe temporary ban candidate")


def scoped_ban(b, report):
    with report.case("TEST-NET-1-ban-list-remove", fatal=False) as row:
        initial = b.rpc("listbanned")
        target = ban_candidate(initial)
        try:
            require(b.rpc("setban", [target, "add", 60, False]) is None, "Ban add returned unexpected result")
            require(any(x["address"] == target for x in b.rpc("listbanned")), "Temporary scoped ban missing")
            b.rpc("setban", [target, "remove"])
            require(not any(x["address"] == target for x in b.rpc("listbanned")), "Temporary scoped ban not removed")
            row["subnet"] = target
            record_behavior(report, "setban", "positive")
            record_behavior(report, "listbanned", "positive")
        finally:
            with report.case("cleanup-only-temporary-TEST-NET-1-ban", fatal=False):
                if any(x["address"] == target for x in b.rpc("listbanned")):
                    b.rpc("setban", [target, "remove"])
                require({x["address"] for x in b.rpc("listbanned")} == {x["address"] for x in initial},
                        "Ban baseline changed")


def logging_case(a, report):
    with report.case("logging-net-enable-and-exact-restore", fatal=False):
        initial = a.rpc("logging")
        require("net" in initial, "Runtime net log category unavailable")
        try:
            a.rpc("logging", [["net"], []])
            require(a.rpc("logging")["net"] is True, "Net logging not enabled")
            record_behavior(report, "logging", "positive")
        finally:
            with report.case("cleanup-original-log-category-state", fatal=False):
                a.rpc("logging", [["net"] if initial["net"] else [], [] if initial["net"] else ["net"]])
                require(a.rpc("logging") == initial, "Logging baseline was not restored")


def run(a, b, report, fixture, output):
    """Append independent case results; return summary without changing the wallet ledger."""
    owned = False
    with report.case("network-extra-owned-loopback-Testnet7-guard", fatal=False):
        base = Path(getattr(report, "output", output)).resolve()
        for node in (a, b):
            require(Path(node.directory).resolve().is_relative_to(base), "Node path is outside the owned test output")
            require(node.rpc("getblockchaininfo")["chain"] == "test" and node.rpc("getblockhash", [0]) == GENESIS,
                    "Only Testnet7 is permitted")
            require(node.rpc("getnetworkinfo")["networkactive"] is True, "Expected active owned test network")
            require(all(loopback(x["addr"]) for x in node.rpc("getpeerinfo")), "Non-loopback peer is prohibited")
        require(fixture["genesis"] == GENESIS, "Fixture identity mismatch")
        owned = True
    if not owned:
        return {"status": "BLOCKED", "reason": "Owned loopback Testnet7 safety gate failed"}

    listed = {line.split()[0] for line in a.rpc("help").splitlines() if line and not line.startswith("=")}
    has = lambda method: available(a, report, method, listed)
    tip, height = a.rpc("getbestblockhash"), a.rpc("getblockcount")
    block, found = None, None
    with report.case("block-header-statistics-and-chain-window", fatal=False) as row:
        header = a.rpc("getblockheader", [tip])
        block = a.rpc("getblock", [tip, 1])
        require(header["hash"] == tip and header["height"] == height, "Header identity mismatch")
        require(block["hash"] == tip and block["height"] == height, "Block identity mismatch")
        for method in ("getblockheader", "getblock", "getbestblockhash", "getblockcount"):
            record_behavior(report, method, "positive")
        if has("getblockstats"):
            stats = a.rpc("getblockstats", [tip, ["height", "txs", "total_size", "totalfee", "subsidy"]])
            require(stats["height"] == height and stats["txs"] == len(block["tx"]), "Block statistics mismatch")
            require(0 <= stats["total_size"] <= block["size"] and stats["totalfee"] >= 0, "Invalid block size/fee statistics")
            record_behavior(report, "getblockstats", "positive")
        if has("getchaintxstats"):
            window = min(10, height - 1)
            stats = a.rpc("getchaintxstats", [window, tip])
            require(stats["window_final_block_hash"] == tip and stats["window_block_count"] == window,
                    "Chain transaction statistics window mismatch")
            record_behavior(report, "getchaintxstats", "positive")
        row.update(height=height, blockhash=tip, transaction_count=len(block["tx"]))

    if all(has(x) for x in ("gettxoutproof", "verifytxoutproof", "getrawtransaction")):
        with report.case("funded-transaction-raw-blockhash-and-inclusion-proof", fatal=False) as row:
            found = None
            for offset in range(min(12, height)):
                h = a.rpc("getblockhash", [height - offset])
                candidate = a.rpc("getblock", [h, 1])
                if len(candidate["tx"]) > 1:
                    found = (h, candidate["tx"][1])
                    break
            require(found is not None, "No recent confirmed non-coinbase transaction within 12-block bound")
            blockhash, txid = found
            raw = a.rpc("getrawtransaction", [txid, True, blockhash])
            require(raw["txid"] == txid and raw["blockhash"] == blockhash and raw["confirmations"] >= 1,
                    "Blockhash-scoped raw transaction mismatch")
            proof = a.rpc("gettxoutproof", [[txid], blockhash])
            require(a.rpc("verifytxoutproof", [proof]) == [txid], "Transaction inclusion proof failed")
            for method in ("getrawtransaction", "gettxoutproof", "verifytxoutproof"):
                record_behavior(report, method, "positive")
            row.update(txid=txid, blockhash=blockhash, proof_sha256=hashlib.sha256(bytes.fromhex(proof)).hexdigest())

    if has("submitblock") and has("submitheader"):
        with report.case("valid-known-block-and-header-duplicate-submission", fatal=False):
            require(a.rpc("submitblock", [a.rpc("getblock", [tip, 0])]) == "duplicate", "Known block not classified duplicate")
            require(a.rpc("submitheader", [a.rpc("getblockheader", [tip, False])]) is None, "Known valid header rejected")
            require(a.rpc("getbestblockhash") == tip, "Duplicate submission changed chain tip")
            record_behavior(report, "submitblock", "positive")
            record_behavior(report, "submitheader", "positive")

    if has("verifychain"):
        with report.case("verifychain-level4-six-block-bound", fatal=False):
            require(a.rpc("verifychain", [4, min(6, height)]) is True, "Bounded verifychain failed")
            require(a.rpc("getbestblockhash") == tip, "verifychain changed chain tip")
            record_behavior(report, "verifychain", "positive")
    if has("gettxoutsetinfo"):
        with report.case("current-UTXO-statistics-without-index-assumption", fatal=False) as row:
            stats = a.rpc("gettxoutsetinfo", {"hash_type": "none", "use_index": False})
            require(stats["bestblock"] == tip and stats["height"] == height and stats["txouts"] > 0,
                    "Current UTXO statistics mismatch")
            record_behavior(report, "gettxoutsetinfo", "positive")
            row["txouts"] = stats["txouts"]

    if has("getindexinfo"):
        with report.case("supported-index-status-diagnostics", fatal=False) as row:
            indexes = a.rpc("getindexinfo")
            require(isinstance(indexes, dict), "Index status result is not an object")
            for name, value in indexes.items():
                require(isinstance(value["synced"], bool) and value["best_block_height"] >= 0, "Invalid index status")
                filtered = a.rpc("getindexinfo", [name])
                require(set(filtered) == {name} and filtered[name]["best_block_height"] >= value["best_block_height"],
                        "Filtered index status mismatch")
            row["indexes"] = indexes
            record_behavior(report, "getindexinfo", "positive")
            for name, case_id in (("txindex", "txindex-without-blockhash"), ("basic block filter index", "basic-block-filter"),
                                  ("coinstatsindex", "historical-UTXO-index")):
                if not indexes.get(name, {}).get("synced"):
                    report.cases.append({"id": case_id, "status": "BLOCKED", "reason": "Required index absent or unsynced; no configuration changed"})
            if indexes.get("txindex", {}).get("synced") and found:
                require(a.rpc("getrawtransaction", [found[1], True])["txid"] == found[1], "Synced txindex lookup failed")
            elif indexes.get("txindex", {}).get("synced"):
                report.cases.append({"id": "txindex-without-blockhash", "status": "BLOCKED", "reason": "No bounded recent non-coinbase transaction available"})
            if indexes.get("basic block filter index", {}).get("synced") and has("getblockfilter"):
                value = a.rpc("getblockfilter", [tip, "basic"])
                require(len(value["header"]) == 64 and bool(value["filter"]), "Synced block filter result invalid")
                record_behavior(report, "getblockfilter", "positive")
            if indexes.get("coinstatsindex", {}).get("synced"):
                historical = a.rpc("gettxoutsetinfo", {"hash_type": "muhash", "hash_or_height": height - 1, "use_index": True})
                require(historical["height"] == height - 1 and len(historical["muhash"]) == 64,
                        "Synced historical UTXO index result invalid")

    for method in ("getnetworkinfo", "getnettotals", "getrpcinfo", "getmemoryinfo", "uptime"):
        if has(method):
            with report.case("read-only-control-" + method, fatal=False):
                value = a.rpc(method)
                if method == "getnetworkinfo":
                    require(value["networkactive"] and value["connections"] >= 0, "Invalid network summary")
                elif method == "getnettotals":
                    require(value["totalbytesrecv"] >= 0 and value["totalbytessent"] >= 0, "Invalid network byte counters")
                elif method == "getrpcinfo":
                    require(isinstance(value["active_commands"], list), "Invalid RPC diagnostics")
                elif method == "getmemoryinfo":
                    require(0 <= value["locked"]["used"] <= value["locked"]["total"], "Invalid allocator counters")
                else:
                    require(value >= 0, "Negative uptime")
                record_behavior(report, method, "positive")

    if all(has(x) for x in ("setnetworkactive", "getnetworkinfo")):
        network_toggle(a, b, report)
    if all(has(x) for x in ("addnode", "getaddednodeinfo")):
        added_nodes(a, b, report)
    if all(has(x) for x in ("ping", "disconnectnode", "getpeerinfo")):
        ping_disconnect(a, b, report)
    if has("setban") and has("listbanned"):
        scoped_ban(b, report)
    if has("logging"):
        logging_case(a, report)
    if has("savemempool"):
        with report.case("save-owned-mempool-without-reading-private-state", fatal=False) as row:
            result = a.rpc("savemempool")
            saved = Path(result["filename"]).resolve()
            require(saved.is_relative_to(Path(a.directory).resolve()) and saved.is_file(), "Mempool dump escaped owned node path")
            row["bytes"] = saved.stat().st_size
            record_behavior(report, "savemempool", "positive")
    with report.case("network-extra-final-tip-and-loopback-invariants", fatal=False):
        for node in (a, b):
            require(node.rpc("getbestblockhash") == tip, "Read-only/control suite changed chain tip")
            require(all(loopback(x["addr"]) for x in node.rpc("getpeerinfo")), "Unexpected non-loopback peer")
        ensure_connected(a, b)
    return {"scope": "Owned isolated Testnet7; blockchain/network/control subset", "mined_blocks": 0,
            "wallet_ledger_mutations": 0, "connection_wait_seconds": NETWORK_WAIT_SECONDS,
            "limitations": ["No public-network test", "Index-dependent rows blocked when absent/unsynced",
                            "Method presence/help alone is not behavioral coverage"]}
