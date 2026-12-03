#!/usr/bin/env python3
"""Published binaries only. No builds, public peers, private evidence uploads or mining shortcuts."""
import argparse
import base64
import contextlib
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace
from qa_indexes import QA_INDEX_FLAGS, wait_for_indexes
from decimal import Decimal
from pathlib import Path

GENESIS = "14f06e88eec9b21214a1eb54eee3cc03ceaf78ead1b16e40d8a383a5ff3e5e24"
HELPERS = ("sugarchain", "sugarchaind", "sugarchain-cli", "sugarchain-qt",
           "sugarchain-wallet", "sugarchain-tx", "sugarchain-util")


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str) + "\n")


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def sanitize(text, secrets_to_hide=()):
    text = str(text)
    for secret in sorted((x for x in secrets_to_hide if x), key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"\b[tx]prv[1-9A-HJ-NP-Za-km-z]{40,}\b", "[PRIVATE_KEY]", text)
    text = re.sub(r"\b[5KL9c][1-9A-HJ-NP-Za-km-z]{49,51}\b", "[PRIVATE_KEY]", text)
    text = re.sub(r"\b(?:wpkh|pkh|tr|wsh|sh|multi|sortedmulti)\([^\s]+", "[DESCRIPTOR]", text)
    text = re.sub(r"\b[0-9a-fA-F]{64}\b", "[256BIT_VALUE]", text)
    text = re.sub(r"__cookie__:[^\s]+", "[COOKIE]", text)
    return " ".join(text.split())[:300]


class CommandFailure(Exception):
    def __init__(self, program, code, message):
        super().__init__(program, code)
        self.code, self.message = code, sanitize(message)


def command(argv, *, env=None, timeout=90):
    p = subprocess.run([str(a) for a in argv], env=env, capture_output=True, timeout=timeout)
    if p.returncode:
        raise CommandFailure(Path(str(argv[0])).name, p.returncode,
                             (p.stderr or p.stdout).decode(errors="replace"))
    return p.stdout.decode(errors="replace")


def download(url, path, limit=256 * 1024 * 1024):
    require(url.startswith("https://github.com/"), "Download URL must be a GitHub HTTPS asset")
    with urllib.request.urlopen(url, timeout=120) as response, open(path, "wb") as out:
        total = 0
        while block := response.read(1024 * 1024):
            total += len(block)
            require(total <= limit, "Download size limit exceeded")
            out.write(block)


