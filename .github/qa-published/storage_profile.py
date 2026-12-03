"""Separate genuine Testnet7 storage fork. Never receives main-suite Node objects."""
import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import time
from decimal import Decimal
from pathlib import Path

GENESIS = "14f06e88eec9b21214a1eb54eee3cc03ceaf78ead1b16e40d8a383a5ff3e5e24"
MAGIC = bytes.fromhex("c7ee5a71")
PUB1 = "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
INDEX_OFF = ("-txindex=0", "-blockfilterindex=0", "-coinstatsindex=0", "-txospenderindex=0")
TARGET_POLICY = ("-reindex=1", "-blocksxor=0", "-prune=1", "-walletbroadcast=0", *INDEX_OFF)
REFERENCE_POLICY = ("-blocksxor=0", "-prune=0", "-disablewallet=1", *INDEX_OFF)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def block_id(header):
    return hashlib.sha256(hashlib.sha256(header).digest()).digest()[::-1].hex()


def validate_framing(paths, count, genesis, tip):
    """Integrity/linkage only. Actual Nodes independently perform consensus/PoW validation."""
    seen, previous, ranges = 0, None, {}
    for path in paths:
        data, offset, start = path.read_bytes(), 0, seen
        while offset < len(data):
            if not any(data[offset:]):
                break
            require(offset + 8 <= len(data) and data[offset:offset + 4] == MAGIC, "Invalid raw block frame magic/width")
            size = struct.unpack_from("<I", data, offset + 4)[0]
            require(80 <= size <= 4 * 1024 * 1024 and offset + 8 + size <= len(data), "Truncated/oversized raw block frame")
            header = data[offset + 8:offset + 88]
            current = block_id(header)
            if previous is None:
                require(current == genesis, "Raw fixture genesis mismatch")
            else:
                require(header[4:36][::-1].hex() == previous, "Raw fixture header linkage mismatch")
            previous, seen = current, seen + 1
            require(seen <= count, "Prefix contains a block beyond its declared terminal height")
            offset += size + 8
        ranges[path.name] = {"first": start, "last": seen - 1}
    require(seen == count and previous == tip, "Raw fixture terminal count/hash mismatch")
    return ranges


def validate_fixture(directory, manifest_sha256):
    path = directory / "fixture-manifest.json"
    require(re.fullmatch(r"[a-f0-9]{64}", manifest_sha256) is not None and sha(path) == manifest_sha256,
            "Storage manifest pin mismatch")
    manifest = json.loads(path.read_text())
    require(manifest["genesis"] == GENESIS and manifest["height"] == 1001 and manifest["prefix_height"] == 1000,
            "Expected genuine Testnet7 1001/full and1000/prefix contract")
    bootstrap = directory / "bootstrap.dat"
    require(bootstrap.stat().st_size <= 8 * 1024 * 1024 and sha(bootstrap) == manifest["bootstrap_sha256"],
            "Storage bootstrap hash/size mismatch")
    names = sorted(manifest["prefix_files"])
    require(names and all(re.fullmatch(r"blk[0-9]{5}\.dat", name) for name in names), "Invalid prefix filename")
    require([int(n[3:8]) for n in names] == list(range(len(names))), "Prefix file numbering must be contiguous from zero")
    paths = []
    for name in names:
        source = directory / "prefix-blocks" / name
        record = manifest["prefix_files"][name]
        require(source.resolve().is_relative_to(directory.resolve()), "Prefix escaped fixture directory")
        require(0 < source.stat().st_size == record["bytes"] <= 65536 and sha(source) == record["sha256"],
                "Prefix hash/size mismatch")
        paths.append(source)
    manifest["checked_prefix_ranges"] = validate_framing(paths, 1001, GENESIS, manifest["prefix_tip"])
    validate_framing([bootstrap], 1002, GENESIS, manifest["tip"])
    return manifest, paths, bootstrap


