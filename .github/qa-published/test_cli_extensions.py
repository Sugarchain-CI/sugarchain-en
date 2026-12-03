"""Synthetic only: no nodes, network calls, production keys or source builds."""
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import artifact_qa as qa
import cli_extensions as ext
from segwit_address import decode_segwit_address, encode_segwit_address


class ExtensionTests(unittest.TestCase):
    def test_valid_foreign_hrps_have_independent_checksum_and_same_program(self):
        program = bytes([0x42]) * 20
        addresses = []
        for hrp in ("tugar", "sugar", "rugar"):
            address = encode_segwit_address(hrp, 0, program)
            self.assertTrue(ext.independent_bech32_checksum(address))
            version, decoded = decode_segwit_address(hrp, address)
            self.assertEqual((version, bytes(decoded)), (0, program))
            changed = address[:-1] + ("q" if address[-1] != "q" else "p")
            self.assertFalse(ext.independent_bech32_checksum(changed))
            self.assertEqual(decode_segwit_address(hrp, changed), (None, None))
            addresses.append(address)
        self.assertEqual(len(set(addresses)), 3)

    def test_mixed_case_not_accepted_as_checksum_proof(self):
        address = encode_segwit_address("sugar", 0, bytes(20))
        self.assertFalse(ext.independent_bech32_checksum("S" + address[1:]))

    def test_test_wif_payload_is_network_239_and_public_scalar_only(self):
        alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
        for scalar in (1, 2):
            encoded = ext.public_test_wif(scalar)
            number = 0
            for c in encoded:
                number = number * 58 + alphabet.index(c)
            decoded = number.to_bytes(38, "big")
            self.assertEqual(decoded[:-4], b"\xef" + scalar.to_bytes(32, "big") + b"\x01")
            self.assertEqual(decoded[-4:], hashlib.sha256(hashlib.sha256(decoded[:-4]).digest()).digest()[:4])
        with self.assertRaises(ValueError):
            ext.public_test_wif(123456)

    def test_public_scalar_pubkeys_are_distinct_valid_curve_points(self):
        p = 2**256 - 2**32 - 977
        result = []
        for scalar in (1, 2):
            compressed = bytes.fromhex(ext.public_test_pubkey(scalar))
            self.assertEqual(len(compressed), 33)
            x = int.from_bytes(compressed[1:], "big")
            y_squared = (x*x*x + 7) % p
            y = pow(y_squared, (p + 1)//4, p)
            self.assertEqual(y*y % p, y_squared)
            result.append(compressed)
        self.assertNotEqual(*result)
        with self.assertRaises(ValueError):
            ext.public_test_pubkey(123456)

    def test_diagnostics_keep_code_but_hide_keys_descriptors_and_passphrase(self):
        secret, wif = "unique secret passphrase", ext.public_test_wif(1)
        with tempfile.TemporaryDirectory() as tmp:
            report = qa.Report(Path(tmp), "synthetic")
            report.secrets_to_hide.add(secret)
            message = f"Invalid descriptor wpkh({wif})#abcdef00 using {secret}; additional {wif}"
            diagnostic = report.diagnostic(qa.RpcFailure(-4, message))
            self.assertEqual(diagnostic["code"], -4)
            text = json.dumps(diagnostic)
            self.assertNotIn(secret, text)
            self.assertNotIn(wif, text)
            self.assertIn("Invalid descriptor", text)
            self.assertLessEqual(len(diagnostic["reason"]), 300)

    def test_rpc_presence_or_success_call_is_not_behavior_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = qa.Report(Path(tmp), "synthetic")
            report.rpc_result("getwalletinfo")
            self.assertNotIn("getwalletinfo", report.behavior_results)
            with report.case("explicit-property-check"):
                report.behavior("getwalletinfo", "positive")
            self.assertEqual(report.behavior_results["getwalletinfo"]["positive"], ["explicit-property-check"])
            self.assertEqual(report.behavior_results["getwalletinfo"]["negative"], [])

    def test_foreign_network_case_proves_checksums_before_rpc(self):
        calls = []

        class FakeNode:
            def rpc(self, method, params):
                self_outer.assertEqual(method, "validateaddress")
                self_outer.assertTrue(ext.independent_bech32_checksum(params[0]))
                calls.append(params[0])
                return {"isvalid": params[0].startswith("tugar1")}

        self_outer = self
        with tempfile.TemporaryDirectory() as tmp:
            report = qa.Report(Path(tmp), "synthetic")
            ext.foreign_addresses(FakeNode(), report, SimpleNamespace(require=qa.require))
            self.assertEqual(report.cases[0]["status"], "PASS")
            self.assertEqual(len(calls), 3)
            self.assertTrue(report.behavior_results["validateaddress"]["negative"])


if __name__ == "__main__":
    unittest.main()
