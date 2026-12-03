"""Additional bounded cases on existing disposable loopback Testnet7 nodes."""
import contextlib
import hashlib
import ipaddress
import secrets
from decimal import Decimal
from pathlib import Path

GENESIS = "14f06e88eec9b21214a1eb54eee3cc03ceaf78ead1b16e40d8a383a5ff3e5e24"
SCALE = Decimal(100000000)


def require(value, message):
    if not value:
        raise AssertionError(message)


def mark(report, method, outcome="positive"):
    row = report.rpc_results.setdefault(method, {"success_cases": [], "error_cases": [], "error_codes": []})
    values = row.setdefault(outcome + "_behavior_cases", [])
    if report.current_case not in values:
        values.append(report.current_case)
    callback = getattr(report, "behavior", None)
    if callable(callback):
        callback(method, outcome)


def protect(report, value):
    if not hasattr(report, "secrets_to_hide"):
        report.secrets_to_hide = set()
    if isinstance(value, str):
        report.secrets_to_hide.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            protect(report, item)
    elif isinstance(value, list):
        for item in value:
            protect(report, item)


def reject(report, method, call):
    try:
        call()
    except Exception as error:
        if type(error).__name__ != "RpcFailure":
            raise
        mark(report, method, "negative")
        return error.code
    raise AssertionError("Expected documented RPC rejection")


def descriptor(a, text):
    return text + "#" + a.rpc("getdescriptorinfo", [text])["checksum"]


def indexes_ready(node, height):
    values = node.rpc("getindexinfo", timeout=10)
    return all(values.get(name, {}).get("synced") is True and values[name].get("best_block_height") == height
               for name in ("txindex", "basic block filter index", "coinstatsindex"))


def public_wif(scalar=3):
    require(scalar == 3, "Only intentionally public scalar3 is allowed")
    data = b"\xef" + scalar.to_bytes(32, "big") + b"\x01"
    data += hashlib.sha256(hashlib.sha256(data).digest()).digest()[:4]
    alphabet, number, encoded = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz", int.from_bytes(data, "big"), ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = alphabet[remainder] + encoded
    return encoded