def stage_prefix(paths, records, node_directory):
    destination = node_directory / "testnet7/blocks"
    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
    for source in paths:
        target = destination / source.name
        require(not target.exists(), "Refusing to overwrite a target block file")
        shutil.copyfile(source, target)
        require(sha(target) == records[source.name]["sha256"], "Staged prefix hash mismatch")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def profile_factory(base_node):
    class StorageNode(base_node):
        def __init__(self, binary, directory, report, prefix, env, tag, *, prepare=None,
                     bootstrap=None, target=False, timeout=1800):
            self.directory, self.report, self.timeout = directory, report, timeout
            self.prefix, self.env, self.tag = list(prefix or []), env, tag
            require(Path(binary).is_absolute() and Path(binary).is_file(), "Profile requires an explicit signed-artifact binary path")
            directory.mkdir(mode=0o700)
            (directory / "wallets").mkdir(mode=0o700)
            if prepare:
                prepare(directory)
            self.rpcport, self.p2pport = free_port(), free_port()
            while self.p2pport == self.rpcport:
                self.p2pport = free_port()
            policy = TARGET_POLICY if target else REFERENCE_POLICY
            argv = [str(binary), "-testnet", f"-datadir={directory}", f"-walletdir={directory / 'wallets'}",
                    "-server=1", "-listen=1", "-bind=127.0.0.1", "-rpcbind=127.0.0.1", "-rpcallowip=127.0.0.1",
                    f"-port={self.p2pport}", f"-rpcport={self.rpcport}", "-connect=0", "-dnsseed=0", "-fixedseeds=0",
                    "-discover=0", "-listenonion=0", "-fast-startup=0", "-printtoconsole=0", "-par=1", "-dbcache=64",
                    "-rpcthreads=8", f"-uacomment={tag}", *policy]
            if bootstrap:
                argv.append(f"-loadblock={bootstrap}")
            self.profile_flags = list(policy)
            command = [*self.prefix, *argv]
            if os.name == "posix" and shutil.which("nice"):
                command = ["nice", "-n", "10", *command]
            self.log = open(directory / "console.private.log", "wb")
            try:
                self.process = subprocess.Popen(command, env=env, stdout=self.log, stderr=subprocess.STDOUT)
            except Exception:
                self.log.close()
                raise
            try:
                self.wait(lambda: self.rpc("getblockchaininfo", timeout=10))
            except Exception:
                self.stop()
                raise
    return StorageNode


def mark(report, method, outcome="positive"):
    row = report.rpc_results.setdefault(method, {"success_cases": [], "error_cases": [], "error_codes": []})
    values = row.setdefault(outcome + "_behavior_cases", [])
    if report.current_case not in values:
        values.append(report.current_case)
    native = getattr(report, "behavior", None)
    if callable(native):
        native(method, outcome)


def peer_id(target, expected_tag):
    peers = target.rpc("getpeerinfo", timeout=10)
    require(peers and all(expected_tag in peer["subver"] for peer in peers), "Profile encountered an unexpected peer; never connect main-suite nodes")
    return peers[0]["id"]


def wait_events(target, reference, manifest, report, timeout=120):
    methods = ("waitfornewblock", "waitforblockheight", "waitforblock")
    params = ([timeout * 1000, manifest["prefix_tip"]], [1001, timeout * 1000], [manifest["tip"], timeout * 1000])
    deadline = time.monotonic() + timeout
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        pending = {method: pool.submit(target.rpc, method, value, timeout=timeout + 10) for method, value in zip(methods, params)}
        def active():
            require(not any(future.done() for future in pending.values()), "An event waiter finished before the real block transition")
            names = {entry["method"] for entry in target.rpc("getrpcinfo", timeout=10)["active_commands"]}
            return set(methods).issubset(names)
        try:
            target.wait(active, timeout=min(20, timeout))
            require(target.rpc("getblockcount", timeout=10) == 1000, "Target advanced before storage-only peer connection")
            reference.rpc("addnode", [f"127.0.0.1:{target.p2pport}", "onetry"], timeout=10)
            target.wait(lambda: target.rpc("getbestblockhash", timeout=10) == manifest["tip"],
                        timeout=max(1, deadline - time.monotonic()))
            results = {method: future.result(timeout=max(1, deadline + 10 - time.monotonic())) for method, future in pending.items()}
            require(all(value["hash"] == manifest["tip"] and value["height"] == 1001 for value in results.values()),
                    "Active event waiter did not report the genuine1001 transition")
            peer_id(target, reference.tag)
            peer_id(reference, target.tag)
            for method in methods:
                mark(report, method)
            return {"active_barrier_methods": list(methods), "events": results}
        finally:
            # A failed barrier still releases remaining finite waiters; never leave background RPCs behind.
            if any(not future.done() for future in pending.values()):
                try:
                    reference.rpc("addnode", [f"127.0.0.1:{target.p2pport}", "onetry"], timeout=10)
                except Exception:
                    pass


