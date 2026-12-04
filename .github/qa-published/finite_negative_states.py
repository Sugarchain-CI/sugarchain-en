"""Finite Testnet7 semantic negatives; caller owns node lifecycle and funding."""
import base64
import hashlib
import secrets
from decimal import Decimal
from pathlib import Path


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _reject(api, node, method, params, wallet, code, phrase=None):
    try:
        node.rpc(method, params, wallet)
    except api.RpcFailure as error:
        _require(error.code == code, method + " returned an unexpected error code")
        if phrase is not None:
            _require(phrase.lower() in error.message.lower(), method + " used a different rejection path")
        return error.code
    raise AssertionError(method + " accepted the forbidden state")


def run(a, b, report, fixture, out, api):
    """Run on fresh funded A10/B5, public fixture F on b; mine/broadcast/stop nothing.

    All private backups and signing payloads remain beneath ``out``. The return
    value is sanitized metadata only. No existing A/B/F wallet is modified.
    """
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    (out / ".DO_NOT_ARCHIVE").write_text("Private synthetic wallet backup and signing state. Do not publish this directory.\n")
    wallet, restored = "qa-finite-negatives", "qa-finite-restored"
    state = {"ready": False, "owned_wallets": [], "codes": {}}
    result = {"schema": 1, "rpc_owner": "target-A", "mined_blocks": 0,
              "broadcast_transactions": 0, "actual_runtime_required": True,
              "scope": "Finite semantic input/state cases; no full-function or prior-group inheritance"}

    def invariant():
        return {"A": api.balance(a, "A"), "B": api.balance(b, "B"), "F": api.balance(b, "F"),
                "A_txcount": a.rpc("getwalletinfo", wallet="A")["txcount"],
                "B_txcount": b.rpc("getwalletinfo", wallet="B")["txcount"],
                "F_txcount": b.rpc("getwalletinfo", wallet="F")["txcount"],
                "tip_a": a.rpc("getbestblockhash"), "tip_b": b.rpc("getbestblockhash"),
                "mempool_a": sorted(a.rpc("getrawmempool")), "mempool_b": sorted(b.rpc("getrawmempool"))}

    with report.case("FN00-owned-public-fixture-prerequisites", fatal=False) as row:
        _require(fixture["genesis"] == api.GENESIS and fixture["height"] == 111 and
                 fixture.get("consensus_overrides") == [] and
                 "Intentionally public" in fixture.get("key_notice", ""), "Wrong public synthetic Testnet7 fixture")
        _require(a.rpc("getblockhash", [0]) == api.GENESIS == b.rpc("getblockhash", [0]), "Wrong Testnet7 genesis")
        state["before"] = invariant()
        _require(state["before"]["A"] == Decimal(10) and state["before"]["B"] == Decimal(5), "Fresh A10/B5 ledger required")
        _require(state["before"]["tip_a"] == state["before"]["tip_b"] and not state["before"]["mempool_a"] and
                 not state["before"]["mempool_b"], "Fresh synchronized empty-mempool pair required")
        state["wallets_before"] = sorted(a.rpc("listwallets"))
        _require(wallet not in state["wallets_before"] and restored not in state["wallets_before"], "Auxiliary wallet name already exists")
        a.rpc("createwallet", {"wallet_name": wallet, "load_on_startup": False})
        state["owned_wallets"].append(wallet)
        imported = a.rpc("importdescriptors", [[{"desc": fixture["funding_descriptor"], "timestamp": 0}]], wallet)
        _require(imported and all(item.get("success") for item in imported), "Public fixture descriptor import failed")
        coins = a.rpc("listunspent", [101, 9999999, [fixture["funding_address"]]], wallet)
        _require(coins, "No mature known-public fixture input")
        coin = sorted(coins, key=lambda item: (item["txid"], item["vout"]))[0]
        destination = a.rpc("getnewaddress", ["Finite semantic negatives", "bech32"], wallet)
        state["address"] = destination
        state["identity"] = a.rpc("getaddressinfo", [destination], wallet)["pubkey"]
        state["aux_balance"] = api.balance(a, wallet)
        inputs = [{"txid": coin["txid"], "vout": coin["vout"]}]
        outputs = {destination: str(Decimal(str(coin["amount"])) - Decimal("0.00010000"))}
        state["raw"] = a.rpc("createrawtransaction", [inputs, outputs, 0, True])
        state["psbt"] = a.rpc("createpsbt", [inputs, outputs, 0, True])
        _require(base64.b64decode(state["psbt"], validate=True).startswith(b"psbt\xff"), "PSBT positive prerequisite malformed")
        state["decoded"] = a.rpc("decoderawtransaction", [state["raw"]])
        state["ready"] = True
        row.update(rpc_owner="target-A/reference-B", mature_fixture_input=True, independent_A_B=True, setup_mining_by_module=0)

    with report.case("FN01-amount-overprecision-semantic-rejection", fatal=False) as row:
        _require(state["ready"], "FN00 prerequisite did not complete")
        code = _reject(api, a, "sendtoaddress", {"address": state["address"], "amount": "0.000000001", "fee_rate": 2}, "A", -3, "Invalid amount")
        _require(invariant() == state["before"], "Overprecision changed the ledger or mempool")
        report.behavior("sendtoaddress", "negative")
        row.update(rpc_owner="target-A", error_code=code, fractional_digits=9, ledger_and_mempool_unchanged=True)

    with report.case("FN02-duplicate-restore-preserves-source-and-destination", fatal=False) as row:
        _require(state["ready"], "FN00 prerequisite did not complete")
        backup = out / "aux-source.private.wallet"
        a.rpc("backupwallet", [str(backup)], wallet)
        source_sha = _sha(backup)
        a.rpc("unloadwallet", [wallet, False])
        try:
            a.rpc("restorewallet", [restored, str(backup), False])
            state["owned_wallets"].append(restored)
            expected = api.balance(a, restored)
            _require(expected == state["aux_balance"], "Positive restore balance mismatch")
            _require(a.rpc("getaddressinfo", [state["address"]], restored)["pubkey"] == state["identity"], "Positive restore lost the owned key")
            code = _reject(api, a, "restorewallet", [restored, str(backup), False], None, -36, "Database file exists")
            _require(_sha(backup) == source_sha and api.balance(a, restored) == expected,
                     "Duplicate restore changed source backup or destination balance")
            _require(a.rpc("getaddressinfo", [state["address"]], restored)["pubkey"] == state["identity"], "Duplicate restore changed destination key identity")
            restored_signature = a.rpc("signrawtransactionwithwallet", [state["raw"]], restored)
            _require(restored_signature["complete"] is True, "Duplicate restore left destination unable to sign its owned input")
            row.update(rpc_owner="target-A", error_code=code, source_backup_sha256=source_sha,
                       source_backup_unchanged=True, destination_key_and_balance_unchanged=True,
                       destination_owned_input_signature_complete=True)
            report.behavior("restorewallet", "positive")
            report.behavior("restorewallet", "negative")
        finally:
            if restored in a.rpc("listwallets"):
                a.rpc("unloadwallet", [restored, False])
            if wallet not in a.rpc("listwallets"):
                a.rpc("loadwallet", [wallet, False])
        state["backup"], state["backup_sha"] = backup, source_sha

    with report.case("FN03-malformed-and-truncated-actual-PSBT", fatal=False) as row:
        _require(state["ready"], "FN00 prerequisite did not complete")
        decoded = a.rpc("decodepsbt", [state["psbt"]])
        _require(len(decoded["tx"]["vin"]) == 1 and len(decoded["tx"]["vout"]) == 1, "Valid PSBT control is not the owned one-input transaction")
        raw = base64.b64decode(state["psbt"], validate=True)
        truncated = base64.b64encode(raw[:-1]).decode("ascii")
        codes = [_reject(api, a, "decodepsbt", ["%not-base64%"], None, -22),
                 _reject(api, a, "decodepsbt", [truncated], None, -22)]
        report.behavior("decodepsbt", "positive")
        report.behavior("decodepsbt", "negative")
        row.update(rpc_owner="target-A", actual_owned_input_PSBT_control=True, invalid_base64_code=codes[0], truncated_map_code=codes[1])

    with report.case("FN04-funded-locked-raw-and-PSBT-signing-with-unlock-controls", fatal=False) as row:
        _require(state["ready"], "FN00 prerequisite did not complete")
        passphrase = secrets.token_urlsafe(32)
        report.secrets_to_hide.add(passphrase)
        a.rpc("encryptwallet", [passphrase], wallet)
        _require(a.rpc("getwalletinfo", wallet=wallet)["unlocked_until"] == 0, "Encrypted auxiliary wallet did not lock")
        raw_code = _reject(api, a, "signrawtransactionwithwallet", [state["raw"]], wallet, -13)
        psbt_code = _reject(api, a, "walletprocesspsbt", [state["psbt"], True, "ALL"], wallet, -13)
        unsigned = a.rpc("walletprocesspsbt", [state["psbt"], False, "ALL"], wallet)
        _require(unsigned["complete"] is False, "sign=false unexpectedly completed an unsigned PSBT")
        a.rpc("walletpassphrase", [passphrase, 60], wallet)
        try:
            signed_raw = a.rpc("signrawtransactionwithwallet", [state["raw"]], wallet)
            signed_psbt = a.rpc("walletprocesspsbt", [state["psbt"], True, "ALL"], wallet)
            _require(signed_raw["complete"] is True and signed_psbt["complete"] is True, "Unlocked owned-input signature incomplete")
            final = a.rpc("finalizepsbt", [signed_psbt["psbt"]])
            _require(final["complete"] is True, "Unlocked PSBT could not finalize")
            for raw in (signed_raw["hex"], final["hex"]):
                tx = a.rpc("decoderawtransaction", [raw])
                _require(tx["txid"] == state["decoded"]["txid"] and tx["vout"] == state["decoded"]["vout"], "Signing changed the owned transaction")
                admission = a.rpc("testmempoolaccept", [[raw]])
                _require(len(admission) == 1 and admission[0]["allowed"] is True, "Unlocked signed control rejected by consensus admission")
        finally:
            a.rpc("walletlock", wallet=wallet)
        _require(api.balance(a, wallet) == state["aux_balance"] and invariant() == state["before"], "Sign-only controls changed funds or mempool")
        for method in ("signrawtransactionwithwallet", "walletprocesspsbt"):
            report.behavior(method, "negative")
            report.behavior(method, "positive")
        row.update(rpc_owner="target-A", raw_locked_code=raw_code, PSBT_sign_true_locked_code=psbt_code,
                   PSBT_sign_false_locked_complete=False, unlocked_raw_complete=True, unlocked_PSBT_complete=True,
                   both_admission_controls_allowed=True, no_broadcast=True)

    with report.case("FN05-unusable-owned-backup-destination", fatal=False) as row:
        _require(state["ready"], "FN00 prerequisite did not complete")
        blocker = out / "regular-file-parent.private"
        blocker.write_bytes(b"Owned QA path is deliberately not a directory.\n")
        code = _reject(api, a, "backupwallet", [str(blocker / "cannot-create.wallet")], wallet, -4, "Wallet backup failed")
        _require(api.balance(a, wallet) == state["aux_balance"] and
                 a.rpc("getaddressinfo", [state["address"]], wallet)["pubkey"] == state["identity"], "Failed backup changed source wallet identity or balance")
        report.behavior("backupwallet", "negative")
        row.update(rpc_owner="target-A", error_code=code, source_wallet_usable=True, owned_path_only=True)

    with report.case("FN06-out-of-range-height-query", fatal=False) as row:
        code = _reject(api, a, "getblockhash", [-1], None, -8, "Block height out of range")
        report.behavior("getblockhash", "negative")
        row.update(rpc_owner="target-A", error_code=code, method_specific_range_path=True, shared_unknown_argument_guard=False)

    with report.case("FN07-ledger-mempool-source-and-wallet-cleanup", fatal=False) as row:
        for name in reversed(state["owned_wallets"]):
            if name in a.rpc("listwallets"):
                a.rpc("unloadwallet", [name, False])
        _require(state["ready"] and invariant() == state["before"], "Module changed A/B/F ledger, transaction membership, tip, or mempool")
        _require(sorted(a.rpc("listwallets")) == state["wallets_before"], "Auxiliary wallet remains loaded")
        _require("backup" in state and _sha(state["backup"]) == state["backup_sha"], "Owned source backup missing or changed")
        row.update(rpc_owner="target-A/reference-B", A_B_F_balances_unchanged=True,
                   caller_wallet_set_restored=True, tips_and_mempools_unchanged=True, source_backup_unchanged=True)
    result["optional_not_run"] = ["Premature coinbase admission is a separate optional state, not counted by this module."]
    return result
