"""Additional disposable Testnet7 cases. Called only by the coordinator's runner."""
import hashlib
import secrets
from decimal import Decimal

from segwit_address import decode_segwit_address, encode_segwit_address


def independent_bech32_checksum(address):
    """Independent BIP173 checksum implementation; not the reference codec helper."""
    if address.lower() != address and address.upper() != address:
        return False
    address = address.lower()
    split = address.rfind("1")
    if split < 1 or split + 7 > len(address) or len(address) > 90:
        return False
    alphabet = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
    hrp = address[:split]
    try:
        values = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
        values += [alphabet.index(c) for c in address[split + 1:]]
    except ValueError:
        return False
    generators = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    state = 1
    for value in values:
        top = state >> 25
        state = ((state & 0x1FFFFFF) << 5) ^ value
        for bit, generator in enumerate(generators):
            if top & (1 << bit):
                state ^= generator
    return state == 1  # Witness v0 uses Bech32, not Bech32m.


def public_test_wif(scalar):
    """Only public test scalars 1/2; never production key generation."""
    if scalar not in (1, 2):
        raise ValueError("Only intentionally public test scalars are permitted")
    payload = b"\xef" + scalar.to_bytes(32, "big") + b"\x01"
    data = payload + hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    alphabet, value, result = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz", int.from_bytes(data, "big"), ""
    while value:
        value, digit = divmod(value, 58)
        result = alphabet[digit] + result
    return result


def public_test_pubkey(scalar):
    if scalar not in (1, 2):
        raise ValueError("Only intentionally public test scalars are permitted")
    p = 2**256 - 2**32 - 977
    x = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
    y = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8
    if scalar == 2:
        slope = 3 * x * x * pow(2 * y, -1, p) % p
        next_x = (slope * slope - 2 * x) % p
        y, x = (slope * (x - next_x) - y) % p, next_x
    return bytes([2 + (y & 1)]).hex() + x.to_bytes(32, "big").hex()


def foreign_addresses(a, report, api):
    with report.case("valid-checksum-foreign-network-rejection", fatal=False) as row:
        program = bytes([0x42]) * 20
        addresses = {}
        for hrp in ("tugar", "sugar", "rugar"):
            address = encode_segwit_address(hrp, 0, program)
            api.require(independent_bech32_checksum(address), "Independent checksum proof failed")
            version, decoded = decode_segwit_address(hrp, address)
            api.require(version == 0 and bytes(decoded) == program, "Reference address round-trip failed")
            result = a.rpc("validateaddress", [address])
            api.require(result["isvalid"] == (hrp == "tugar"), "Valid-checksum network isolation failed")
            report.behavior("validateaddress", "positive" if hrp == "tugar" else "negative")
            addresses[hrp] = address
        row.update(addresses=addresses, checksum_proof="Reference codec round-trip plus independent BIP173 polymod")


def encryption(a, b, report, api):
    with report.case("encryption-lock-wrong-passphrase-change", fatal=False):
        wallet = "encryption-case"
        old, new = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        report.secrets_to_hide.update((old, new))
        a.rpc("createwallet", {"wallet_name": wallet})
        address = a.rpc("getnewaddress", ["", "legacy"], wallet)
        message = "Disposable encrypted Testnet7 signing " + secrets.token_hex(12)
        a.rpc("encryptwallet", [old], wallet)
        api.require(a.rpc("getwalletinfo", wallet=wallet)["unlocked_until"] == 0, "Encrypted wallet not locked")
        report.behavior("encryptwallet", "positive")
        api.reject(lambda: a.rpc("encryptwallet", [new], wallet))
        report.behavior("encryptwallet", "negative")
        api.reject(lambda: a.rpc("signmessage", [address, message], wallet))
        report.behavior("signmessage", "negative")
        api.reject(lambda: a.rpc("walletpassphrase", [new, 60], wallet))
        report.behavior("walletpassphrase", "negative")
        a.rpc("walletpassphrase", [old, 60], wallet)
        signature = a.rpc("signmessage", [address, message], wallet)
        api.require(b.rpc("verifymessage", [address, signature, message]), "Unlocked key signature failed")
        report.behavior("walletpassphrase", "positive")
        a.rpc("walletpassphrasechange", [old, new], wallet)
        a.rpc("walletlock", wallet=wallet)
        api.require(a.rpc("getwalletinfo", wallet=wallet)["unlocked_until"] == 0, "walletlock did not lock")
        report.behavior("walletlock", "positive")
        api.reject(lambda: a.rpc("walletpassphrase", [old, 60], wallet))
        a.rpc("walletpassphrase", [new, 60], wallet)
        signature = a.rpc("signmessage", [address, message], wallet)
        api.require(b.rpc("verifymessage", [address, signature, message]), "Passphrase change lost owned key")
        report.behavior("walletpassphrasechange", "positive")
        api.reject(lambda: a.rpc("walletpassphrasechange", [old, new], wallet))
        report.behavior("walletpassphrasechange", "negative")
        a.rpc("walletlock", wallet=wallet)


