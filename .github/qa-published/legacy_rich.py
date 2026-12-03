"""Fresh owned Testnet7 graph: genuine synthetic legacy key/watch/solvable splits."""
import contextlib
import hashlib
import json
import os
import secrets
import shutil
from decimal import Decimal
from pathlib import Path

GENESIS = "14f06e88eec9b21214a1eb54eee3cc03ceaf78ead1b16e40d8a383a5ff3e5e24"
ATOMS = Decimal(100000000)
EXPECTED = (("primary-key", True, Decimal("1.0")),
            ("primary-key", False, Decimal("0.5")),
            ("watch-only", None, Decimal("0.2")),
            ("solvable-candidate", None, Decimal("0.3")))


def require(value, reason):
    if not value:
        raise AssertionError(reason)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def coins(value):
    amount = Decimal(str(value))
    require(amount >= 0 and amount * ATOMS == (amount * ATOMS).to_integral_value(),
            "Amount is not a nonnegative exact base-unit value")
    return amount


def validate_fixture(directory, manifest_sha256):
    directory = Path(directory)
    manifest_path = directory / "legacy-manifest.json"
    require(len(manifest_sha256) == 64 and sha(manifest_path) == manifest_sha256,
            "Rich legacy manifest pin mismatch")
    value = json.loads(manifest_path.read_text())
    source = directory / "legacy-wallet.dat"
    require(value.get("profile") == "rich-legacy-splits" and value.get("target_genesis") == GENESIS,
            "Rich fixture profile or target network mismatch")
    require(value.get("generator_version") == "/Yumekawa:0.16.5.2/" and
            value.get("generator_chain") == "historical-testnet" and value.get("generator_height") == 0,
            "Expected genuine offline historical Testnet generator fixture")
    require("Intentionally public" in value.get("key_notice", "") and
            "compromised" in value["key_notice"], "Fixture must be explicitly disposable and public")
    require(source.is_file() and source.stat().st_size <= 4 * 1024 * 1024 and
            sha(source) == value.get("wallet_sha256"), "Genuine fixture source hash mismatch")
    items = value.get("items", [])
    require(len(items) == 4, "Expected exactly four distinct rich-fixture scripts")
    seen = set()
    for item, (role, compressed, amount) in zip(items, EXPECTED):
        old = item["source_observation"]
        require(item["role"] == role and coins(item["funding_amount"]) == amount,
                "Fixture roles or exact funding amounts differ from declared profile")
        require(item["address"] == old["address"] and old.get("isvalid") and
                not old.get("iswitness") and item["address"] not in seen,
                "Expected distinct valid historical legacy addresses")
        seen.add(item["address"])
        require(item["label"] and old.get("account") == item["label"],
                "Old label classification missing")
        if role == "primary-key":
            require(old.get("ismine") is True and old.get("iswatchonly") is False and
                    item.get("compressed") is compressed and old.get("iscompressed") is compressed,
                    "Private-key source classification mismatch")
        elif role == "watch-only":
            require(old.get("ismine") is False and old.get("iswatchonly") is True,
                    "Source must be genuinely watched without private keys")
        else:
            require(old.get("ismine") is False and old.get("iswatchonly") is False and
                    old.get("script") == "multisig" and old.get("sigsrequired") == 2 and
                    len(old.get("pubkeys", [])) == 2 and item.get("redeemScript") == old.get("hex"),
                    "Source must be unwatched legacy multisig candidate; do not infer old solvability")
    return value, source


def mark(report, method, outcome):
    field = outcome + "_behavior_cases"
    row = report.rpc_results.setdefault(method, {"success_cases": [], "error_cases": [], "error_codes": []})
    if report.current_case not in row.setdefault(field, []):
        row[field].append(report.current_case)
    native = getattr(report, "behavior", None)
    if callable(native):
        native(method, outcome)


def default_crosschain_rejection(error):
    return getattr(error, "code", None) == -4 and \
        "wallet files should not be reused across chains" in getattr(error, "message", "").lower()


def balance(node, name):
    return coins(node.rpc("getbalances", wallet=name, timeout=20)["mine"]["trusted"])


def split_names(result, original):
    require(result.get("wallet_name") == original, "Private-key primary wallet name was not retained")
    watch, solvable = result.get("watchonly_name"), result.get("solvables_name")
    require(isinstance(watch, str) and isinstance(solvable, str) and
            len({original, watch, solvable}) == 3 and watch and solvable,
            "Actual migration did not produce distinct watch-only and solvables wallets")
    return {"primary-key": original, "watch-only": watch, "solvable-candidate": solvable}