def wallet_balance(node, wallet):
    return node.rpc("getbalances", wallet=wallet, timeout=10)["mine"]["trusted"]


def abandoned(transaction):
    return transaction.get("abandoned") is True or any(item.get("abandoned") is True for item in transaction.get("details", []))


def expect_pruned(node, blockhash):
    try:
        node.rpc("getblock", [blockhash, 1], timeout=10)
    except Exception as error:
        require(type(error).__name__ == "RpcFailure" and "pruned" in getattr(error, "message", "").lower(),
                "Block read failed for a reason other than actual pruning")
        return getattr(error, "code", None)
    raise AssertionError("Pruned block body unexpectedly remained readable")


def cancel_active_rescan(target, report, wallet="F", timeout=120):
    """Do not claim cancellation when the small scan completes before/at the barrier."""
    result = {"active_scanning_observed": False, "cancellation_proven": False}
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(target.rpc, "rescanblockchain", [0, 1001], wallet, timeout=timeout + 10)
        deadline = time.monotonic() + min(10, timeout)
        while not future.done() and time.monotonic() < deadline:
            scanning = target.rpc("getwalletinfo", wallet=wallet, timeout=10)["scanning"]
            names = {x["method"] for x in target.rpc("getrpcinfo", timeout=10)["active_commands"]}
            if isinstance(scanning, dict) and "rescanblockchain" in names:
                result["active_scanning_observed"] = True
                result["abort_return"] = target.rpc("abortrescan", wallet=wallet, timeout=10)
                break
            time.sleep(0.01)
        if not result["active_scanning_observed"] and not future.done():
            # Cleanup an unobserved operation; this is never a positive cancellation proof.
            target.rpc("abortrescan", wallet=wallet, timeout=10)
        try:
            try:
                finished = future.result(timeout=timeout + 10)
                result["scan_stop_height"] = finished.get("stop_height")
                interrupted = finished.get("stop_height", 1001) < 1001
            except Exception as error:
                require(type(error).__name__ == "RpcFailure" and "rescan aborted" in getattr(error, "message", "").lower(),
                        "Rescan failed for a reason other than requested cancellation")
                result["rescan_abort_code"] = error.code
                interrupted = True
        finally:
            if isinstance(target.rpc("getwalletinfo", wallet=wallet, timeout=10)["scanning"], dict):
                target.rpc("abortrescan", wallet=wallet, timeout=10)
            target.wait(lambda: target.rpc("getwalletinfo", wallet=wallet, timeout=10)["scanning"] is False, timeout=20)
        result["cancellation_proven"] = bool(result["active_scanning_observed"] and result.get("abort_return") is True and interrupted)
        if result["cancellation_proven"]:
            mark(report, "abortrescan")
        return result