def toolbox(a, miner, fixture, mine, report, api):
    """Auxiliary wallets keep this group's fees out of the A/B transfer ledger."""
    wallet = "rpc-behavior"
    with report.case("auxiliary-and-watchonly-multisig-funding"):
        a.rpc("createwallet", {"wallet_name": wallet})
        addresses = [a.rpc("getnewaddress", ["", "bech32"], wallet) for _ in range(2)]
        pub1, pub2 = public_test_pubkey(1), public_test_pubkey(2)
        descriptions = {
            "multisig-watch": f"wsh(sortedmulti(2,{pub1},{pub2}))",
            "multisig-key1": f"wsh(sortedmulti(2,{public_test_wif(1)},{pub2}))",
            "multisig-key2": f"wsh(sortedmulti(2,{pub1},{public_test_wif(2)}))",
        }
        checked = {}
        for name, desc in descriptions.items():
            a.rpc("createwallet", {"wallet_name": name, "blank": True,
                                   "disable_private_keys": name == "multisig-watch"})
            checked[name] = desc + "#" + a.rpc("getdescriptorinfo", [desc])["checksum"]
            imported = a.rpc("importdescriptors", [[{"desc": checked[name], "timestamp": 0}]], name)
            api.require(imported[0]["success"], "Multisig descriptor import failed")
        multisig_address = a.rpc("deriveaddresses", [checked["multisig-watch"]])[0]
        miner.rpc("sendmany", {"dummy": "", "amounts": {addresses[0]: 2, addresses[1]: 3,
                               multisig_address: 1}, "fee_rate": 2}, "F")
        mine()
        api.require(a.rpc("getbalances", wallet=wallet)["mine"]["trusted"] == Decimal(5),
                    "Auxiliary wallet funding mismatch")

    with report.case("watch-only-two-independent-partial-PSBT-signers", fatal=False) as row:
        watch = "multisig-watch"
        coins = a.rpc("listunspent", [1, 9999999, [multisig_address]], watch)
        api.require(len(coins) == 1 and coins[0]["solvable"] and
                    not a.rpc("getwalletinfo", wallet=watch)["private_keys_enabled"],
                    "Watch-only multisig ownership classification mismatch")
        input_ = {k: coins[0][k] for k in ("txid", "vout")}
        created = a.rpc("walletcreatefundedpsbt", [[input_], {fixture["funding_address"]: 0.25}, 0,
                         {"add_inputs": False, "includeWatching": True, "changeAddress": multisig_address,
                          "fee_rate": 2}, True], watch)
        unsigned = created["psbt"]
        no_key = a.rpc("walletprocesspsbt", [unsigned, True, "ALL"], watch)
        api.require(not no_key["complete"], "Watch-only wallet unexpectedly signed")
        report.behavior("walletprocesspsbt", "negative")
        parts = [a.rpc("walletprocesspsbt", [unsigned, True, "ALL"], name)
                 for name in ("multisig-key1", "multisig-key2")]
        api.require(all(not part["complete"] for part in parts), "One signer unexpectedly completed 2-of-2")
        combined = a.rpc("combinepsbt", [[part["psbt"] for part in parts]])
        final = a.rpc("finalizepsbt", [combined])
        api.require(final["complete"], "Combined independent signatures did not finalize")
        api.require(a.rpc("testmempoolaccept", [[final["hex"]]])[0]["allowed"], "Multisig transaction rejected")
        txid = a.rpc("sendrawtransaction", [final["hex"]])
        miner.wait(lambda: txid in miner.rpc("getrawmempool"))
        mine()
        report.behavior("combinepsbt", "positive")
        report.behavior("finalizepsbt", "positive")
        report.behavior("walletprocesspsbt", "positive")
        row.update(txid=txid, scope="Public test scalars only; 2-of-2 native P2WSH; not hardware signing")

    with report.case("locked-coin-excluded-from-automatic-selection", fatal=False):
        coins = sorted(a.rpc("listunspent", wallet=wallet), key=lambda x: x["amount"])
        locked = {k: coins[0][k] for k in ("txid", "vout")}
        api.require(a.rpc("lockunspent", [False, [locked]], wallet), "Failed to lock selected coin")
        api.require(locked in a.rpc("listlockunspent", wallet=wallet), "Locked outpoint missing")
        txid = a.rpc("sendtoaddress", {"address": fixture["funding_address"], "amount": 0.1, "fee_rate": 2}, wallet)
        decoded = a.rpc("decoderawtransaction", [a.rpc("gettransaction", [txid], wallet)["hex"]])
        api.require(not any(x["txid"] == locked["txid"] and x["vout"] == locked["vout"] for x in decoded["vin"]),
                    "Automatic coin selection spent a locked coin")
        miner.wait(lambda: txid in miner.rpc("getrawmempool"))
        mine()
        api.require(a.rpc("lockunspent", [True, [locked]], wallet), "Failed to unlock selected coin")
        api.require(not a.rpc("listlockunspent", wallet=wallet), "Unlock did not clear lock")
        report.behavior("lockunspent", "positive")
        report.behavior("listlockunspent", "positive")

    with report.case("raw-wallet-signing-and-missing-input-negative", fatal=False) as row:
        coin = a.rpc("listunspent", wallet=wallet)[0]
        raw = a.rpc("createrawtransaction", [[{k: coin[k] for k in ("txid", "vout")}],
                    {fixture["funding_address"]: 0.01}])
        funded = a.rpc("fundrawtransaction", [raw, {"add_inputs": False, "fee_rate": 2}], wallet)
        signed = a.rpc("signrawtransactionwithwallet", [funded["hex"], [], "ALL"], wallet)
        api.require(signed["complete"], "Owned raw transaction not fully signed")
        api.require(a.rpc("testmempoolaccept", [[signed["hex"]]])[0]["allowed"], "Signed raw transaction rejected")
        txid = a.rpc("sendrawtransaction", [signed["hex"]])
        miner.wait(lambda: txid in miner.rpc("getrawmempool"))
        mine()
        missing = a.rpc("createrawtransaction", [[{"txid": "01" * 32, "vout": 0}],
                      {fixture["funding_address"]: 0.01}])
        partial = a.rpc("signrawtransactionwithwallet", [missing], wallet)
        api.require(not partial["complete"] and partial.get("errors"), "Missing input incorrectly signed")
        api.require(not a.rpc("testmempoolaccept", [[missing]])[0]["allowed"], "Missing-input transaction accepted")
        report.behavior("signrawtransactionwithwallet", "positive")
        report.behavior("signrawtransactionwithwallet", "negative")
        report.behavior("testmempoolaccept", "positive")
        report.behavior("testmempoolaccept", "negative")
        row.update(txid=txid, scope="Auxiliary wallet native-SegWit input; other raw input-type rows remain NOT RUN")

    for psbt_mode in (False, True):
        method = "psbtbumpfee" if psbt_mode else "bumpfee"
        with report.case(method + "-replacement-and-fee-negative", fatal=False) as row:
            original = a.rpc("sendtoaddress", {"address": fixture["funding_address"], "amount": 0.1,
                                               "replaceable": True, "fee_rate": 2}, wallet)
            miner.wait(lambda: original in miner.rpc("getrawmempool"))
            api.reject(lambda: a.rpc(method, [original, {"fee_rate": 2}], wallet))
            report.behavior(method, "negative")
            bumped = a.rpc(method, [original, {"fee_rate": 4}], wallet)
            if psbt_mode:
                signed = a.rpc("walletprocesspsbt", [bumped["psbt"], True, "ALL"], wallet)
                final = a.rpc("finalizepsbt", [signed["psbt"]])
                api.require(final["complete"], "Fee-bump PSBT incomplete")
                replacement = a.rpc("sendrawtransaction", [final["hex"]])
            else:
                replacement = bumped["txid"]
            miner.wait(lambda: replacement in miner.rpc("getrawmempool") and original not in miner.rpc("getrawmempool"))
            mine()
            tx = a.rpc("gettransaction", [replacement], wallet)
            api.require(tx["confirmations"] >= 1, "Replacement did not confirm")
            previous = a.rpc("gettransaction", [original], wallet)
            if psbt_mode:
                # The manual PSBT route never calls CommitBumpTransaction/MarkReplaced.
                api.require(previous["confirmations"] < 0 and replacement in previous["walletconflicts"],
                            "Original PSBT-bumped transaction does not conflict with confirmed replacement")
            else:
                api.require(previous.get("replaced_by_txid") == replacement,
                            "Original wallet transaction does not record replacement")
            api.reject(lambda: a.rpc(method, [replacement, {"fee_rate": 8}], wallet))
            report.behavior(method, "positive")
            row.update(original=original, replacement=replacement, fee=str(-tx["fee"]))


def run(a, b, fixture, mine, report, api):
    foreign_addresses(a, report, api)
    encryption(a, b, report, api)
    toolbox(a, b, fixture, mine, report, api)
