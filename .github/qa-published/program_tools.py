"""Functional tests of published target helpers; private files never enter reports."""
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import time
from decimal import Decimal
from pathlib import Path

GENESIS = "14f06e88eec9b21214a1eb54eee3cc03ceaf78ead1b16e40d8a383a5ff3e5e24"
PUB1 = "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
PUB2 = "02c6047f9441ed7d6d3045406e95c07cd85c778e4b8cef3ca7abac09b95c709ee5"


def require(value, message):
    if not value:
        raise AssertionError(message)


def known_public_F_key():
    payload = b"\xef" + (1).to_bytes(32, "big") + b"\x01"
    data = payload + hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    alphabet, number, value = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz", int.from_bytes(data, "big"), ""
    while number:
        number, digit = divmod(number, 58)
        value = alphabet[digit] + value
    return value


def private_write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)


def compact_target(bits):
    size, word = bits >> 24, bits & 0x007FFFFF
    require(not bits & 0x00800000 and word != 0, "Invalid compact positive target")
    return word << (8 * (size - 3)) if size >= 3 else word >> (8 * (3 - size))


def grind_candidate(original, median_time, now, merkle):
    require(len(original) == 80 and len(merkle) == 32, "Header/merkle width mismatch")
    header = bytearray(original)
    header[36:68] = merkle
    struct.pack_into("<I", header, 68, max(int(median_time) + 1, int(now)))
    struct.pack_into("<I", header, 76, 0)
    # Preserve version, known parent and already-valid contextual difficulty.
    return bytes(header)