def run(target_binary, prefix, env, reference_binary, output, report, base_fixture,
        storage_directory, manifest_sha256, api, *, profile_timeout=1800, event_timeout=120):
    """Own a completely separate pair, retaining private evidence and stopping only that pair."""
    output, storage_directory = Path(output), Path(storage_directory)
    summary = {"isolated_storage_fork": True, "main_suite_nodes_connected": False,
               "extra_blocks_mined": 0, "consensus_overrides": [], "target_policy": list(TARGET_POLICY),
               "reference_policy": list(REFERENCE_POLICY), "profile_timeout_seconds": profile_timeout,
               "event_timeout_seconds": event_timeout}
    number = 0

    @contextlib.contextmanager
    def case(description, owner="storage-target"):
        nonlocal number
        number += 1
        with report.case("SS%02d" % number, fatal=False) as row:
            row.update(description=description, rpc_owner=owner, main_suite_graph="Never connected")
            yield row

    if not (storage_directory / "fixture-manifest.json").is_file():
        report.cases.append({"id": "SS-FIXTURE", "status": "BLOCKED", "reason": "Genuine1001-block producer fixture is not yet complete; original111 fixture is not a substitute"})
        return {**summary, "status": "BLOCKED: await genuine storage fixture"}
    valid = False
    with case("pinned genuine storage fixture and prefix framing/linkage integrity") as row:
        manifest, paths, bootstrap = validate_fixture(storage_directory, manifest_sha256)
        require(base_fixture["genesis"] == GENESIS and "Intentionally public" in base_fixture["key_notice"], "Only known public Testnet7 funding fixture is permitted")
        row.update(height=1001, prefix_height=1000, prefix_files=len(paths), bootstrap_sha256=manifest["bootstrap_sha256"])
        valid = True
    if not valid:
        return {**summary, "status": "NOT RUN: storage fixture integrity prerequisite failed"}

    root = output / "storage-profile.private"
    nodes, target, reference = [], None, None
    stage_ready = False
    try:
        with case("fresh separate profile: target reindex1000, full reference1001", "storage-pair") as row:
            require(root.resolve().is_relative_to(Path(getattr(report, "output", output)).resolve()), "Profile output outside owned report directory")
            root.mkdir(mode=0o700)
            (root / ".DO_NOT_ARCHIVE").write_text("Owned storage Nodes, cookies, wallets, proofs and logs. Exclude entire directory.\n")
            callback = getattr(api, "register_private_path", None)
            if callable(callback):
                callback(root)
            node_type = profile_factory(api.Node)
            tag = secrets.token_hex(4)
            reference = node_type(reference_binary, root / "reference", report, [], os.environ.copy(),
                                  "QAStorageRef-" + tag, bootstrap=bootstrap, timeout=profile_timeout)
            nodes.append(reference)
            target = node_type(target_binary, root / "target", report, prefix, env,
                               "QAStorageTarget-" + tag, target=True, timeout=profile_timeout,
                               prepare=lambda directory: stage_prefix(paths, manifest["prefix_files"], directory))
            nodes.append(target)
            reference.wait(lambda: reference.rpc("getbestblockhash", timeout=10) == manifest["tip"], timeout=profile_timeout)
            target.wait(lambda: target.rpc("getbestblockhash", timeout=10) == manifest["prefix_tip"], timeout=profile_timeout)
            for node, expected in ((target, 1000), (reference, 1001)):
                require(node.rpc("getblockcount", timeout=10) == expected and node.rpc("getblockhash", [0], timeout=10) == GENESIS,
                        "Separate profile height/genesis mismatch")
                require(not node.rpc("getpeerinfo", timeout=10), "Profile connected before explicit storage-only event")
                require(node.rpc("getindexinfo", timeout=10) == {}, "Storage profile must keep every index off")
            require(target.rpc("getblockchaininfo", timeout=10)["pruned"] is True and
                    reference.rpc("getblockchaininfo", timeout=10)["pruned"] is False, "Manual-prune/full-reference policy mismatch")
            row.update(target_height=1000, reference_height=1001, target_binary_sha256=sha(target_binary),
                       reference_binary_sha256=sha(reference_binary), target_policy=list(TARGET_POLICY), reference_policy=list(REFERENCE_POLICY))
            stage_ready = True
        if not stage_ready:
            return {**summary, "status": "NOT RUN: separate profile startup prerequisite failed"}

        transitioned = False
        with case("three genuinely active waiters before full-reference1001 relay") as row:
            row.update(wait_events(target, reference, manifest, report, event_timeout))
            require(target.rpc("getblockcount", timeout=10) == 1001, "Target did not reach1001 after peer event")
            transitioned = True
        if not transitioned:
            return {**summary, "status": "NOT RUN: real1001 event prerequisite failed"}

        wallet_ready = False
        with case("storage F imports only intentionally public scalar1; unbroadcast self transaction and abandon") as row:
            public_desc = target.rpc("getdescriptorinfo", [base_fixture["funding_descriptor"]], timeout=10)["descriptor"]
            require(public_desc.startswith("wpkh(" + PUB1 + ")"), "Funding key must be the explicitly public scalar1")
            target.rpc("createwallet", {"wallet_name": "F", "load_on_startup": False}, timeout=120)
            imported = target.rpc("importdescriptors", [[{"desc": base_fixture["funding_descriptor"], "timestamp": 0}]], "F", timeout=180)
            require(imported[0]["success"], "Storage F descriptor import failed")
            before = wallet_balance(target, "F")
            require(before > Decimal(1), "Storage F mature funding absent")
            destination = target.rpc("getnewaddress", ["storage-self", "bech32"], "F", timeout=10)
            txid = target.rpc("sendtoaddress", {"address": destination, "amount": 0.25, "fee_rate": 2}, "F", timeout=30)
            transaction = target.rpc("gettransaction", [txid], "F", timeout=10)
            require(transaction["confirmations"] == 0 and not abandoned(transaction), "New wallet-only transaction state incorrect")
            require(txid not in target.rpc("getrawmempool", timeout=10) and txid not in reference.rpc("getrawmempool", timeout=10),
                    "walletbroadcast0 transaction entered mempool or relay")
            decoded = target.rpc("decoderawtransaction", [transaction["hex"]], timeout=10)
            inputs = {(entry["txid"], entry["vout"]) for entry in decoded["vin"]}
            target.rpc("abandontransaction", [txid], "F", timeout=10)
            require(abandoned(target.rpc("gettransaction", [txid], "F", timeout=10)), "Wallet transaction not marked abandoned")
            require(wallet_balance(target, "F") == before, "Abandon did not restore exact prior balance")
            available = {(entry["txid"], entry["vout"]) for entry in target.rpc("listunspent", wallet="F", timeout=10)}
            require(inputs.issubset(available), "Abandon did not restore original wallet inputs")
            require(not target.rpc("getrawmempool", timeout=10) and not reference.rpc("getrawmempool", timeout=10), "Wallet-only test caused network transaction")
            mark(report, "abandontransaction")
            row.update(txid=txid, abandoned=True, exact_balance_restored=True, inputs_restored=len(inputs), relay=False)
            wallet_ready = True
        if not wallet_ready:
            return {**summary, "status": "NOT RUN: storage wallet prerequisite failed"}

        with case("genuine active rescan cancellation with scanning/RPC barrier") as row:
            outcome = cancel_active_rescan(target, report)
            row.update(outcome)
            if not outcome["cancellation_proven"]:
                row.update(status="NOT RUN", reason="Scan completed too quickly or abort raced completion; active cancellation is not fabricated")

        captured = False
        with case("capture real block1 coinbase/proof; no-key watch wallet baseline") as row:
            blockhash = target.rpc("getblockhash", [1], timeout=10)
            block = target.rpc("getblock", [blockhash, 2], timeout=10)
            coinbase = block["tx"][0]
            outputs = [v for v in coinbase["vout"] if v["scriptPubKey"].get("address") == base_fixture["funding_address"]]
            require(len(outputs) == 1, "Block1 funding output missing/ambiguous")
            value, vout = Decimal(str(outputs[0]["value"])), outputs[0]["n"]
            require(value * Decimal(100000000) == (1 << 32), "Block1 reward is not genuine Sugarchain2^32 base units")
            txid = coinbase["txid"]
            raw = target.rpc("getrawtransaction", [txid, False, blockhash], timeout=10)
            proof = target.rpc("gettxoutproof", [[txid], blockhash], timeout=10)
            require(target.rpc("verifytxoutproof", [proof], timeout=10) == [txid], "Captured block1 proof invalid")
            (root / "block1-proof.private.json").write_text(json.dumps({"txid": txid, "blockhash": blockhash, "raw": raw, "proof": proof}) + "\n")
            target.rpc("createwallet", {"wallet_name": "storage-watch", "disable_private_keys": True, "blank": True, "load_on_startup": False}, timeout=30)
            require(target.rpc("importdescriptors", [[{"desc": public_desc, "timestamp": "now"}]], "storage-watch", timeout=180)[0]["success"], "Watch descriptor import failed")
            require(target.rpc("getwalletinfo", wallet="storage-watch", timeout=10)["private_keys_enabled"] is False, "Watch profile unexpectedly has private keys")
            try:
                target.rpc("gettransaction", [txid, True], "storage-watch", timeout=10)
            except Exception as error:
                require(type(error).__name__ == "RpcFailure" and error.code == -5, "Watch transaction check failed unexpectedly")
            else:
                target.rpc("removeprunedfunds", [txid], "storage-watch", timeout=10)
            baseline = wallet_balance(target, "storage-watch")
            require(target.rpc("gettxout", [txid, vout, True], timeout=10)["value"] == value, "Captured coinbase UTXO not available")
            row.update(blockhash=blockhash, txid=txid, reward_base_units=1 << 32, no_private_keys=True)
            captured = True
        if not captured:
            return {**summary, "status": "NOT RUN: pre-prune proof/watch prerequisite failed"}

        pruned = False
        with case("real manual prune500 deletes complete raw files; header and UTXO survive") as row:
            blocks_dir = target.directory / "testnet7/blocks"
            before_files = {p.name for p in blocks_dir.glob("blk*.dat")}
            returned = target.rpc("pruneblockchain", [500], timeout=60)
            target.wait(lambda: bool(before_files - {p.name for p in blocks_dir.glob("blk*.dat")}), timeout=20)
            deleted = sorted(before_files - {p.name for p in blocks_dir.glob("blk*.dat")})
            require(deleted and returned >= 1, "Manual pruning did not delete eligible full files")
            error_code = expect_pruned(target, blockhash)
            require(target.rpc("getblockheader", [blockhash], timeout=10)["hash"] == blockhash, "Pruning removed known header")
            require(target.rpc("gettxout", [txid, vout, True], timeout=10)["value"] == value, "Pruning changed UTXO state")
            require(target.rpc("getbestblockhash", timeout=10) == manifest["tip"], "Pruning changed active tip")
            mark(report, "pruneblockchain")
            row.update(requested_height=500, returned_height=returned, deleted_raw_files=deleted, body_error_code=error_code,
                       header_retained=True, UTXO_retained=True)
            pruned = True
        if not pruned:
            return {**summary, "status": "NOT RUN: actual pruning prerequisite failed"}

        with case("genuine importprunedfunds credit and removal restore exact watch balance") as row:
            require(target.rpc("verifytxoutproof", [proof], timeout=10) == [txid], "Proof stopped working after body pruning")
            target.rpc("importprunedfunds", [raw, proof], "storage-watch", timeout=10)
            require(wallet_balance(target, "storage-watch") == baseline + value, "Pruned-fund import did not credit exact block1 reward")
            target.rpc("removeprunedfunds", [txid], "storage-watch", timeout=10)
            require(wallet_balance(target, "storage-watch") == baseline, "Removing imported funds did not restore prior balance")
            mark(report, "importprunedfunds");mark(report, "removeprunedfunds")
            row.update(imported_base_units=1 << 32, exact_baseline_restored=True)

        with case("actual getblockfrompeer retrieves missing old body from full storage reference") as row:
            expect_pruned(target, blockhash)
            full_peer = peer_id(target, reference.tag)
            require(target.rpc("getblockfrompeer", [blockhash, full_peer], timeout=10) == {}, "Block fetch request was not accepted")
            target.wait(lambda: target.rpc("getblock", [blockhash, 1], timeout=10)["hash"] == blockhash, timeout=120)
            require(target.rpc("getbestblockhash", timeout=10) == manifest["tip"], "Old-body retrieval changed active tip")
            require(reference.rpc("getbestblockhash", timeout=10) == manifest["tip"], "Reference active tip changed")
            mark(report, "getblockfrompeer")
            row.update(blockhash=blockhash, full_reference_peer=full_peer, old_body_retrieved=True, active_tip_unchanged=True)
        summary.update(status="Named separate-profile cases attempted; use per-case results", final_height=1001,
                       main_A_B_F_untouched=True)
        return summary
    finally:
        for node in reversed(nodes):
            with case("stop only owned separate storage process", "storage-pair-cleanup"):
                node.stop()