def verify_release(directory, config, key):
    """Verify clear-signed manifest, then bind the independently downloaded plaintext."""
    directory.mkdir(parents=True, exist_ok=True)
    base = f"https://github.com/{config['repository']}/releases/download/{config['release']}/"
    for name in ("SHA256SUMS", "SHA256SUMS.asc"):
        download(base + name, directory / name, 128 * 1024)
    home = directory / "gpg"
    home.mkdir(mode=0o700)
    command(["gpg", "--batch", "--homedir", home, "--import", key])
    exported = subprocess.check_output(["gpg", "--batch", "--homedir", str(home),
                                        "--export", config["signer_fingerprint"]])
    require(bool(exported), "Pinned public key was not imported")
    (home / "trusted.gpg").write_bytes(exported)
    # Keep authenticated plaintext on stdout: gpgv2.5.21 can leave --output
    # files under a .part name despite returning success. Never reuse that file.
    verifier = subprocess.run(["gpgv", "--homedir", str(home), "--keyring", str(home / "trusted.gpg"),
                               "--status-fd", "2", "--output", "-", str(directory / "SHA256SUMS.asc")],
                              capture_output=True, timeout=90)
    if verifier.returncode:
        raise CommandFailure("gpgv", verifier.returncode, verifier.stderr.decode(errors="replace"))
    status = verifier.stderr.decode(errors="replace")
    valid = [line.split() for line in status.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")]
    require(any(config["signer_fingerprint"] in line for line in valid),
            "Signature did not use the pinned signer or an authorized signing subkey")
    signed = verifier.stdout.decode().splitlines()
    require(signed == (directory / "SHA256SUMS").read_text().splitlines(),
            "Plain manifest differs from authenticated clear-signed text")
    (directory / "verified.txt").write_bytes(verifier.stdout)
    sums = {}
    for line in signed:
        m = re.fullmatch(r"([a-fA-F0-9]{64}) [ *](.+)", line)
        if m:
            require(m[2] not in sums, "Duplicate asset in signed manifest")
            sums[m[2]] = m[1].lower()
    require(sums, "Signed checksum manifest is empty")
    return base, sums


def extract(archive, destination):
    destination.mkdir(parents=True)
    if archive.name.endswith(".zip"):
        # ditto preserves framework symlinks, modes and Apple bundle metadata.
        require(sys.platform == "darwin", "Mac GUI ZIP checks require a native Mac runner")
        command(["ditto", "-x", "-k", archive, destination])
    else:
        with tarfile.open(archive) as tar:
            require(hasattr(tarfile, "data_filter"), "Python tar data filter is required")
            tar.extractall(destination, filter="data")


def fetch(base, sums, name, directory):
    require(name in sums, "Asset missing from authenticated manifest")
    archive = directory / name
    download(base + name, archive)
    require(sha(archive) == sums[name], "Published asset checksum mismatch")
    destination = directory / (name + ".unpacked")
    extract(archive, destination)
    return destination


def find_binary(root, name):
    found = [p for p in root.rglob(name) if p.is_file() and p.parent.name in ("bin", "libexec", "daemon", "MacOS")]
    if not found:
        return None
    # Packaged dispatch symlinks are legitimate aliases; prefer the bin entry.
    return sorted(found, key=lambda p: (p.parent.name != "bin", len(str(p))))[0]


def abi(path, target):
    with path.open("rb") as executable:
        data = executable.read(64)
    if data[:4] == b"\x7fELF":
        require((data[4], data[5]) == (target["elf_class"], target["elf_data"]),
                "ELF class/endianness mismatch")
        endian = "<" if data[5] == 1 else ">"
        require(struct.unpack_from(endian + "H", data, 18)[0] == target["elf_machine"],
                "ELF architecture mismatch")
        if "elf_flags_mask" in target:
            flags = struct.unpack_from(endian + "I", data, 48 if data[4] == 2 else 36)[0]
            require(flags & target["elf_flags_mask"] == target["elf_flags_value"], "ELF calling-convention ABI flags mismatch")
        return "ELF:class=%d:data=%d:machine=%d" % (data[4], data[5], target["elf_machine"])
    if data[:4] == b"\xcf\xfa\xed\xfe":
        require(struct.unpack_from("<I", data, 4)[0] == target["macho_cpu"], "Mach-O CPU mismatch")
        return "Mach-O:" + str(target["macho_cpu"])
    raise AssertionError("Expected a target-native ELF or thin Mach-O executable")


class Report:
    def __init__(self, output, target):
        self.output, self.target, self.cases = output, target, []
        self.tested, self.rpc_results, self.current_case = set(), {}, "prerequisite"
        self.behavior_results, self.secrets_to_hide = {}, set()

    def diagnostic(self, error):
        result = {"error": type(error).__name__}
        if isinstance(error, (RpcFailure, CommandFailure)):
            result.update(code=error.code, reason=sanitize(error.message, self.secrets_to_hide))
        elif isinstance(error, AssertionError):
            result["reason"] = sanitize(str(error), self.secrets_to_hide)
        elif isinstance(error, FileNotFoundError):
            result["reason"] = "Missing executable or file"
            result["missing_basename"] = Path(str(error.filename)).name
        return result

    def behavior(self, method, outcome):
        require(outcome in ("positive", "negative"), "Invalid behavioral outcome")
        row = self.behavior_results.setdefault(method, {"positive": [], "negative": []})
        if self.current_case not in row[outcome]:
            row[outcome].append(self.current_case)

    @contextlib.contextmanager
    def case(self, name, fatal=True):
        start = time.monotonic()
        row = {"id": name, "status": "PASS"}
        previous, self.current_case = self.current_case, name
        try:
            yield row
        except Exception as error:
            row.update(status="FAIL", **self.diagnostic(error))
            if fatal:
                raise
        finally:
            row["seconds"] = round(time.monotonic() - start, 3)
            self.cases.append(row)
            dump(self.output / "results.json", self.cases)
            self.current_case = previous

    def rpc_result(self, method, code=None):
        row = self.rpc_results.setdefault(method, {"success_cases": [], "error_cases": [], "error_codes": []})
        field = "success_cases" if code is None else "error_cases"
        if self.current_case not in row[field]:
            row[field].append(self.current_case)
        if code is not None and code not in row["error_codes"]:
            row["error_codes"].append(code)

    def finish(self, metadata):
        result = {"schema": 1, "target": self.target, **metadata, "cases": self.cases}
        dump(self.output / "summary.json", result)
        dump(self.output / "public-results.json", result)
        encoded = json.dumps(result, separators=(",", ":"), default=str)
        require(len(encoded.encode()) <= 96 * 1024, "Sanitized report exceeded log budget")
        print("PUBLISHED_ARTIFACT_QA_JSON_BEGIN")
        for start in range(0, len(encoded), 4000):
            print(encoded[start:start + 4000])
        print("PUBLISHED_ARTIFACT_QA_JSON_END")


class RpcFailure(Exception):
    def __init__(self, code, message=""):
        super().__init__(code)
        self.code, self.message = code, message


def reject(call):
    try:
        call()
    except RpcFailure as error:
        return error.code
    raise AssertionError("Expected RPC rejection")


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Node:
    def __init__(self, binary, directory, report, prefix=(), env=None, bootstrap=None, timeout=900, *, walletcrosschain=False):
        self.directory, self.report, self.timeout = directory, report, timeout
        self.prefix, self.env = list(prefix), env
        directory.mkdir()
        (directory / "wallets").mkdir()
        self.rpcport, self.p2pport = port(), port()
        while self.p2pport == self.rpcport:
            self.p2pport = port()
        args = [binary, "-testnet", f"-datadir={directory}", "-server=1", "-listen=1",
                "-bind=127.0.0.1", "-discover=0", "-dnsseed=0", "-fixedseeds=0",
                "-listenonion=0", "-connect=0", "-fast-startup=0", *QA_INDEX_FLAGS, "-printtoconsole=0",
                f"-port={self.p2pport}", f"-rpcport={self.rpcport}", "-rpcbind=127.0.0.1",
                "-rpcallowip=127.0.0.1", f"-walletdir={directory / 'wallets'}", "-par=1"]
        if walletcrosschain:
            args.append("-walletcrosschain=1")
        self.binary = str(binary)
        self.qa_walletcrosschain = bool(walletcrosschain)
        self.qa_launch_args = [str(arg) for arg in args]
        if bootstrap:
            args.append(f"-loadblock={bootstrap}")
        self.qa_launch_args = [str(arg) for arg in args]
        self.log = open(directory / "console.private.log", "wb")
        self.process = subprocess.Popen([*self.prefix, *map(str, args)], env=env,
                                        stdout=self.log, stderr=subprocess.STDOUT)
        try:
            self.wait(lambda: self.rpc("getblockchaininfo"))
        except Exception:
            self.stop()
            raise

    def rpc(self, method, params=(), wallet=None, *, timeout=None):
        self.report.tested.add(method)
        if method in ("encryptwallet", "walletpassphrase", "walletpassphrasechange"):
            if isinstance(params, (list, tuple)):
                self.report.secrets_to_hide.update(x for x in params if isinstance(x, str))
        if isinstance(params, dict) and isinstance(params.get("passphrase"), str):
            self.report.secrets_to_hide.add(params["passphrase"])
        cookie = (self.directory / "testnet7/.cookie").read_text().strip()
        address = f"http://127.0.0.1:{self.rpcport}/"
        if wallet is not None:
            address += "wallet/" + urllib.parse.quote(wallet, safe="")
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        headers = {"Authorization": "Basic " + base64.b64encode(cookie.encode()).decode(),
                   "Content-Type": "application/json"}
        request = urllib.request.Request(address, payload, headers)
        try:
            response = urllib.request.urlopen(request, timeout=self.timeout if timeout is None else min(self.timeout, timeout))
        except urllib.error.HTTPError as error:
            response = error
        body = json.load(response, parse_float=Decimal)
        if body.get("error"):
            self.report.rpc_result(method, body["error"]["code"])
            raise RpcFailure(body["error"]["code"], body["error"].get("message", ""))
        self.report.rpc_result(method)
        return body["result"]

    def wait(self, predicate, timeout=None):
        deadline = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < deadline:
            require(self.process.poll() is None, "Owned test node exited unexpectedly")
            try:
                result = predicate()
                if result:
                    return result
            except (OSError, RpcFailure, ValueError):
                pass
            time.sleep(0.5)
        raise AssertionError("Owned node operation timed out")

    def stop(self):
        if self.process.poll() is None:
            try:
                self.rpc("stop")
                self.process.wait(timeout=45)
            except Exception:
                self.process.terminate()
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        self.log.close()


def check_fixture(directory, expected):
    manifest = directory / "fixture-manifest.json"
    require(sha(manifest) == expected, "Fixture manifest pin mismatch")
    value = json.loads(manifest.read_text(), parse_float=Decimal)
    require(value["network"] == "ISOLATED-TESTNET7" and value["genesis"] == GENESIS,
            "Fixture identity mismatch")
    require(value.get("consensus_overrides") == [], "Consensus override fixture is prohibited")
    bootstrap = directory / "bootstrap.dat"
    require(sha(bootstrap) == value["bootstrap_sha256"], "Bootstrap hash mismatch")
    require(bootstrap.stat().st_size == value["bootstrap_bytes"] <= 4 * 1024 * 1024,
            "Fixture size mismatch or limit exceeded")
    require(value["height"] >= 101, "Fixture is not mature")
    require("Intentionally public" in value["key_notice"], "Fixture key must be explicitly public synthetic material")
    return value, bootstrap


def balance(node, wallet):
    return node.rpc("getbalances", wallet=wallet)["mine"]["trusted"]


def legacy_fixture(directory, expected):
    path = directory / "legacy-manifest.json"
    require(sha(path) == expected, "Legacy fixture manifest pin mismatch")
    value = json.loads(path.read_text())
    require(value["target_genesis"] == GENESIS, "Legacy fixture target is not Testnet7")
    require("Intentionally public" in value["key_notice"], "Legacy keys must be explicitly public synthetic material")
    source = directory / "legacy-wallet.dat"
    require(source.stat().st_size <= 16 * 1024 * 1024 and sha(source) == value["wallet_sha256"],
            "Legacy fixture checksum or size mismatch")
    return value, source


def default_crosschain_rejection(error):
    return (getattr(error, "code", None) == -4 and
            "Wallet files should not be reused across chains." in getattr(error, "message", ""))


def funded_suite(a, b, fixture, output, report, native_miner, mine_limit, legacy=None):
    """A is the target binary; B and F use the independent reference node."""
    miner, descriptor = native_miner, fixture["funding_descriptor"]
    for node in (a, b):
        node.wait(lambda: node.rpc("getbestblockhash") == fixture["tip"])
    b.rpc("addnode", [f"127.0.0.1:{a.p2pport}", "onetry"])
    b.wait(lambda: b.rpc("getconnectioncount") > 0)
    with report.case("funding-descriptor-and-independent-wallets"):
        # A normal F wallet supplies fresh change keys; the imported scalar-1
        # descriptor itself is intentionally inactive and has no change branch.
        miner.rpc("createwallet", {"wallet_name": "F"})
        imported = miner.rpc("importdescriptors", [[{"desc": descriptor, "timestamp": 0}]], "F")
        require(all(x["success"] for x in imported), "Synthetic F descriptor import failed")
        a.rpc("createwallet", {"wallet_name": "A", "load_on_startup": True})
        b.rpc("createwallet", {"wallet_name": "B", "load_on_startup": True})
        addresses = {}
        for node, wallet in ((a, "A"), (b, "B")):
            addresses[wallet] = {kind: node.rpc("getnewaddress", [kind, kind], wallet)
                                 for kind in ("legacy", "p2sh-segwit", "bech32")}
        require(a.rpc("getaddressinfo", [addresses["A"]["legacy"]], "A")["pubkey"] !=
                b.rpc("getaddressinfo", [addresses["B"]["legacy"]], "B")["pubkey"],
                "A and B must use independent keys")
        for node, wallet in ((a, "A"), (b, "B")):
            node.rpc("backupwallet", [str(output / (wallet + "-before.private.wallet"))], wallet)
        reject(lambda: a.rpc("getnewaddress", ["", "bech32m"], "A"))

    mined = 0

    def mine(count=1):
        nonlocal mined
        require(mined + count <= mine_limit, "Declared mining block budget exhausted")
        blocks = miner.rpc("generatetoaddress", [count, fixture["funding_address"], 250000])
        require(len(blocks) == count, "Mining maxtries exhausted; difficulty was not changed")
        mined += count
        for node in (a, b):
            node.wait(lambda: node.rpc("getbestblockhash") == blocks[-1])

    def fee(tx):
        return -tx["fee"]

    with report.case("fund-A10-B5"):
        miner.rpc("sendmany", ["", {addresses["A"]["bech32"]: 10, addresses["B"]["bech32"]: 5},
                               1, "", [], True, None, "unset", 2], "F")
        mine()
        require(balance(a, "A") == Decimal(10) and balance(b, "B") == Decimal(5),
                "Initial ledger mismatch")
    ledger = {"A": Decimal(10), "B": Decimal(5)}
    for kind in ("legacy", "p2sh-segwit", "bech32"):
        with report.case("bidirectional-" + kind) as row:
            tx1 = a.rpc("sendtoaddress", {"address": addresses["B"][kind], "amount": 1,
                                        "fee_rate": 2, "subtractfeefromamount": False}, "A")
            b.wait(lambda: tx1 in b.rpc("getrawmempool"))
            mine()
            f1 = fee(a.rpc("gettransaction", [tx1], "A"))
            raw = b.rpc("gettransaction", [tx1], "B")["hex"]
            decoded = b.rpc("decoderawtransaction", [raw])
            received = [x for x in decoded["vout"] if x["scriptPubKey"].get("address") == addresses["B"][kind]]
            require(len(received) == 1, "Expected recipient outpoint not found")
            outpoint = {"txid": tx1, "vout": received[0]["n"]}
            psbt = b.rpc("walletcreatefundedpsbt", [[outpoint], {addresses["A"][kind]: 0.4}, 0,
                           {"add_inputs": False, "fee_rate": 2}, True], "B")
            signed = b.rpc("walletprocesspsbt", [psbt["psbt"], True, "ALL"], "B")
            require(signed["complete"], "B cannot sign the received outpoint")
            final = b.rpc("finalizepsbt", [signed["psbt"]])
            require(final["complete"], "PSBT did not finalize")
            require(b.rpc("testmempoolaccept", [[final["hex"]]])[0]["allowed"], "Signed return rejected")
            tx2 = b.rpc("sendrawtransaction", [final["hex"]])
            a.wait(lambda: tx2 in a.rpc("getrawmempool"))
            mine()
            f2 = fee(b.rpc("gettransaction", [tx2], "B"))
            ledger["A"] += Decimal("-0.6") - f1
            ledger["B"] += Decimal("0.6") - f2
            require(balance(a, "A") == ledger["A"] and balance(b, "B") == ledger["B"], "Transfer ledger mismatch")
            row.update(txids=[tx1, tx2], fees=[str(f1), str(f2)], balances={k: str(v) for k, v in ledger.items()},
                       scope="recipient output and return input use " + kind)

    from cli_extensions import run as run_extensions
    run_extensions(a, b, fixture, mine, report, SimpleNamespace(require=require, reject=reject))

    for legacy_index, (value, source) in enumerate(legacy or []):
        variant = "encrypted" if value.get("encrypted") else "plaintext"
        with report.case("funded-synthetic-BDB-migration-" + variant) as row:
            name = "legacy-recovery-" + str(legacy_index)
            destination = a.directory / "wallets" / name
            destination.mkdir()
            shutil.copyfile(source, destination / "wallet.dat")
            funding = miner.rpc("sendtoaddress", {"address": value["funding_address"], "amount": 1,
                                                 "fee_rate": 2}, "F")
            mine()
            params = {"wallet_name": name}
            if "passphrase" in value:
                params["passphrase"] = value["passphrase"]
            try:
                migrated = a.rpc("migratewallet", params)
            except RpcFailure as error:
                if not (value.get("encrypted") and default_crosschain_rejection(error)):
                    raise
                with report.case("wallet-default-crosschain-rejection-" + variant) as rejection:
                    require(sha(source) == value["wallet_sha256"], "Original rejected BDB fixture was modified")
                    rejection.update(code=error.code, source_preserved=True,
                                     scope="Expected default wallet-policy rejection; no metadata or node-policy change")
                    report.behavior("migratewallet", "negative")
                row.update(status="BLOCKED", funding_txid=funding,
                           reason="Encrypted historical-chain key recovery blocked by default cross-chain wallet policy")
                report.cases.append({"id": "walletcrosschain-optin-encrypted-key-recovery", "status": "NOT RUN",
                                     "reason": "Requires a separate explicitly opted-in owned node; default policy preserved"})
                continue
            require(sha(source) == value["wallet_sha256"], "Original BDB fixture was modified")
            require(sha(Path(migrated["backup_path"])) == value["wallet_sha256"], "Legacy backup identity mismatch")
            a.rpc("rescanblockchain", [0], name)
            require(balance(a, name) == Decimal(1), "Migrated Testnet7 funded balance mismatch")
            require(a.rpc("getaddressinfo", [value["funding_address"]], name)["ismine"], "Migrated script not owned")
            if value.get("encrypted"):
                a.rpc("walletpassphrase", [value["passphrase"], 300], name)
            text = "Synthetic Testnet7 migration recovery " + secrets.token_hex(12)
            signature = a.rpc("signmessage", [value["message_address"], text], name)
            require(b.rpc("verifymessage", [value["message_address"], signature, text]), "Migrated legacy key cannot sign")
            spend = a.rpc("sendtoaddress", {"address": fixture["funding_address"], "amount": 0.25,
                                           "fee_rate": 2}, name)
            miner.wait(lambda: spend in miner.rpc("getrawmempool"))
            mine()
            expected_balance = Decimal("0.75") - fee(a.rpc("gettransaction", [spend], name))
            require(balance(a, name) == expected_balance, "Migrated wallet spend ledger mismatch")
            backup = output / ("legacy-migrated-" + str(legacy_index) + ".private.wallet")
            a.rpc("backupwallet", [str(backup)], name)
            a.rpc("unloadwallet", [name, False])
            restored = "legacy-descriptor-restored-" + str(legacy_index)
            a.rpc("restorewallet", [restored, str(backup), False])
            require(balance(a, restored) == expected_balance, "Migrated descriptor backup recovery failed")
            if value.get("encrypted"):
                a.rpc("walletpassphrase", [value["passphrase"], 300], restored)
            signature = a.rpc("signmessage", [value["message_address"], text], restored)
            require(b.rpc("verifymessage", [value["message_address"], signature, text]), "Restored migrated key cannot sign")
            drained = a.rpc("sendall", {"recipients": [fixture["funding_address"]], "fee_rate": 2}, restored)
            require(drained["complete"], "Restored migrated wallet could not sign its final spend")
            miner.wait(lambda: drained["txid"] in miner.rpc("getrawmempool"))
            mine()
            require(balance(a, restored) == 0, "Legacy case did not drain synthetic funds before reuse of public keys")
            a.rpc("unloadwallet", [restored, False])
            report.behavior("migratewallet", "positive")
            report.behavior("sendall", "positive")
            row.update(funding_txid=funding, spend_txid=spend, restored_balance=str(expected_balance),
                       restored_spend_txid=drained["txid"],
                       history_scope="New Testnet7 key/script funding only; original Testnet7 BDB history BLOCKED")
    if not legacy:
        report.cases.append({"id": "funded-synthetic-BDB-migration-and-descriptor-restore", "status": "BLOCKED",
                             "reason": "No independently pinned disposable legacy fixture supplied"})

    with report.case("message-signature-positive-negative"):
        message = "Testnet7 " + GENESIS + " " + secrets.token_hex(12) + "\nSigning test only: 한국어"
        address = addresses["A"]["legacy"]
        for signer, verifier, wallet in ((a, b, "A"), (b, a, "B")):
            signed_address = addresses[wallet]["legacy"]
            signature = signer.rpc("signmessage", [signed_address, message], wallet)
            require(verifier.rpc("verifymessage", [signed_address, signature, message]),
                    "Cross-node signature verification failed")
        signature = a.rpc("signmessage", [address, message], "A")
        require(not b.rpc("verifymessage", [address, signature, message + " altered"]), "Altered message accepted")
        reject(lambda: b.rpc("signmessage", [address, message], "B"))
        for kind in ("p2sh-segwit", "bech32"):
            reject(lambda: a.rpc("signmessage", [addresses["A"][kind], message], "A"))

    with report.case("before-after-funded-restore") as row:
        for node, wallet in ((a, "A"), (b, "B")):
            node.rpc("backupwallet", [str(output / (wallet + "-after.private.wallet"))], wallet)
            node.rpc("unloadwallet", [wallet, True])
            for suffix in ("before", "after"):
                name = wallet + "-restore-" + suffix
                node.rpc("restorewallet", [name, str(output / (wallet + "-" + suffix + ".private.wallet")), True])
                node.rpc("rescanblockchain", [0], name)
                require(balance(node, name) == ledger[wallet], "Restored funded balance mismatch")
                signed_address = addresses[wallet]["legacy"]
                sig = node.rpc("signmessage", [signed_address, message], name)
                require(b.rpc("verifymessage", [signed_address, sig, message]), "Restored key cannot sign")
                row[wallet + "_" + suffix + "_balance"] = str(balance(node, name))
                recovered = node.rpc("sendtoaddress", {"address": fixture["funding_address"],
                                     "amount": 0.01, "fee_rate": 2}, name)
                miner.wait(lambda: recovered in miner.rpc("getrawmempool"))
                mine()
                ledger[wallet] -= Decimal("0.01") + fee(node.rpc("gettransaction", [recovered], name))
                require(balance(node, name) == ledger[wallet], "Restored wallet confirmed-spend ledger mismatch")
                row[wallet + "_" + suffix + "_spend"] = recovered
                report.behavior("restorewallet", "positive")
                node.rpc("unloadwallet", [name, False])
            node.rpc("loadwallet", [wallet, True])
    with report.case("invalid-address-and-watchonly-signing"):
        require(not a.rpc("validateaddress", ["sugar1qinvalidchecksum"])["isvalid"], "Invalid network/address accepted")
        reject(lambda: a.rpc("sendtoaddress", [addresses["B"]["bech32"], 9999999], "A"))
        a.rpc("createwallet", {"wallet_name": "watch", "disable_private_keys": True, "blank": True})
        reject(lambda: a.rpc("signmessage", [address, message], "watch"))
    return {"mined_confirmation_blocks": mined, "mining_limit": mine_limit,
            "ledger": {k: str(v) for k, v in ledger.items()},
            "legacy_migration": "See per-variant positive/negative/BLOCKED cases" if legacy else "BLOCKED: no fixture",
            "limitations": ["Genuine historical Testnet7 BDB transaction-history preservation BLOCKED", "No GUI or hardware signer execution",
                            "Full runtime RPC inventory includes NOT RUN commands", "No public-network participation",
                            "No claim of all input-script types in the forward send"]}


def apply_verified_workflow_map(report):
    path = Path(__file__).with_name("verified_workflow_map.json")
    audit = json.loads(path.read_text())
    bindings = audit["integration_binding"]["sources"]
    mismatches = [name for name, digest in bindings.items()
                  if Path(name).name != name or sha(path.with_name(name)) != digest]
    if mismatches:
        report.cases.append({"id": "workflow-annotation-source-binding", "status": "FAIL",
                             "reason": "Reviewed QA source changed; annotations withheld: " + ", ".join(mismatches)})
        return {"rules_applied": 0, "map_sha256": sha(path), "source_binding": "FAIL"}
    by_id = {}
    for case in report.cases:
        by_id.setdefault(case["id"], []).append(case)
    applied = 0
    for rule in audit["verified_rules"] + audit["new_final_rules_require_own_PASS"]:
        prerequisites = rule["requires_pass"]
        if not all(by_id.get(name) and all(c["status"] == "PASS" for c in by_id[name]) for name in prerequisites):
            continue
        case_id, method, outcome = rule["case_id"], rule["method"], rule["outcome"]
        cases = by_id.get(case_id, [])
        if any(c.get("rpc_owner", "target-A") != "target-A" for c in cases):
            continue
        if not all(any(all(field in c and c[field] is not None for field in fields) for c in by_id.get(name, []))
                   for name, fields in rule.get("required_evidence_fields", {}).items()):
            continue
        if not any(all(c.get(key) == value for key, value in rule.get("required_fields", {}).items()) for c in cases):
            continue
        calls = report.rpc_results.get(method, {})
        if case_id not in calls.get("success_cases" if outcome == "positive" else "error_cases", []):
            continue
        behaviors = report.behavior_results.setdefault(method, {"positive": [], "negative": []})
        destination = behaviors.setdefault(outcome, [])
        if case_id not in destination:
            destination.append(case_id)
            applied += 1
    return {"rules_applied": applied, "map_sha256": sha(path), "source_binding": "PASS",
            "scope": "Reviewed target-A postconditions only; all prerequisite cases and evidence fields must pass"}


def target_control_postconditions(a, report, rescan_wallet=None):
    """Target-owned semantic assertions; reference-node calls cannot satisfy them."""
    with report.case("target-message-signature-positive-negative") as row:
        wallet = "target-signature-controls"
        a.rpc("createwallet", {"wallet_name": wallet, "load_on_startup": False})
        address = a.rpc("getnewaddress", ["message", "legacy"], wallet)
        other = a.rpc("getnewaddress", ["other", "legacy"], wallet)
        message = "Intentionally synthetic Testnet7 signature controls"
        signature = a.rpc("signmessage", [address, message], wallet)
        require(a.rpc("verifymessage", [address, signature, message]) is True, "Target signature verification failed")
        require(a.rpc("verifymessage", [address, signature, message + " altered"]) is False, "Target accepted an altered message")
        require(a.rpc("verifymessage", [other, signature, message]) is False, "Target accepted an unrelated address")
        require(reject(lambda: a.rpc("verifymessage", [address, "!not-base64!", message])) == -3,
                "Malformed signature rejection changed")
        row.update(rpc_owner="target-A", signature_sha256=hashlib.sha256(signature.encode()).hexdigest())
        report.behavior("signmessage", "positive")
        report.behavior("verifymessage", "positive")
        report.behavior("verifymessage", "negative")
    with report.case("target-mempool-fields-and-membership") as row:
        info = a.rpc("getmempoolinfo")
        members = a.rpc("getrawmempool")
        require(info["loaded"] is True and info["size"] == len(members), "Mempool size/member invariant failed")
        require(info["bytes"] >= 0 and info["usage"] >= 0 and info["maxmempool"] > 0,
                "Mempool accounting fields are invalid")
        row.update(rpc_owner="target-A", size=info["size"], membership_matches=True)
        report.behavior("getmempoolinfo", "positive")
        report.behavior("getrawmempool", "positive")
    if rescan_wallet is not None:
        with report.case("target-funded-rescan-completed-range") as row:
            before = a.rpc("getbalances", wallet=rescan_wallet)["mine"]
            require(before["trusted"] > 0, "Completed-range rescan requires a funded controlled wallet")
            height = a.rpc("getblockcount")
            result = a.rpc("rescanblockchain", [0, height], rescan_wallet)
            require(result["start_height"] == 0 and result["stop_height"] == height,
                    "Rescan did not complete the full requested range")
            require(a.rpc("getwalletinfo", wallet=rescan_wallet)["scanning"] is False,
                    "Rescan remained active after its completed response")
            require(a.rpc("getbalances", wallet=rescan_wallet)["mine"] == before,
                    "Full-range rescan changed the controlled wallet ledger")
            row.update(rpc_owner="target-A", start_height=0, stop_height=height,
                       funded_ledger_unchanged=True)
            report.behavior("rescanblockchain", "positive")
            report.behavior("getwalletinfo", "positive")
            report.behavior("getbalances", "positive")


def target_help_postcondition(a, report):
    with report.case("target-help-inventory-and-specific-method") as row:
        listing = a.rpc("help")
        methods = {line.split()[0] for line in listing.splitlines() if line and not line.startswith("=")}
        require({"getblockhash", "createwallet", "stop"} <= methods, "Help inventory omits required shipping functions")
        specific = a.rpc("help", ["getblockhash"])
        require(specific.splitlines()[0].startswith("getblockhash height") and
                "Arguments:" in specific and "height" in specific, "Method help does not describe its requested RPC")
        row.update(rpc_owner="target-A", inventoried_methods=len(methods), specific_method="getblockhash")
        report.behavior("help", "positive")


def restart_target_profile(a, b, report):
    with report.case("target-clean-restart-wallet-chain-and-ledger") as row:
        require(a.directory.resolve().is_relative_to(report.output.resolve()), "Restart target is not owned")
        require(a.directory.resolve() != b.directory.resolve(), "Restart cannot target the reference directory")
        tip = a.rpc("getbestblockhash")
        before = a.rpc("getbalances", wallet="A")["mine"]
        require(before["trusted"] > 0, "Restart requires a funded controlled wallet")
        a.rpc("stop")
        a.process.wait(timeout=45)
        require(a.process.returncode == 0, "Pre-restart target did not stop cleanly")
        a.log.close()
        a.log = open(a.directory / "console.private.log", "ab")
        a.process = subprocess.Popen([*a.prefix, *a.qa_launch_args], env=a.env,
                                     stdout=a.log, stderr=subprocess.STDOUT)
        a.wait(lambda: a.rpc("getblockchaininfo"))
        a.wait(lambda: a.rpc("getbestblockhash") == tip)
        require(a.rpc("getblockhash", [0]) == GENESIS, "Restart changed chain identity")
        require("A" in a.rpc("listwallets"), "Wallet startup setting was not persisted")
        require(a.rpc("getbalances", wallet="A")["mine"] == before, "Restart changed wallet ledger")
        b.rpc("addnode", [f"127.0.0.1:{a.p2pport}", "onetry"])
        a.wait(lambda: a.rpc("getconnectioncount") > 0)
        row.update(rpc_owner="target-A", original_tip=tip, funded_ledger_unchanged=True,
                   startup_wallet="A", graceful_stop_exit=0, loopback_reconnected=True)
        report.behavior("stop", "positive")
        report.behavior("listwallets", "positive")
        report.behavior("getconnectioncount", "positive")


def static_mac(root, target, report):
    apps = list(root.rglob("*.app"))
    require(len(apps) == 1, "Expected one Mac GUI application bundle")
    app = apps[0]
    with report.case("Mac-GUI-static-bundle") as row:
        require((app / "Contents/Info.plist").is_file(), "Missing Info.plist")
        executables = list((app / "Contents/MacOS").iterdir())
        require(executables, "Missing app executable")
        row["executables"] = {p.name: abi(p, target) for p in executables if p.is_file()}
        command(["codesign", "--verify", "--deep", "--strict", app])
        row.update(signature_scope="Static integrity only; not Developer-ID/notarization trust", gui_status="NOT RUN")


def main():
    global download
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--asset-directory", type=Path, help="Read previously downloaded signed assets instead of network downloads")
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--fixture-manifest-sha256")
    parser.add_argument("--legacy-fixture", type=Path)
    parser.add_argument("--legacy-manifest-sha256")
    parser.add_argument("--legacy-encrypted-fixture", type=Path)
    parser.add_argument("--legacy-encrypted-manifest-sha256")
    parser.add_argument("--storage-fixture", type=Path)
    parser.add_argument("--storage-manifest-sha256")
    parser.add_argument("--legacy-rich-fixture", type=Path)
    parser.add_argument("--legacy-rich-manifest-sha256")
    parser.add_argument("--rich-allow-crosschain-optin", action="store_true")
    parser.add_argument("--suite", choices=("smoke", "funded"), default="funded")
    parser.add_argument("--execution-mode", choices=("auto", "NATIVE-LOCAL-CLI", "NATIVE-CI-CLI", "EMULATED-CLI"), default="auto")
    parser.add_argument("--node-timeout", type=int, default=1800)
    parser.add_argument("--mining-block-limit", type=int, default=32)
    args = parser.parse_args()
    if args.asset_directory:
        asset_directory = args.asset_directory.resolve()

        def local_download(url, path, limit=256 * 1024 * 1024):
            source = asset_directory / url.rsplit("/", 1)[-1]
            require(source.is_file() and source.stat().st_size <= limit, "Local asset missing or too large")
            shutil.copyfile(source, path)

        download = local_download
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    os.chmod(args.output, 0o700)
    config = json.loads(Path(__file__).with_name("matrix.json").read_text())
    target = config["targets"][args.target]
    report = Report(args.output, args.target)
    automatic_mode = "EMULATED-CLI" if target.get("emulator") else (
        "NATIVE-CI-CLI" if os.environ.get("GITHUB_ACTIONS") == "true" else "NATIVE-LOCAL-CLI")
    execution_mode = automatic_mode if args.execution_mode == "auto" else args.execution_mode
    require((execution_mode == "EMULATED-CLI") == bool(target.get("emulator")),
            "Execution mode must preserve emulated/native identity")
    metadata = {"mode": execution_mode,
                "host": {"system": platform.system(), "machine": platform.machine(),
                         "kernel_release": platform.release(), "platform": platform.platform(),
                         "logical_cpus": os.cpu_count(), "python": sys.version.split()[0], "byteorder": sys.byteorder},
                "release": config["release"], "source": config["source"], "suite": args.suite,
                "gui": "NOT RUN", "private_state_uploaded": False, "qa_node_index_flags": list(QA_INDEX_FLAGS)}
    nodes = []
    failure = False
    try:
        if not target.get("emulator"):
            require(platform.machine().lower() in {target["machine"], "arm64" if target["machine"] == "aarch64" else target["machine"]}, "Native host architecture mismatch")
        with report.case("authenticated-published-package") as row:
            base, sums = verify_release(args.output / "downloads", config, args.public_key.resolve())
            root = fetch(base, sums, target["asset"], args.output / "downloads")
            row.update(asset=target["asset"], sha256=sums[target["asset"]], signer=config["signer_fingerprint"])
        env = os.environ.copy()
        env.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(args.output / "config"))
        prefix = []
        if target.get("emulator"):
            require(shutil.which(target["emulator"]), "Required QEMU user emulator unavailable")
            require(Path(target["sysroot"]).is_dir(), "Target cross-runtime sysroot unavailable")
            binfmt = Path("/proc/sys/fs/binfmt_misc") / target["emulator"]
            require(binfmt.is_file() and binfmt.read_text().startswith("enabled\n"),
                    "Enabled target binfmt is required for dispatcher child exec")
            env["QEMU_LD_PREFIX"] = target["sysroot"]
            prefix = [target["emulator"], "-L", target["sysroot"]]
            metadata["emulator"] = command([target["emulator"], "--version"]).splitlines()[0]
            metadata["emulated_cpu"] = env.get("QEMU_CPU", "QEMU default model; no CPU override")
            metadata["sysroot"] = target["sysroot"]
            metadata["target_byteorder"] = "little" if target["elf_data"] == 1 else "big"
            metadata["emulation_scope"] = "User-mode target ABI on the recorded host kernel; not a native target-kernel or performance result"
        binaries = {}
        for name in HELPERS:
            binary = find_binary(root, name)
            if binary is None:
                report.cases.append({"id": "helper-" + name, "status": "N/A", "reason": "Not present in signed archive"})
                continue
            binaries[name] = binary
            with report.case("helper-" + name, fatal=name in ("sugarchaind", "sugarchain-cli")) as row:
                row.update(abi=abi(binary, target), sha256=sha(binary))
                if name == "sugarchain-qt":
                    qt = subprocess.run([*prefix, str(binary), "-help"], env=env, capture_output=True, timeout=180)
                    problem = qt.stderr.lower()
                    missing_runtime = re.search(rb"error while loading shared libraries: ([a-zA-Z0-9_.+-]+)", qt.stderr)
                    if qt.returncode and target.get("emulator") and missing_runtime:
                        row.update(status="BLOCKED", reason="Emulated Qt runtime library unavailable: " + missing_runtime[1].decode(),
                                   abi_status="PASS", gui_status="NOT RUN")
                        continue
                    if qt.returncode and b'platform plugin "offscreen"' in problem and (
                            b"could not find" in problem or b"could not load" in problem):
                        row.update(status="BLOCKED", reason="Qt CLI help needs an unavailable offscreen platform plugin",
                                   abi_status="PASS", gui_status="NOT RUN")
                        continue
                    if qt.returncode:
                        raise CommandFailure("sugarchain-qt (CLI help, GUI NOT RUN)", qt.returncode,
                                             qt.stderr.decode(errors="replace"))
                    text = qt.stdout.decode(errors="replace")
                    row["gui_status"] = "NOT RUN"
                else:
                    text = command([*prefix, binary, "--help" if name == "sugarchain" else "-help"], env=env, timeout=180)
                require(bool(text.strip()), "Helper help output is empty")
                row["help_bytes"] = len(text.encode())
        require("sugarchaind" in binaries and "sugarchain-cli" in binaries, "Missing daemon or RPC CLI")
        if target.get("gui_asset"):
            gui = fetch(base, sums, target["gui_asset"], args.output / "downloads")
            static_mac(gui, target, report)
        reference = binaries["sugarchaind"]
        if target.get("emulator"):
            refroot = fetch(base, sums, config["reference_asset"], args.output / "downloads")
            reference = find_binary(refroot, "sugarchaind")
            metadata["reference_asset"] = config["reference_asset"]
            metadata["reference_sha256"] = sums[config["reference_asset"]]
        bootstrap, fixture = None, None
        if args.suite == "funded":
            require(args.fixture and args.fixture_manifest_sha256, "Funded suite requires SHA-pinned fixture")
            with report.case("fixture-hash-and-identity") as row:
                fixture, bootstrap = check_fixture(args.fixture.resolve(), args.fixture_manifest_sha256)
                row.update(height=fixture["height"], tip=fixture["tip"], bootstrap_sha256=fixture["bootstrap_sha256"])
        with report.case("two-independent-node-startup-and-identity"):
            a = Node(binaries["sugarchaind"], args.output / "node-A.private", report,
                     prefix, env, bootstrap, args.node_timeout)
            nodes.append(a)
            b = Node(reference, args.output / "node-B.private", report,
                     (), os.environ.copy(), bootstrap, args.node_timeout)
            nodes.append(b)
            for node in (a, b):
                require(node.rpc("getblockchaininfo")["chain"] == "test" and
                        node.rpc("getblockhash", [0]) == GENESIS, "Node is not native Testnet7")
            for method in ("getnetworkinfo", "getmempoolinfo", "getrpcinfo", "getnettotals"):
                a.rpc(method)
            # Actual shipped CLI must perform an authenticated request too.
            cli = command([*prefix, binaries["sugarchain-cli"], "-testnet", f"-datadir={a.directory}",
                           f"-rpcport={a.rpcport}", "getblockhash", "0"], env=env, timeout=180)
            require(cli.strip() == GENESIS, "Shipping RPC CLI request failed")
        if "sugarchain" in binaries:
            with report.case("dispatcher-owned-RPC-child") as row:
                result = command([*prefix, binaries["sugarchain"], "rpc", "-testnet",
                                  f"-datadir={a.directory}", f"-rpcport={a.rpcport}",
                                  "getblockhash", "height=0"], env=env, timeout=180)
                require(result.strip() == GENESIS, "Dispatcher could not execute its packaged RPC child")
                row.update(expected_child_sha256=sha(binaries["sugarchain-cli"]),
                           child_resolution="Absolute package wrapper resolves its sibling helper; no host PATH substitute")
        inventory = a.rpc("help")
        methods = sorted({line.split()[0] for line in inventory.splitlines() if line and not line.startswith("=")})
        if args.suite == "funded":
            legacy = []
            if args.legacy_manifest_sha256:
                require(args.legacy_fixture, "Legacy fixture directory is required")
                legacy.append(legacy_fixture(args.legacy_fixture.resolve(), args.legacy_manifest_sha256))
            if args.legacy_encrypted_manifest_sha256:
                require(args.legacy_encrypted_fixture, "Encrypted legacy fixture directory is required")
                legacy.append(legacy_fixture(args.legacy_encrypted_fixture.resolve(), args.legacy_encrypted_manifest_sha256))
            metadata.update(funded_suite(a, b, fixture, args.output, report, b, args.mining_block_limit, legacy))
            metadata["qa_index_readiness"] = wait_for_indexes(a, b, report)
            if metadata["qa_index_readiness"]["ready"]:
                from network_control import run as run_network_control
                metadata["network_control"] = run_network_control(a, b, report, fixture, args.output)
            else:
                metadata["network_control"] = {"status": "NOT RUN", "reason": "Configured QA index readiness failed (preceding FAIL case)"}
            spent_blocks = metadata["mined_confirmation_blocks"]
            encrypted_fixture = next((item for item in legacy if item[0].get("encrypted")), None)
            if encrypted_fixture is not None:
                require(spent_blocks + 3 <= args.mining_block_limit, "Explicit recovery mining exceeds the shared cap")
                from focused_legacy_recovery import run as run_optin_recovery

                def recovery_node(label, optin):
                    native = label == "miner-default"
                    return Node(reference if native else binaries["sugarchaind"],
                                args.output / ("optin-" + label + ".private"), report,
                                () if native else prefix, os.environ.copy() if native else env,
                                bootstrap, args.node_timeout, walletcrosschain=optin)

                metadata["explicit_optin_recovery"] = run_optin_recovery(
                    args.output, report, fixture, encrypted_fixture, recovery_node, sys.modules[__name__])
                spent_blocks += metadata["explicit_optin_recovery"]["mined_blocks"]
                report.cases[:] = [case for case in report.cases
                                   if case["id"] != "walletcrosschain-optin-encrypted-key-recovery"]
            from program_tools import run as run_program_tools
            metadata["program_tools"] = run_program_tools(
                binaries, prefix, env, args.output, report, a, b, fixture, sys.modules[__name__])
            target_control_postconditions(a, report, rescan_wallet="A")
            target_help_postcondition(a, report)
            restart_target_profile(a, b, report)
            if args.storage_fixture and args.storage_manifest_sha256:
                from storage_profile import run as run_storage_profile
                metadata["storage_profile"] = run_storage_profile(
                    binaries["sugarchaind"], prefix, env, reference, args.output, report, fixture,
                    args.storage_fixture.resolve(), args.storage_manifest_sha256, SimpleNamespace(Node=Node),
                    profile_timeout=args.node_timeout, event_timeout=min(args.node_timeout, 120))
            else:
                report.cases.append({"id": "separate-storage-profile", "status": "BLOCKED",
                                     "reason": "A separately pinned genuine 1001-block storage fixture was not supplied"})
            if args.legacy_rich_fixture and args.legacy_rich_manifest_sha256:
                require(spent_blocks + 2 <= args.mining_block_limit, "Rich recovery mining exceeds the shared cap")
                from legacy_rich import run as run_legacy_rich
                metadata["legacy_rich"] = run_legacy_rich(
                    binaries["sugarchaind"], prefix, env, reference, args.output, report, fixture, bootstrap,
                    args.legacy_rich_fixture.resolve(), args.legacy_rich_manifest_sha256, SimpleNamespace(Node=Node),
                    allow_crosschain_optin=args.rich_allow_crosschain_optin, node_timeout=args.node_timeout,
                    max_extra_blocks=min(2, args.mining_block_limit - spent_blocks))
                spent_blocks += metadata["legacy_rich"]["extra_blocks_mined"]
            else:
                report.cases.append({"id": "rich-legacy-splits", "status": "BLOCKED",
                                     "reason": "The separately pinned compressed/uncompressed/watch/solvable fixture was not supplied"})
            from rpc_completion import run as run_rpc_completion
            metadata["rpc_completion"] = run_rpc_completion(
                a, b, report, fixture, args.output, mine_budget=min(5, args.mining_block_limit - spent_blocks))
            spent_blocks += metadata["rpc_completion"]["mined_blocks"]
            require(spent_blocks <= args.mining_block_limit, "Combined confirmation mining exceeds the shared cap")
            metadata["total_confirmation_blocks"] = spent_blocks
            metadata["confirmation_block_limit"] = args.mining_block_limit
        else:
            metadata["funded_status"] = "NOT RUN: smoke suite selected"
    except Exception as error:
        failure = True
        metadata["fatal_error"] = report.diagnostic(error)
    finally:
        for node in reversed(nodes):
            try:
                owner = "target-A" if node is nodes[0] else "reference-B"
                with report.case("graceful-owned-node-stop-" + owner, fatal=False) as row:
                    require(node.process.poll() is None, "Owned node exited before the shutdown checkpoint")
                    node.rpc("stop")
                    node.process.wait(timeout=45)
                    require(node.process.returncode == 0, "Owned node shutdown returned nonzero")
                    row.update(rpc_owner=owner, exit_code=0)
                    report.behavior("stop", "positive")
            finally:
                node.stop()
        if "methods" in locals():
            metadata["workflow_annotation_audit"] = apply_verified_workflow_map(report)
            methods = sorted(set(methods) | set(report.rpc_results))
            for method, calls in report.rpc_results.items():
                behaviors = report.behavior_results.setdefault(method, {})
                for kind in ("positive", "negative"):
                    for case_id in calls.get(kind + "_behavior_cases", []):
                        if case_id not in behaviors.setdefault(kind, []):
                            behaviors[kind].append(case_id)
            metadata["rpc_inventory_scope"] = {"inventory_source": "runtime help; presence/call alone is not functional PASS", "full_function_coverage": "NOT CLAIMED", "scope_applies_to_every_method": True}
            metadata["rpc_inventory"] = {method: {
                "success_behavior": "PARTIAL" if report.behavior_results.get(method, {}).get("positive") else "NOT RUN",
                "error_behavior": "PARTIAL" if report.behavior_results.get(method, {}).get("negative") else "NOT RUN",
                "behavior_cases": report.behavior_results.get(method, {}),
                "rpc_calls": report.rpc_results.get(method, {}),
            } for method in methods}
        report.finish(metadata)
    return 1 if failure or any(c["status"] == "FAIL" for c in report.cases) else 0


if __name__ == "__main__":
    sys.exit(main())