def funding_outputs(decoded, items):
    result = {}
    for item in items:
        found = [out for out in decoded["vout"] if
                 out["scriptPubKey"]["hex"] == item["source_observation"]["scriptPubKey"]]
        require(len(found) == 1 and coins(found[0]["value"]) == coins(item["funding_amount"]),
                "Funding transaction does not contain the exact declared script and amount")
        result[item["address"]] = found[0]["n"]
    return result


def assert_splits(target, names, items, funding_txid, outputs):
    expected = {"primary-key": Decimal("1.5"), "watch-only": Decimal("0.2"),
                "solvable-candidate": Decimal("0.3")}
    public = {}
    for role, name in names.items():
        info = target.rpc("getwalletinfo", wallet=name, timeout=20)
        require(info.get("descriptors") is True and info.get("format") == "sqlite" and
                info.get("private_keys_enabled") is (role == "primary-key"),
                "Descriptor database or private-key split policy mismatch")
        require(balance(target, name) == expected[role], "Exact funded split balance mismatch")
        utxos = target.rpc("listunspent", [1, 9999999], name, timeout=20)
        expected_outpoints = {(funding_txid, outputs[item["address"]]) for item in items if item["role"] == role}
        require({(out["txid"], out["vout"]) for out in utxos} == expected_outpoints,
                "Funded outpoints were lost, duplicated or assigned to the wrong split")
        for item in items:
            address = target.rpc("getaddressinfo", [item["address"]], name, timeout=20)
            require(address.get("ismine") is (item["role"] == role),
                    "Script ownership overlaps or is absent across migrated wallets")
            if item["role"] == role:
                require(item["label"] in address.get("labels", []), "Expected legacy label was not retained")
                if role == "solvable-candidate":
                    require(address.get("solvable") is True, "Candidate was not actually solvable after migration")
                if role == "primary-key":
                    require(address.get("iscompressed") is item["compressed"],
                            "Legacy compressed/uncompressed key semantics changed")
        public[role] = {"balance": str(expected[role]), "funded_outpoints": len(expected_outpoints),
                        "private_keys_enabled": role == "primary-key", "labels_retained": True}
    return public