def verify_target_reward(block, stats, payout):
    expected = (1 << 32) >> (stats["height"] // 12500000)
    reward = sum(Decimal(str(value["value"])) * SCALE for value in block["tx"][0]["vout"])
    require(stats["subsidy"] == expected, "Testnet7 subsidy must use2^32 base units, not Bitcoin50")
    require(reward == expected + stats["totalfee"], "Target coinbase sum does not equal subsidy plus fees")
    require(payout.startswith("tugar1q"), "Mining payout is not Testnet7")
    require(any(v["scriptPubKey"].get("address") == payout for v in block["tx"][0]["vout"]), "Target coinbase payout missing")
    return expected, int(reward)


def run(a, b, report, fixture, output, mine_budget=5):
    output = Path(output)
    result = {"mined_blocks": 0, "mining_cap": min(mine_budget, 5), "A_B_ledger_mutations": 0,
              "rpc_ownership": "Primary behaviors target-A; funding/reference confirmations explicitly labeled", "limitations": []}
    case_number = 0

    @contextlib.contextmanager
    def case(name, owner="target-A"):
        nonlocal case_number
        case_number += 1
        with report.case("RC%03d" % case_number, fatal=False) as row:
            row["description"] = name
            row["rpc_owner"] = owner
            yield row

    def mine(owner=b, target=False):
        with report.case("RC-MINE-" + str(result["mined_blocks"] + 1)) as row:
            require(result["mined_blocks"] < result["mining_cap"], "Completion mining budget exhausted")
            require(not target or owner is a, "Target mining must use the actual target-A Node")
            row["rpc_owner"] = "target-A" if owner is a else "reference-B"
            row["purpose"] = "Functional Testnet7 mining, not a performance benchmark"
            blocks = owner.rpc("generatetoaddress", [1, fixture["funding_address"], 20000 if target else 250000], timeout=300)
            require(len(blocks) == 1, "Mining exhausted maxtries; difficulty and deadlines unchanged")
            result["mined_blocks"] += 1
            row["blockhash"] = blocks[0]
            for node in (a, b):
                node.wait(lambda: node.rpc("getbestblockhash") == blocks[0], timeout=60)
            return blocks[0]

    safe = False
    AB_before = {}
    with case("owned-Testnet7-guard"):
        require(0 < mine_budget <= 5, "Extra mining cap must be in1..5")
        base = Path(getattr(report, "output", output)).resolve()
        for node in (a, b):
            require(Path(node.directory).resolve().is_relative_to(base), "Node outside owned output")
            require(node.rpc("getblockhash", [0]) == GENESIS and node.rpc("getblockchaininfo")["chain"] == "test", "Not Testnet7")
            for peer in node.rpc("getpeerinfo"):
                endpoint = peer["addr"]
                host = endpoint[1:].split("]")[0] if endpoint.startswith("[") else endpoint.rsplit(":", 1)[0]
                require(ipaddress.ip_address(host).is_loopback, "Only loopback peers allowed")
        for label, node in (("A", a), ("B", b)):
            if label in node.rpc("listwallets"):
                AB_before[label] = node.rpc("getbalances", wallet=label)["mine"]["trusted"]
        safe = True
    if not safe:
        return {**result, "status": "NOT RUN: safety prerequisite failed"}

    tip, height = a.rpc("getbestblockhash"), a.rpc("getblockcount")
    reads = {"getdifficulty": [], "getmininginfo": [], "getnetworkhashps": [6], "getchaintips": [],
             "getchainstates": [], "getdeploymentinfo": [], "getaddrmaninfo": [], "getnodeaddresses": [10],
             "getzmqnotifications": [], "getprioritisedtransactions": [], "listwalletdir": [], "listwallets": []}
    for method, params in reads.items():
        with case(method) as row:
            value = a.rpc(method, params)
            require(isinstance(value, (dict, list, int, float, Decimal)), "Unexpected read result type")
            if method == "getdifficulty":
                require(value > 0, "Difficulty must be positive")
            if method == "getdeploymentinfo" and "taproot" in value.get("deployments", {}):
                require(value["deployments"]["taproot"]["active"] is False, "Taproot unexpectedly active")
            row["result_shape"] = type(value).__name__
            mark(report, method)
    with case("template-and-fee-estimate") as row:
        template = a.rpc("getblocktemplate", [{"rules": ["segwit"]}])
        require(template["height"] == height + 1 and template["previousblockhash"] == tip, "Template tip mismatch")
        mark(report, "getblocktemplate")
        estimate = a.rpc("estimatesmartfee", [2])
        require((estimate.get("feerate", 0) > 0) or bool(estimate.get("errors")), "Fee estimate omitted result and no-data reason")
        row["fee_estimate_available"] = "feerate" in estimate
        mark(report, "estimatesmartfee")
    with case("wait-immediate-and-short-timeout"):
        for method, params in [("waitforblock", [tip, 10]), ("waitforblockheight", [height, 10]), ("waitfornewblock", [10])]:
            waited = a.rpc(method, params, timeout=10)
            require(waited["hash"] == tip and waited["height"] == height, "Wait result changed without mining")
            mark(report, method)

    wallet, recipient, imported = "rpcfill-source", "rpcfill-recipient", "rpcfill-pruned"
    ready = False
    with case("auxiliary-wallets-labels-and-public-private-HD") as row:
        a.rpc("createwallet", {"wallet_name": wallet})
        a.rpc("createwallet", {"wallet_name": recipient})
        a.rpc("createwallet", {"wallet_name": imported, "disable_private_keys": True, "blank": True})
        receive = a.rpc("getnewaddress", ["fill-source", "bech32"], wallet)
        destination = a.rpc("getnewaddress", ["fill-recipient", "bech32"], recipient)
        legacy = a.rpc("getnewaddress", ["fill-message", "legacy"], wallet)
        a.rpc("setlabel", [receive, "fill-source-updated"], wallet)
        require(receive in a.rpc("getaddressesbylabel", ["fill-source-updated"], wallet), "Label lookup missing address")
        require("fill-source-updated" in a.rpc("listlabels", wallet=wallet), "Updated label missing")
        change = a.rpc("getrawchangeaddress", ["bech32"], wallet)
        require(change.startswith("tugar1q") and a.rpc("getaddressinfo", [change], wallet)["ismine"], "Change address not owned Testnet7")
        public = a.rpc("listdescriptors", [False], wallet)
        private = a.rpc("listdescriptors", [True], wallet);protect(report, private)
        hd_public = a.rpc("gethdkeys", [{"active_only": True}], wallet)
        hd_private = a.rpc("gethdkeys", [{"private": True}], wallet);protect(report, hd_private)
        require(public["descriptors"] and private["descriptors"] and hd_public and hd_private, "Descriptor/HD material absent")
        require(all("xprv" not in x for x in hd_public) and any("xprv" in x for x in hd_private), "HD public/private separation incorrect")
        private_descriptors = [x["desc"] for x in private["descriptors"]]
        a.rpc("keypoolrefill", [8], wallet)
        flag = a.rpc("setwalletflag", ["avoid_reuse", True], wallet)
        require(a.rpc("getwalletinfo", wallet=wallet)["avoid_reuse"], "Wallet flag did not change")
        a.rpc("setwalletflag", ["avoid_reuse", False], wallet)
        for method in ("setlabel", "getaddressesbylabel", "listlabels", "getrawchangeaddress", "listdescriptors", "gethdkeys", "keypoolrefill", "setwalletflag"):
            mark(report, method)
        row.update(public_descriptor_count=len(public["descriptors"]), private_descriptor_count=len(private["descriptors"]),
                   hd_public_count=len(hd_public), hd_private_count=len(hd_private), secret_output="Not retained or printed")
        key = public_wif();protect(report, key)
        raw_descriptor = descriptor(a, "pkh(" + key + ")")
        raw_address = a.rpc("deriveaddresses", [raw_descriptor])[0]
        message = "Intentionally public Testnet7 key3 signing " + secrets.token_hex(12)
        signature = a.rpc("signmessagewithprivkey", [key, message])
        require(a.rpc("verifymessage", [raw_address, signature, message]), "Synthetic-key message signature failed")
        mark(report, "signmessagewithprivkey")
        ready = True
    if not ready:
        return {**result, "status": "NOT RUN: auxiliary prerequisites failed"}

    funding = None
    with case("reference-F-funds-only-auxiliary-wallets", "reference-B"):
        funding = b.rpc("sendmany", {"dummy": "", "amounts": {receive: 5, destination: 1, raw_address: 1}, "fee_rate": 2}, "F")
        a.wait(lambda: funding in a.rpc("getrawmempool"), timeout=30)
    if not funding:
        return {**result, "status": "NOT RUN: synthetic funding failed"}
    funding_block = None
    with case("actual-target-mining-and-Sugarchain-subsidy") as row:
        funding_block = mine(a, target=True)
        block = a.rpc("getblock", [funding_block, 2])
        stats = a.rpc("getblockstats", [funding_block, ["height", "subsidy", "totalfee"]])
        expected, reward = verify_target_reward(block, stats, fixture["funding_address"])
        mark(report, "generatetoaddress")
        row.update(blockhash=funding_block, height=stats["height"], subsidy_base_units=expected, fees_base_units=stats["totalfee"],
                   coinbase_base_units=int(reward), target_owned_mining=True, maxtries=20000, rpc_timeout_seconds=300)
    if not funding_block:
        return {**result, "status": "NOT RUN: target mining prerequisite failed"}

    funded = a.rpc("getrawtransaction", [funding, True, funding_block])
    outpoints = {v["scriptPubKey"].get("address"): {"txid": funding, "vout": v["n"], "scriptPubKey": v["scriptPubKey"]["hex"], "amount": v["value"]}
                 for v in funded["vout"] if "address" in v["scriptPubKey"]}
    with case("funded-wallet-read-functions") as row:
        require(a.rpc("getbalance", wallet=wallet) == Decimal(5), "Auxiliary funding balance mismatch")
        for method, params, w in [("getreceivedbyaddress", [receive, 1], wallet), ("getreceivedbylabel", ["fill-source-updated", 1], wallet),
                                  ("listreceivedbyaddress", [1, True], wallet), ("listreceivedbylabel", [1, True], wallet),
                                  ("listtransactions", ["*", 20], wallet), ("listsinceblock", [fixture["tip"]], wallet),
                                  ("listaddressgroupings", [], wallet)]:
            value = a.rpc(method, params, w)
            require(value is not None, "Wallet read unexpectedly returned null")
            mark(report, method)
        mark(report, "getbalance")
        coin = a.rpc("gettxout", [funding, outpoints[receive]["vout"], True])
        require(coin["value"] == Decimal(5), "Known UTXO value mismatch")
        mark(report, "gettxout")
        row["funding_txid"] = funding

    # Further controlled graph/PSBT cases use only these auxiliary inputs.
    context = {"wallet": wallet, "recipient": recipient, "imported": imported, "receive": receive, "destination": destination,
               "raw_key": key, "raw_address": raw_address, "private_descriptors": private_descriptors,
               "funding": funding, "funding_block": funding_block, "outpoints": outpoints, "legacy": legacy,
               "hd_private": hd_private}
    _funded_cases(a, b, report, fixture, output, case, mine, context, result)
    with case("final-extra-block-index-readiness"):
        final_height = a.rpc("getblockcount")
        for node in (a, b):
            node.wait(lambda: indexes_ready(node, final_height), timeout=60)
    with case("A-B-ledger-unchanged-after-auxiliary-suite"):
        for label, node in (("A", a), ("B", b)):
            if label in AB_before:
                require(node.rpc("getbalances", wallet=label)["mine"]["trusted"] == AB_before[label], "Auxiliary completion suite changed A/B ledger")
        result["A_B_balances_verified_unchanged"] = sorted(AB_before)
    result["shared_named_schema_guard"] = _named_schema_guard(a, report)
    return result


def _funded_cases(a, b, report, fixture, output, case, mine, context, result):
    w, r, p = context["wallet"], context["recipient"], context["imported"]
    receive, destination, funding = context["receive"], context["destination"], context["funding"]
    point = lambda address: {k: context["outpoints"][address][k] for k in ("txid", "vout")}
    raw_key_signed = None
    with case("PSBT-create-convert-analyze-update-combine-join-and-descriptor-sign") as row:
        first = a.rpc("createpsbt", [[point(receive)], {fixture["funding_address"]: 4.99999}])
        second = a.rpc("createpsbt", [[point(destination)], {destination: 0.99999}])
        decoded = a.rpc("decodepsbt", [first])
        require(len(decoded["inputs"]) == 1 and len(decoded["outputs"]) == 1, "Created PSBT shape incorrect")
        updated = a.rpc("utxoupdatepsbt", [first])
        require(a.rpc("decodepsbt", [updated])["inputs"][0].get("witness_utxo"), "SegWit UTXO not filled")
        analysis = a.rpc("analyzepsbt", [updated])
        require(isinstance(analysis["next"], str) and len(analysis["inputs"]) == 1, "PSBT analysis invalid")
        combined = a.rpc("combinepsbt", [[first, updated]])
        joined = a.rpc("joinpsbts", [ [first, second] ])
        require(len(a.rpc("decodepsbt", [joined])["inputs"]) == 2, "Joined PSBT lost distinct inputs")
        raw = a.rpc("createrawtransaction", [[point(receive)], {fixture["funding_address"]: 4.99999}])
        converted = a.rpc("converttopsbt", [raw])
        require(a.rpc("decodepsbt", [converted])["tx"]["txid"] == a.rpc("decoderawtransaction", [raw])["txid"], "Raw-to-PSBT conversion changed transaction")
        providers = [{"desc": desc, "range": [0, 4]} for desc in context["private_descriptors"]]
        signed = a.rpc("descriptorprocesspsbt", [combined, providers, "ALL", True, True])
        require(signed["complete"], "Private descriptor provider did not complete owned input")
        simulated = a.rpc("simulaterawtransaction", [[signed["hex"]]], w)
        require(simulated["balance_change"] == Decimal("-5"), "Wallet simulation did not debit known5-coin input")
        for method in ("createpsbt", "decodepsbt", "utxoupdatepsbt", "analyzepsbt", "combinepsbt", "joinpsbts", "converttopsbt", "descriptorprocesspsbt", "simulaterawtransaction"):
            mark(report, method)
        row.update(joined_inputs=2, descriptor_range=[0, 4], private_results="Not retained; signed transaction not broadcast")

    with case("new-wallet-descriptor-and-multisig-script") as row:
        hd = next(value for value in context["hd_private"] if value.get("xprv"))
        new_wallet = "rpcfill-new-descriptor"
        a.rpc("createwallet", {"wallet_name": new_wallet, "blank": True})
        seed_desc = descriptor(a, "pkh(" + hd["xprv"] + "/0/*)")
        protect(report, seed_desc)
        imported = a.rpc("importdescriptors", [[{"desc": seed_desc, "timestamp": "now", "range": [0, 4]}]], new_wallet)
        require(imported[0]["success"], "Private HD fixture descriptor import failed")
        keys = a.rpc("gethdkeys", wallet=new_wallet)
        created = a.rpc("createwalletdescriptor", ["bech32", {"hdkey": keys[0]["xpub"]}], new_wallet)
        require(len(created["descs"]) == 2, "Expected external/internal descriptors")
        pub1 = a.rpc("getaddressinfo", [context["legacy"]], w)["pubkey"]
        second_address = a.rpc("getnewaddress", ["", "legacy"], r)
        pub2 = a.rpc("getaddressinfo", [second_address], r)["pubkey"]
        multisig = a.rpc("createmultisig", [2, [pub1, pub2], "bech32"])
        require(multisig["address"].startswith("tugar1q"), "Multisig address not Testnet7 SegWit")
        require(a.rpc("decodescript", [multisig["redeemScript"]])["type"] == "multisig", "Multisig script decode mismatch")
        mark(report, "createwalletdescriptor");mark(report, "createmultisig");mark(report, "decodescript")
        row.update(created_descriptor_count=2, multisig="2-of-2 P2WSH; construction only")

    with case("known-public-key-raw-sign-and-combine"):
        coin = context["outpoints"][context["raw_address"]]
        raw = a.rpc("createrawtransaction", [[point(context["raw_address"])], {fixture["funding_address"]: 0.99999}])
        previous = {**coin, "amount": str(coin["amount"])}
        signed = a.rpc("signrawtransactionwithkey", [raw, [context["raw_key"]], [previous], "ALL"])
        require(signed["complete"], "Public synthetic key3 could not sign its funded output")
        raw_key_signed = a.rpc("combinerawtransaction", [[signed["hex"], signed["hex"]]])
        require(a.rpc("decoderawtransaction", [raw_key_signed])["txid"] == a.rpc("decoderawtransaction", [signed["hex"]])["txid"], "Combined raw transaction changed identity")
        mark(report, "signrawtransactionwithkey");mark(report, "combinerawtransaction")

    with case("indexed-scans-and-descriptor-activity") as row:
        desc = descriptor(a, "addr(" + receive + ")")
        current_height = a.rpc("getblockcount")
        a.wait(lambda: indexes_ready(a, current_height), timeout=60)
        utxos = a.rpc("scantxoutset", ["start", [desc]], timeout=120)
        require(utxos["success"] and utxos["total_amount"] == Decimal(5), "UTXO descriptor scan did not find auxiliary5coins")
        h = a.rpc("getblockheader", [context["funding_block"]])["height"]
        scanned = a.rpc("scanblocks", ["start", [desc], h, h, "basic", {"filter_false_positives": True}], timeout=120)
        require(scanned["completed"] and context["funding_block"] in scanned["relevant_blocks"], "Indexed block scan missed funding")
        activity = a.rpc("getdescriptoractivity", [[context["funding_block"]], [desc], False])
        require(any(x.get("type") == "receive" and x.get("txid") == funding for x in activity["activity"]), "Descriptor receive activity missing")
        filtered = a.rpc("getblockfilter", [context["funding_block"], "basic"])
        require(len(filtered["header"]) == 64, "Block filter header invalid")
        for method in ("scantxoutset", "scanblocks", "getdescriptoractivity", "getblockfilter"):
            mark(report, method)
        row.update(scan_height=h, found_amount="5.00000000", relevant_blocks=len(scanned["relevant_blocks"]))

    with case("pruned-funds-import-remove-on-watch-only-copy"):
        desc = descriptor(a, "addr(" + destination + ")")
        require(a.rpc("importdescriptors", [[{"desc": desc, "timestamp": "now"}]], p)[0]["success"], "Watch-only descriptor import failed")
        try:
            a.rpc("gettransaction", [funding, True], p)
        except Exception as error:
            if type(error).__name__ != "RpcFailure":
                raise
        else:
            a.rpc("removeprunedfunds", [funding], p)
        proof = a.rpc("gettxoutproof", [[funding], context["funding_block"]])
        raw = a.rpc("getrawtransaction", [funding, False, context["funding_block"]])
        a.rpc("importprunedfunds", [raw, proof], p)
        require(a.rpc("gettransaction", [funding, True], p)["amount"] == Decimal(1), "Watch-only imported payment mismatch")
        a.rpc("removeprunedfunds", [funding], p)
        reject(report, "gettransaction", lambda: a.rpc("gettransaction", [funding, True], p))
        reject(report, "removeprunedfunds", lambda: a.rpc("removeprunedfunds", [funding], p))
        mark(report, "importprunedfunds");mark(report, "removeprunedfunds")

    with case("controlled-send-sendmany-sendall-mempool-graph") as row:
        parent = a.rpc("send", {"outputs": [{destination: 0.1}], "fee_rate": 2}, w)
        require(parent["complete"] and "txid" in parent, "Auxiliary send did not broadcast")
        first = parent["txid"]
        second = a.rpc("sendmany", {"dummy": "", "amounts": {destination: 0.1, fixture["funding_address"]: 0.1}, "fee_rate": 2}, w)
        received = [point(destination)]
        for txid in (first, second):
            tx = a.rpc("decoderawtransaction", [a.rpc("gettransaction", [txid], w)["hex"]])
            received.extend({"txid": txid, "vout": v["n"]} for v in tx["vout"] if v["scriptPubKey"].get("address") == destination)
        a.wait(lambda: all(a.rpc("gettransaction", [txid], r).get("txid") == txid for txid in (first, second)), timeout=30)
        child = a.rpc("sendall", [[receive], None, "unset", 2, {"inputs": received}], r)
        require(child["complete"], "Auxiliary sendall could not sign selected child inputs")
        childid = child["txid"]
        ancestors = a.rpc("getmempoolancestors", [childid])
        require(first in ancestors and second in ancestors, "Mempool child ancestors missing")
        require(childid in a.rpc("getmempooldescendants", [first]), "Mempool descendant missing")
        require(a.rpc("getmempoolentry", [first])["vsize"] > 0, "Mempool entry size invalid")
        require(a.rpc("getmempoolcluster", [first])["txcount"] >= 3, "Controlled mempool cluster too small")
        spender = a.rpc("gettxspendingprevout", [[point(destination)], {"mempool_only": True}])
        require(spender[0]["spendingtxid"] == childid, "Known mempool spending relationship missing")
        a.rpc("prioritisetransaction", [first, 0, 1000])
        try:
            require(a.rpc("getprioritisedtransactions")[first]["fee_delta"] == 1000, "Priority fee delta missing")
        finally:
            a.rpc("prioritisetransaction", [first, 0, -1000])
        saved = a.rpc("savemempool")
        require(Path(saved["filename"]).resolve().is_relative_to(Path(a.directory).resolve()), "Mempool file outside owned node")
        require(isinstance(a.rpc("importmempool", [saved["filename"], {"use_current_time": False}]), dict), "Mempool import result invalid")
        if raw_key_signed:
            package = a.rpc("submitpackage", [[raw_key_signed]])
            require(package["package_msg"] == "success", "Controlled singleton package rejected")
            mark(report, "submitpackage")
        pending = (first, second, childid)
        b.wait(lambda: all(x in b.rpc("getrawmempool") for x in pending), timeout=60)
        if raw_key_signed:
            rawid = a.rpc("decoderawtransaction", [raw_key_signed])["txid"]
            b.wait(lambda: rawid in b.rpc("getrawmempool"), timeout=60)
        confirmation = mine()
        require(a.rpc("gettransaction", [childid], r)["confirmations"] >= 1, "Auxiliary graph did not confirm")
        for method in ("send", "sendmany", "sendall", "getmempoolancestors", "getmempooldescendants", "getmempoolentry", "getmempoolcluster", "gettxspendingprevout", "prioritisetransaction", "getprioritisedtransactions", "importmempool"):
            mark(report, method)
        row.update(parent=first, second_parent=second, child=childid, confirmation_block=confirmation, scope="Auxiliary wallets only")

    _remaining_guards(a, b, report, fixture, output, case, context, result)


def _remaining_guards(a, b, report, fixture, output, case, context, result):
    w, tip = context["wallet"], a.rpc("getbestblockhash")
    hardware_status = "BLOCKED"
    hardware_reason = "No physical external signer is attached to these standard CLI profiles. An approved mock signer profile remains NOT RUN."
    with case("idle-rescan-abort-and-confirmed-abandon-rejections") as row:
        require(a.rpc("abortrescan", wallet=w) is False, "Idle abortrescan should report no active scan")
        mark(report, "abortrescan", "negative")
        row["confirmed_abandon_code"] = reject(report, "abandontransaction", lambda: a.rpc("abandontransaction", [context["funding"]], w))
    with case("clear-only-controlled-empty-baseline-banlist"):
        initial = a.rpc("listbanned")
        require(not initial, "clearbanned case requires an empty owned baseline; do not erase other bans")
        subnet = "192.0.2.253/32"
        try:
            a.rpc("setban", [subnet, "add", 60, False])
            require(any(x["address"] == subnet for x in a.rpc("listbanned")), "Controlled ban missing")
            require(a.rpc("clearbanned") is None and not a.rpc("listbanned"), "Controlled clearbanned failed")
            mark(report, "clearbanned")
        finally:
            if any(x["address"] == subnet for x in a.rpc("listbanned")):
                a.rpc("setban", [subnet, "remove"])
    with case("private-queue-read-and-unknown-abort-negative") as row:
        private = a.rpc("getprivatebroadcastinfo")
        require(isinstance(private["transactions"], list), "Private broadcast info shape invalid")
        row["queue_size"] = len(private["transactions"])
        mark(report, "getprivatebroadcastinfo")
        missing_id = "00" * 32
        require(all(x["txid"] != missing_id and x["wtxid"] != missing_id for x in private["transactions"]), "Chosen negative ID unexpectedly exists")
        row["unknown_abort_code"] = reject(report, "abortprivatebroadcast", lambda: a.rpc("abortprivatebroadcast", [missing_id]))
    with case("software-wallet-external-signer-negative") as row:
        row["display_address_code"] = reject(report, "walletdisplayaddress", lambda: a.rpc("walletdisplayaddress", [context["legacy"]], w))
        try:
            signers = a.rpc("enumeratesigners")
        except Exception as error:
            if type(error).__name__ != "RpcFailure":
                raise
            row["enumerate_no_signer_code"] = error.code
            mark(report, "enumeratesigners", "negative")
            if "not compiled" in getattr(error, "message", "").lower():
                hardware_status = "N/A"
                hardware_reason = "This shipped build explicitly reports external signer support not compiled; software-wallet rejection is separate."
        else:
            require(isinstance(signers["signers"], list), "Signer enumeration shape invalid")
            row["signer_count"] = len(signers["signers"])
            mark(report, "enumeratesigners")
    with case("already-present-block-fetch-negative") as row:
        peers = a.rpc("getpeerinfo")
        require(peers, "Owned loopback peer missing")
        row["already_downloaded_code"] = reject(report, "getblockfrompeer", lambda: a.rpc("getblockfrompeer", [tip, peers[0]["id"]]))
    with case("known-tip-preciousblock-idempotence"):
        require(a.rpc("preciousblock", [tip]) is None, "Known-tip priority request rejected")
        require(a.rpc("getbestblockhash") == tip and b.rpc("getbestblockhash") == tip, "Known-tip priority changed active chain")
        mark(report, "preciousblock")
    with case("snapshot-dump-and-Testnet7-load-negative") as row:
        path = output / "rpcfill-UTXO.private.dat"
        dumped = a.rpc("dumptxoutset", [str(path), "latest"], timeout=120)
        require(path.is_file() and path.stat().st_size > 0 and dumped["base_height"] == a.rpc("getblockcount"), "Snapshot dump identity invalid")
        mark(report, "dumptxoutset")
        row["dump_bytes"] = path.stat().st_size
        before = a.rpc("getchainstates")
        row["load_rejection_code"] = reject(report, "loadtxoutset", lambda: a.rpc("loadtxoutset", [str(path)], timeout=120))
        require(len(a.rpc("getchainstates")["chainstates"]) == len(before["chainstates"]), "Rejected snapshot changed chainstate count")
        require(a.rpc("getbestblockhash") == tip, "Rejected snapshot changed tip")
    with case("default-unpruned-policy-negative") as row:
        require(a.rpc("getblockchaininfo")["pruned"] is False, "This bounded module does not operate a prune profile")
        row["pruning_rejection_code"] = reject(report, "pruneblockchain", lambda: a.rpc("pruneblockchain", [1]))

    dispositions = [
        ("loadtxoutset-positive", "N/A", "Native Testnet7 has no assumeUTXO checkpoint data; successful snapshot activation is unsupported by its shipped parameters. Dump and rejection were tested without parameter changes."),
        ("external-hardware-positive", hardware_status, hardware_reason),
        ("abandontransaction-eligible-positive", "NOT RUN", "Preparable separate walletbroadcast=0/non-mempool wallet transaction profile is needed; current auxiliary transactions are broadcast/confirmed. Confirmed-transaction rejection tested."),
        ("abortrescan-active-positive", "NOT RUN", "Idle false response tested. Reliable active cancellation needs a deliberately long owned scan/concurrent controller; the small fixture does not establish that state."),
        ("abortprivatebroadcast-active-positive", "BLOCKED", "Active private broadcast requires reachable Tor/I2P and rejects this isolated profile's -connect=0 configuration. Empty info and unknown-ID rejection do not establish private transport/cancellation."),
        ("getblockfrompeer-missing-body-positive", "NOT RUN", "Both owned nodes have all known block bodies. A preparable additional headers-only/missing-body peer profile is required; already-downloaded rejection tested."),
        ("pruneblockchain-positive", "NOT RUN", "Requires a separate prune-enabled profile and chain beyond pruning thresholds; current short fully indexed fixture and five-block cap cannot exercise deletion. Default guard tested."),
        ("wait-new-event-positive", "NOT RUN", "Immediate-target and10ms timeout branches were tested; a concurrent new-block event waiter was not exercised."),
    ]
    storage_cases = {
        "abandontransaction-eligible-positive": ("SS04", "storage F imports only intentionally public scalar1; unbroadcast self transaction and abandon"),
        "abortrescan-active-positive": ("SS05", "genuine active rescan cancellation with scanning/RPC barrier"),
        "getblockfrompeer-missing-body-positive": ("SS09", "actual getblockfrompeer retrieves missing old body from full storage reference"),
        "pruneblockchain-positive": ("SS07", "real manual prune500 deletes complete raw files; header and UTXO survive"),
        "wait-new-event-positive": ("SS03", "three genuinely active waiters before full-reference1001 relay"),
    }
    covered = {}
    for name, (case_id, description) in storage_cases.items():
        if any(c["id"] == case_id and c["status"] == "PASS" and c.get("description") == description for c in report.cases):
            covered[name] = case_id
    dispositions = [entry for entry in dispositions if entry[0] not in covered]
    result["separately_covered_dispositions"] = covered
    for name, status, reason in dispositions:
        report.cases.append({"id": "rpc-completion-" + name, "status": status, "reason": reason})
    result["remaining_dispositions"] = [{"id": x, "status": y} for x, y, _ in dispositions]
    result["status"] = "Named bounded cases attempted; remaining rows explicitly classified, no full-function claim"


def _named_schema_guard(a, report):
    """LAST: common dispatcher schema guard, not per-function semantic error coverage."""
    summary = {"checked_methods": 0, "expected_code": -8,
               "scope": "Shared unknown-named-argument transform before dispatch; not semantic function coverage"}
    with report.case("RC-SCHEMA", fatal=False) as row:
        row.update(summary, rpc_owner="target-A")
        listing = a.rpc("help")
        methods = {line.split()[0] for line in listing.splitlines() if line and not line.startswith("=")}
        methods.update(report.rpc_results)
        for method in sorted(methods):
            try:
                a.rpc(method, {"__qa_unknown_argument__": True}, timeout=10)
            except Exception as error:
                if type(error).__name__ != "RpcFailure":
                    raise
                if error.code != -8:
                    row["unexpected"] = {"method": method, "code": error.code}
                    raise AssertionError("Shared named-argument rejection used unexpected code")
                summary["checked_methods"] += 1
                row["checked_methods"] = summary["checked_methods"]
            else:
                row["unexpected"] = {"method": method, "result": "accepted"}
                raise AssertionError("Unknown named argument unexpectedly reached dispatch")
    return summary