class Runner:
    def __init__(self, binaries, prefix, env, directory):
        self.binaries, self.prefix, self.env = binaries, list(prefix or []), env
        self.directory, self.calls, self.resource = directory, {}, {}
        self.counter = 0

    def binary(self, name):
        return self.binaries.get(name) or self.binaries.get(name + ".exe")

    def call(self, name, args, *, timeout=120, success=True, grind=False):
        binary = self.binary(name)
        require(binary is not None, "Target helper absent: " + name)
        require(Path(binary).is_absolute() and Path(binary).is_file(), "Target helper must be an explicit existing artifact path")
        argv = [*self.prefix, str(binary), *map(str, args)]
        kwargs = {}
        if grind and platform.system() == "Linux":
            require(shutil.which("nice") and shutil.which("taskset") and hasattr(os, "sched_getaffinity"),
                    "Linux grind requires nice and taskset")
            allowed = os.sched_getaffinity(0)
            require(bool(allowed), "No permitted CPU for grind")
            cpu = min(allowed)
            argv = ["nice", "-n", "15", "taskset", "-c", str(cpu), *argv]
            self.resource = {"linux_affinity": [cpu], "nice_increment_requested": 15}
        elif grind and platform.system() == "Darwin":
            require(shutil.which("nice"), "Mac grind requires nice")
            argv = ["nice", "-n", "15", *argv]
            self.resource = {"nice_increment_requested": 15}
        elif grind and os.name == "nt":
            kwargs["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS
            self.resource = {"priority": "BELOW_NORMAL"}
        self.counter += 1
        record = self.directory / ("helper-%03d" % self.counter)
        self.calls[name] = self.calls.get(name, 0) + 1
        try:
            completed = subprocess.run(argv, env=self.env, capture_output=True, timeout=timeout, **kwargs)
        except subprocess.TimeoutExpired as error:
            private_write(record.with_suffix(".stdout.private"), error.stdout or b"")
            private_write(record.with_suffix(".stderr.private"), error.stderr or b"")
            raise AssertionError(name + " exceeded its declared helper timeout") from None
        private_write(record.with_suffix(".stdout.private"), completed.stdout)
        private_write(record.with_suffix(".stderr.private"), completed.stderr)
        if success:
            require(completed.returncode == 0, name + " failed, exit=" + str(completed.returncode) + "; diagnostics retained privately")
        return completed


def find_wallet(directory, name):
    paths = [path for path in directory.rglob("wallet.dat") if path.parent.name == name]
    require(len(paths) == 1, "Expected exactly one tool-created wallet file")
    return paths[0].parent


def run(binaries, prefix, env, output, report, target_node, reference_node, fixture, api=None):
    output = Path(output)
    summary = {"extra_full_blocks": 0, "transaction_broadcasts": 0, "A_B_ledger_mutations": 0,
               "private_files_excluded_from_archives": True, "utility_grind_samples": 3,
               "scope": "Actual target binaries/prefix; no help-only functional passes"}
    number = 0

    @contextlib.contextmanager
    def case(description):
        nonlocal number
        number += 1
        with report.case("PT%02d" % number, fatal=False) as row:
            row.update(description=description, program_owner="target")
            yield row

    root = output / "program-tools.private"
    ready = False
    with case("owned Testnet7 target/reference and private tool directory"):
        base = Path(getattr(report, "output", output)).resolve()
        require(root.resolve().is_relative_to(base), "Private tool output outside owned report output")
        for node in (target_node, reference_node):
            require(Path(node.directory).resolve().is_relative_to(base), "Node outside owned output")
            require(node.rpc("getblockhash", [0]) == GENESIS, "Helper tests require Testnet7")
        require("Intentionally public" in fixture["key_notice"] and
                fixture["funding_descriptor"].startswith("wpkh(" + known_public_F_key() + ")"),
                "Only the intentionally public scalar1 F fixture is permitted")
        root.mkdir(mode=0o700)
        private_write(root / ".DO_NOT_ARCHIVE", b"Synthetic wallets, dumps, signing registers and helper output; exclude this entire directory.\n")
        callback = getattr(api, "register_private_path", None)
        if callable(callback):
            callback(root)
        ready = True
    if not ready:
        return {**summary, "status": "NOT RUN: owned-node/private-state prerequisite failed"}
    runner = Runner(binaries, prefix, env, root)
    initial_tip = target_node.rpc("getbestblockhash")
    initial_pool = set(target_node.rpc("getrawmempool"))

    # Tool-wallet files are new, unfunded descriptor wallets. Never open user files.
    if runner.binary("sugarchain-wallet"):
        address, original_dir = None, None
        data = root / "wallet-data"
        (data / "testnet7/wallets").mkdir(parents=True, mode=0o700)
        original, restored = "program-original", "program-restored"
        wallet_args = ["-testnet", "-datadir=" + str(data)]
        with case("wallet tool create/info and target RPC address generation") as row:
            runner.call("sugarchain-wallet", [*wallet_args, "-wallet=" + original, "create"])
            original_dir = find_wallet(data, original)
            info = runner.call("sugarchain-wallet", [*wallet_args, "-wallet=" + original, "info"])
            require(b"sqlite" in info.stdout.lower(), "Created wallet info did not identify SQLite")
            loaded = None
            try:
                loaded = target_node.rpc("loadwallet", [str(original_dir), False])["name"]
                address = target_node.rpc("getnewaddress", ["program-tools", "bech32"], loaded)
                require(address.startswith("tugar1q") and target_node.rpc("getaddressinfo", [address], loaded)["ismine"],
                        "Tool-created wallet does not own generated Testnet7 address")
            finally:
                if loaded is not None:
                    target_node.rpc("unloadwallet", [loaded, False])
            row.update(format="sqlite", original_unloaded_before_dump=True)
        if address and original_dir:
            with case("wallet tool private dump/createfromdump ownership round-trip") as row:
                dump = root / "wallet-records.private.dump"
                runner.call("sugarchain-wallet", [*wallet_args, "-wallet=" + original, "-dumpfile=" + str(dump), "dump"])
                require(dump.is_file() and dump.stat().st_size > 0, "Wallet dump file absent/empty")
                dump.chmod(0o600)
                runner.call("sugarchain-wallet", [*wallet_args, "-wallet=" + restored, "-dumpfile=" + str(dump), "createfromdump"])
                recreated = find_wallet(data, restored)
                loaded = None
                try:
                    loaded = target_node.rpc("loadwallet", [str(recreated), False])["name"]
                    require(target_node.rpc("getaddressinfo", [address], loaded)["ismine"], "Dump-restored wallet lost generated address")
                    require(target_node.rpc("getwalletinfo", wallet=loaded)["private_keys_enabled"], "Restored wallet unexpectedly lacks private keys")
                finally:
                    if loaded is not None:
                        target_node.rpc("unloadwallet", [loaded, False])
                row.update(same_address_owned=True, private_dump_bytes=dump.stat().st_size, dump_content="Never recorded")
        with case("wallet tool wrong-command exit status") as row:
            bad = runner.call("sugarchain-wallet", [*wallet_args, "not-a-valid-command"], success=False)
            require(bad.returncode == 1, "Unknown wallet-tool command must exit1, without crashing")
            row.update(invalid_exit_code=bad.returncode, expected_exit_code=1)
    else:
        report.cases.append({"id": "PT-WALLET", "status": "N/A", "reason": "Helper not present in authenticated package"})

    if runner.binary("sugarchain-tx"):
        with case("tx tool create/JSON/txid and all requested mutations") as row:
            mutations = ["nversion=2", "locktime=0", "in=" + "11" * 32 + ":0", "in=" + "22" * 32 + ":1",
                         "outaddr=0.1:" + fixture["funding_address"], "outdata=0:deadbeef",
                         "outpubkey=0.1:" + PUB1, "outmultisig=0.1:1:2:" + PUB1 + ":" + PUB2,
                         "outscript=0.1:0x51"]
            raw = runner.call("sugarchain-tx", ["-testnet", "-create", *mutations]).stdout.decode().strip()
            decoded = json.loads(runner.call("sugarchain-tx", ["-testnet", "-json", raw]).stdout, parse_float=Decimal)
            independent = target_node.rpc("decoderawtransaction", [raw])
            require(len(decoded["vin"]) == 2 and len(decoded["vout"]) == 5, "TX mutation counts incorrect")
            require(decoded["txid"] == independent["txid"], "TX tool and target RPC disagree on txid")
            txid = runner.call("sugarchain-tx", ["-testnet", "-txid", raw]).stdout.decode().strip()
            require(txid == decoded["txid"], "TX tool txid output mismatch")
            edited = json.loads(runner.call("sugarchain-tx", ["-testnet", "-json", raw, "delin=1", "delout=4"]).stdout)
            require(len(edited["vin"]) == 1 and len(edited["vout"]) == 4, "TX deletion mutations incorrect")
            row.update(created_inputs=2, created_outputs=5, edited_inputs=1, edited_outputs=4,
                       scope="One valid form per mutation; unsigned synthetic inputs; never broadcast")
        with case("tx tool malformed input exit status") as row:
            bad = runner.call("sugarchain-tx", ["-testnet", "not-hex"], success=False)
            require(bad.returncode == 1, "Malformed transaction must exit1, without crashing")
            row.update(invalid_exit_code=bad.returncode, expected_exit_code=1)
        with case("actual tx-tool signing via PRIVATE JSON registers; target acceptance only") as row:
            coins = reference_node.rpc("listunspent", [101, 9999999, [fixture["funding_address"]]], "F")
            require(coins, "No existing mature F-payout UTXO for helper signing")
            coin = coins[0]
            require(coin["confirmations"] >= 101 and coin["address"] == fixture["funding_address"], "Signing UTXO is not mature known F payout")
            amount = Decimal(str(coin["amount"]))
            privatekeys, prevtxs = root / "privatekeys.json", root / "prevtxs.json"
            private_write(privatekeys, json.dumps([known_public_F_key()]).encode())
            previous = [{"txid": coin["txid"], "vout": coin["vout"], "scriptPubKey": coin["scriptPubKey"], "amount": str(amount)}]
            private_write(prevtxs, json.dumps(previous).encode())
            signed = runner.call("sugarchain-tx", ["-testnet", "-create", "in=" + coin["txid"] + ":" + str(coin["vout"]),
                          "outaddr=" + format(amount - Decimal("0.00001000"), ".8f") + ":" + fixture["funding_address"],
                          "load=privatekeys:" + str(privatekeys), "load=prevtxs:" + str(prevtxs), "sign=ALL"]).stdout.decode().strip()
            accepted = target_node.rpc("testmempoolaccept", [[signed]])[0]
            require(accepted["allowed"], "Published tx-tool signed transaction failed target validation")
            require(set(target_node.rpc("getrawmempool")) == initial_pool, "Acceptance-only check mutated target mempool")
            row.update(accepted=True, existing_input_confirmations=coin["confirmations"], signature_source="Actual target CLI; PRIVATE file registers",
                       broadcast=False, fee_base_units=1000)
    else:
        report.cases.append({"id": "PT-TX", "status": "N/A", "reason": "Helper not present in authenticated package"})

    if runner.binary("sugarchain-util"):
        with case("util grind consensus-positive obligation (known published defect; not XFAIL)") as row:
            require(target_node.rpc("getblockhash", [fixture["height"]]) == fixture["tip"], "Fixture parent not known on target chain")
            original = bytes.fromhex(target_node.rpc("getblockheader", [fixture["tip"], False]))
            known = target_node.rpc("getblockheader", [fixture["tip"]])
            parent = target_node.rpc("getblockheader", [known["previousblockhash"]])
            samples = []
            for sample in range(3):
                candidate = grind_candidate(original, parent["mediantime"], time.time(), hashlib.sha256(os.urandom(32)).digest())
                completed = runner.call("sugarchain-util", ["-testnet", "grind", candidate.hex()], timeout=60, grind=True)
                solved = bytes.fromhex(completed.stdout.decode().strip())
                require(len(solved) == 80 and solved[:76] == candidate[:76], "Grind changed non-nonce header fields")
                target = compact_target(struct.unpack_from("<I", solved, 72)[0])
                double_sha = hashlib.sha256(hashlib.sha256(solved).digest()).digest()
                require(int.from_bytes(double_sha, "little") <= target, "Utility failed even its doubleSHA header target")
                value = {"sample": sample, "header_sha256": hashlib.sha256(solved).hexdigest(), "doubleSHA_target_met": True}
                try:
                    value["accepted_by_Testnet7"] = target_node.rpc("submitheader", [solved.hex()]) is None
                except Exception as error:
                    if type(error).__name__ != "RpcFailure":
                        raise
                    value.update(accepted_by_Testnet7=False, code=error.code,
                                 reason="high-hash" if "high-hash" in getattr(error, "message", "") else "Other consensus rejection")
                samples.append(value)
            row.update(samples=samples, resource_policy=runner.resource, known_finding="UTIL-GRIND-YESPOWER",
                       source_evidence="bitcoin-util.cpp grind_task uses header.GetHash; Testnet7 requires YespowerSugar")
            require(all(item["accepted_by_Testnet7"] for item in samples),
                    "Published util grind output fails unchanged Testnet7 consensus; this is a real positive-case FAIL, not a passing negative")
    else:
        report.cases.append({"id": "PT-UTIL", "status": "N/A", "reason": "Helper not present in authenticated package"})
    with case("program tools leave active chain/mempool unchanged"):
        require(target_node.rpc("getbestblockhash") == initial_tip, "Program tool tests changed active chain")
        require(set(target_node.rpc("getrawmempool")) == initial_pool, "Program tool tests broadcast/mutated mempool")
    summary["helper_call_counts"] = runner.calls
    return summary