def run(target_binary, prefix, env, reference_binary, output, report, base_fixture,
        bootstrap, fixture_directory, manifest_sha256, api, *, allow_crosschain_optin=False,
        node_timeout=900, max_extra_blocks=2):
    """Prepare and close only fresh owned nodes; never pass main-suite Node objects."""
    output = Path(output)
    summary = {"isolated_legacy_profile": True, "consensus_overrides": [],
               "main_suite_nodes_connected": False, "extra_blocks_mined": 0,
               "walletcrosschain_optin": False, "historical_Testnet7_bookkeeping": "BLOCKED: fixture is offline historical Testnet; only new Testnet7 funding is exercised"}
    number = 0

    @contextlib.contextmanager
    def case(description, owner="legacy-profile-target"):
        nonlocal number
        number += 1
        with report.case("LR%02d" % number, fatal=False) as row:
            row.update(description=description, rpc_owner=owner, isolated_graph=True)
            yield row

    source, value, valid = None, None, False
    with case("pinned genuine public legacy source, roles and unchanged Testnet7 base") as row:
        value, source = validate_fixture(fixture_directory, manifest_sha256)
        require(base_fixture["genesis"] == GENESIS and base_fixture["height"] == 111 and
                "Intentionally public" in base_fixture["key_notice"] and not base_fixture["consensus_overrides"],
                "Only unchanged public 111-block Testnet7 base is permitted")
        require(sha(bootstrap) == base_fixture["bootstrap_sha256"] and max_extra_blocks >= 2,
                "Base bootstrap hash mismatch or insufficient explicit two-block profile budget")
        row.update(source_sha256=value["wallet_sha256"], scripts=4, generator_height=0,
                   scope="Genuine old key/script migration plus new Testnet7 funding; no old transaction history")
        valid = True
    if not valid:
        return {**summary, "status": "NOT RUN: source prerequisite failed"}

    root = output / "legacy-rich.private"
    nodes, target, reference = [], None, None
    name, funding_txid, outputs = "rich-legacy", None, None

    def mine():
        require(summary["extra_blocks_mined"] < max_extra_blocks, "Legacy profile mining budget exhausted")
        blocks = reference.rpc("generatetoaddress", [1, base_fixture["funding_address"], 20000], timeout=node_timeout)
        require(len(blocks) == 1, "Reference did not mine exactly one unchanged Testnet7 block within maxtries")
        summary["extra_blocks_mined"] += 1
        target.wait(lambda: target.rpc("getbestblockhash", timeout=10) == blocks[0], timeout=node_timeout)
        return blocks[0]

    def copy_source(node):
        destination = node.directory / "wallets" / name
        destination.mkdir()
        shutil.copyfile(source, destination / "wallet.dat")
        require(sha(destination / "wallet.dat") == value["wallet_sha256"], "Owned input copy hash mismatch")

    try:
        ready = False
        with case("separate fresh default-policy pair, genuine source scripts and exact funding", "legacy-profile-pair") as row:
            root.mkdir(mode=0o700)
            (root / ".DO_NOT_ARCHIVE").write_text("Exclude entire private profile: owned datadirs, wallets, backups, cookies and logs.\n")
            callback = getattr(api, "register_private_path", None)
            if callable(callback):
                callback(root)
            reference = api.Node(reference_binary, root / "reference", report, prefix=(),
                                 env=os.environ.copy(), bootstrap=bootstrap, timeout=node_timeout)
            nodes.append(reference)
            target = api.Node(target_binary, root / "default-target", report, prefix=prefix,
                              env=env, bootstrap=bootstrap, timeout=node_timeout)
            nodes.append(target)
            for node in nodes:
                node.wait(lambda n=node: n.rpc("getbestblockhash", timeout=10) == base_fixture["tip"], timeout=node_timeout)
                require(node.rpc("getblockhash", [0], timeout=10) == GENESIS and
                        not node.rpc("getpeerinfo", timeout=10), "Fresh legacy profile network mismatch or preexisting peer")
            target.rpc("addnode", ["127.0.0.1:" + str(reference.p2pport), "onetry"], timeout=10)
            target.wait(lambda: bool(target.rpc("getpeerinfo", timeout=10)), timeout=30)
            reference.rpc("createwallet", {"wallet_name": "F", "load_on_startup": False}, timeout=120)
            imported = reference.rpc("importdescriptors", [[{"desc": base_fixture["funding_descriptor"], "timestamp": 0}]], "F", timeout=180)
            require(imported[0]["success"], "Private-profile public F import failed")
            for item in value["items"]:
                require(target.rpc("deriveaddresses", [item["descriptor"]], timeout=10) == [item["address"]],
                        "Manifest descriptor does not derive its valid target-network address")
                require(target.rpc("validateaddress", [item["address"]], timeout=10)["scriptPubKey"] ==
                        item["source_observation"]["scriptPubKey"], "Old and new networks disagree on the funded script")
            funding_txid = reference.rpc("sendmany", {"dummy": "", "amounts": {
                item["address"]: float(coins(item["funding_amount"])) for item in value["items"]}, "fee_rate": 2}, "F", timeout=120)
            funding_block = mine()
            decoded = reference.rpc("getrawtransaction", [funding_txid, True, funding_block], timeout=20)
            outputs = funding_outputs(decoded, value["items"])
            copy_source(target)
            row.update(funding_txid=funding_txid, script_amounts=[item["funding_amount"] for item in value["items"]],
                       target_binary_sha256=sha(target_binary), reference_binary_sha256=sha(reference_binary))
            ready = True
        if not ready:
            return {**summary, "status": "NOT RUN: fresh graph/funding prerequisite failed"}

        migrated, default_rejected = None, False
        with case("default migration preserves cross-chain guard or completes without policy override") as row:
            try:
                migrated = target.rpc("migratewallet", {"wallet_name": name}, timeout=node_timeout)
            except Exception as error:
                if not default_crosschain_rejection(error):
                    raise
                default_rejected = True
                require(sha(source) == value["wallet_sha256"], "Original source changed during rejected migration")
                row.update(result="default-crosschain-policy-rejected", code=error.code, source_preserved=True)
                mark(report, "migratewallet", "negative")
            else:
                row.update(result="default-policy-migration-completed")
                mark(report, "migratewallet", "positive")

        if default_rejected:
            if not allow_crosschain_optin:
                report.cases.append({"id": "LR-OPTIN", "status": "BLOCKED", "reason": "Historical-chain source rejected by default wallet policy; explicit separate-owned-target opt-in was not authorized"})
                return {**summary, "status": "BLOCKED: preserved default cross-chain policy"}
            optin_ready = False
            with case("separate explicitly opted-in owned target; original source and default profile preserved") as row:
                target.stop()
                nodes.remove(target)
                target = api.Node(target_binary, root / "optin-target", report, prefix=prefix, env=env,
                                  bootstrap=bootstrap, timeout=node_timeout, walletcrosschain=True)
                nodes.append(target)
                require(not target.rpc("getpeerinfo", timeout=10), "Opt-in target had a preexisting peer")
                target.rpc("addnode", ["127.0.0.1:" + str(reference.p2pport), "onetry"], timeout=10)
                tip = reference.rpc("getbestblockhash", timeout=10)
                target.wait(lambda: target.rpc("getbestblockhash", timeout=10) == tip, timeout=node_timeout)
                copy_source(target)
                migrated = target.rpc("migratewallet", {"wallet_name": name}, timeout=node_timeout)
                summary["walletcrosschain_optin"] = True
                row.update(wallet_policy_override="-walletcrosschain=1 on separate owned target only",
                           default_profile_preserved=True, source_preserved=True)
                mark(report, "migratewallet", "positive")
                optin_ready = True
            if not optin_ready:
                return {**summary, "status": "NOT RUN: opt-in prerequisite failed"}
        if migrated is None:
            return {**summary, "status": "NOT RUN: migration prerequisite failed"}

        names, classified = None, False
        with case("actual auxiliary splits, exact funded ownership, source/backup integrity and labels") as row:
            names = split_names(migrated, name)
            backup = Path(migrated["backup_path"])
            require(backup.resolve().is_relative_to(root.resolve()) and sha(backup) == value["wallet_sha256"] and
                    sha(source) == value["wallet_sha256"], "Source or legacy backup identity mismatch")
            for wallet in names.values():
                target.rpc("rescanblockchain", [0], wallet, timeout=node_timeout)
            row.update(splits=assert_splits(target, names, value["items"], funding_txid, outputs),
                       source_preserved=True, legacy_backup_identical=True,
                       scope="Modern iswatchonly/spendable compatibility fields are not used as private-key evidence")
            classified = True
        if not classified:
            return {**summary, "status": "NOT RUN: actual split/balance prerequisite failed"}

        with case("both compressed and uncompressed primary legacy keys sign messages") as row:
            for item in value["items"][:2]:
                message = "Public synthetic legacy migration " + secrets.token_hex(8)
                signature = target.rpc("signmessage", [item["address"], message], names["primary-key"], timeout=20)
                require(reference.rpc("verifymessage", [item["address"], signature, message], timeout=10),
                        "Migrated legacy private key could not sign a verifiable message")
            mark(report, "signmessage", "positive")
            row.update(legacy_P2PKH_signatures=2, compressed_and_uncompressed=True,
                       Segwit_message_signing_claim=False)

        with case("watch-only and actual solvables outputs cannot complete a private-key signature") as row:
            for item in value["items"][2:]:
                raw = target.rpc("createrawtransaction", [[{"txid": funding_txid, "vout": outputs[item["address"]]}],
                    {base_fixture["funding_address"]: float(coins(item["funding_amount"]) - Decimal("0.00001"))}], timeout=20)
                signed = target.rpc("signrawtransactionwithwallet", [raw], names[item["role"]], timeout=20)
                require(signed.get("complete") is False and bool(signed.get("errors")),
                        "Private-key-disabled auxiliary wallet unexpectedly completed funded input signing")
            mark(report, "signrawtransactionwithwallet", "positive")
            row.update(incomplete_auxiliary_signatures=2, broadcast=False)

        with case("specific compressed and uncompressed funded inputs each spend and confirm", "legacy-profile-pair") as row:
            sent = []
            for item in value["items"][:2]:
                raw = target.rpc("createrawtransaction", [[{"txid": funding_txid, "vout": outputs[item["address"]]}],
                    {base_fixture["funding_address"]: float(coins(item["funding_amount"]) - Decimal("0.00001"))}], timeout=20)
                signed = target.rpc("signrawtransactionwithwallet", [raw], names["primary-key"], timeout=20)
                require(signed.get("complete") is True, "Migrated primary key failed funded legacy input signing")
                accepted = reference.rpc("testmempoolaccept", [[signed["hex"]]], timeout=30)
                require(len(accepted) == 1 and accepted[0].get("allowed") is True,
                        "Reference rejected migrated-key funded spend")
                sent.append(target.rpc("sendrawtransaction", [signed["hex"]], timeout=30))
            reference.wait(lambda: set(sent).issubset(reference.rpc("getrawmempool", timeout=10)), timeout=60)
            mine()
            for txid in sent:
                require(target.rpc("gettransaction", [txid], names["primary-key"], timeout=20)["confirmations"] >= 1,
                        "Migrated-key spend did not confirm on both owned nodes")
            require(balance(target, names["primary-key"]) == 0 and
                    balance(target, names["watch-only"]) == Decimal("0.2") and
                    balance(target, names["solvable-candidate"]) == Decimal("0.3"),
                    "Post-spend split balance mismatch")
            row.update(confirmed_spends=2, fees_base_units_each=1000, auxiliary_balances_unchanged=True)
            mark(report, "signrawtransactionwithwallet", "positive")
            mark(report, "sendrawtransaction", "positive")
        summary["status"] = "COMPLETED; inspect individual case results"
        return summary
    finally:
        for node in reversed(nodes):
            with case("normal shutdown of separate owned profile node", "legacy-profile-owned-node"):
                node.stop()
        with case("original genuine legacy source remains byte-identical") as row:
            require(sha(source) == value["wallet_sha256"], "Original rich fixture was modified")
            row.update(source_preserved=True)
