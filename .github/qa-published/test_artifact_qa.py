"""Synthetic unit checks; never launch binaries or access a real wallet/network."""
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import artifact_qa as qa


class ArtifactQaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_ppc64_is_big_endian_and_not_ppc64le(self):
        binary = self.root / "sugarchaind"
        header = bytearray(64)
        header[:6] = b"\x7fELF\x02\x02"
        struct.pack_into(">H", header, 18, 21)
        binary.write_bytes(header)
        target = {"elf_class": 2, "elf_data": 2, "elf_machine": 21}
        self.assertIn("data=2", qa.abi(binary, target))
        header[5] = 1
        struct.pack_into("<H", header, 18, 21)
        binary.write_bytes(header)
        with self.assertRaisesRegex(AssertionError, "endianness"):
            qa.abi(binary, target)

    def test_macho_wrong_cpu_rejected(self):
        binary = self.root / "app"
        binary.write_bytes(b"\xcf\xfa\xed\xfe" + struct.pack("<I", 16777228) + bytes(56))
        qa.abi(binary, {"macho_cpu": 16777228})
        with self.assertRaisesRegex(AssertionError, "CPU"):
            qa.abi(binary, {"macho_cpu": 16777223})

    def test_helper_discovery_includes_packaged_libexec(self):
        helper = self.root / "libexec/sugarchain-cli"
        helper.parent.mkdir()
        helper.write_bytes(b"synthetic executable")
        self.assertEqual(qa.find_binary(self.root, "sugarchain-cli"), helper)

    def fixture(self):
        bootstrap = self.root / "bootstrap.dat"
        bootstrap.write_bytes(b"synthetic fixture framing only")
        manifest = {"network": "ISOLATED-TESTNET7", "genesis": qa.GENESIS,
                    "height": 111, "tip": "01" * 32, "consensus_overrides": [],
                    "bootstrap_sha256": qa.sha(bootstrap), "bootstrap_bytes": bootstrap.stat().st_size,
                    "key_notice": "Intentionally public synthetic test fixture"}
        path = self.root / "fixture-manifest.json"
        qa.dump(path, manifest)
        return path, manifest

    def test_fixture_hash_pin_and_overrides(self):
        path, manifest = self.fixture()
        qa.check_fixture(self.root, qa.sha(path))
        with self.assertRaisesRegex(AssertionError, "pin"):
            qa.check_fixture(self.root, "00" * 32)
        manifest["consensus_overrides"] = ["powLimit"]
        qa.dump(path, manifest)
        with self.assertRaisesRegex(AssertionError, "override"):
            qa.check_fixture(self.root, qa.sha(path))

    def test_bootstrap_mutation_is_not_trusted(self):
        path, _ = self.fixture()
        pin = qa.sha(path)
        (self.root / "bootstrap.dat").write_bytes(b"mutated")
        with self.assertRaisesRegex(AssertionError, "hash"):
            qa.check_fixture(self.root, pin)

    def test_legacy_fixture_target_and_source_pin(self):
        wallet = self.root / "legacy-wallet.dat"
        wallet.write_bytes(b"synthetic BDB placeholder only")
        manifest = {"target_genesis": qa.GENESIS, "key_notice": "Intentionally public synthetic fixture",
                    "wallet_sha256": qa.sha(wallet)}
        path = self.root / "legacy-manifest.json"
        qa.dump(path, manifest)
        self.assertEqual(qa.legacy_fixture(self.root, qa.sha(path))[1], wallet)
        wallet.write_bytes(b"mutated")
        with self.assertRaisesRegex(AssertionError, "checksum"):
            qa.legacy_fixture(self.root, qa.sha(path))

    def manifest_verification(self, *, tamper=False, wrong_signer=False, no_status=False, failed=False):
        config = {"repository": "example/repo", "release": "tag", "signer_fingerprint": "A" * 40}
        plain = hashlib.sha256(b"asset").hexdigest() + "  asset.tar.gz\n"

        def download(_url, path, _limit):
            path.write_text("tampered\n" if tamper and path.name == "SHA256SUMS" else plain)

        def verifier(args, **_kw):
            self.assertEqual(args[0], "gpgv")
            self.assertEqual(args[args.index("--output") + 1], "-")
            self.assertEqual(args[args.index("--status-fd") + 1], "2")
            signer = "B" * 40 if wrong_signer else config["signer_fingerprint"]
            status = "" if no_status else "[GNUPG:] VALIDSIG " + signer + " 2026 0 0 4 0 22 8 01 " + signer
            return qa.subprocess.CompletedProcess(args, 1 if failed else 0, plain.encode(), status.encode())

        with patch.object(qa, "download", side_effect=download), patch.object(qa, "command", return_value=""), patch.object(qa.subprocess, "check_output", return_value=b"public key"), patch.object(qa.subprocess, "run", side_effect=verifier):
            return qa.verify_release(self.root / "release", config, self.root / "public.asc")

    def test_clear_signed_text_binds_plain_manifest(self):
        _, sums = self.manifest_verification()
        self.assertEqual(list(sums), ["asset.tar.gz"])

    def test_unsigned_plain_manifest_substitution_rejected(self):
        with self.assertRaisesRegex(AssertionError, "differs"):
            self.manifest_verification(tamper=True)

    def test_wrong_signer_rejected(self):
        with self.assertRaisesRegex(AssertionError, "signer"):
            self.manifest_verification(wrong_signer=True)

    def test_success_without_validsig_is_rejected(self):
        with self.assertRaisesRegex(AssertionError, "signer"):
            self.manifest_verification(no_status=True)

    def test_nonzero_verifier_is_rejected_even_with_validsig(self):
        with self.assertRaises(qa.CommandFailure):
            self.manifest_verification(failed=True)

    def test_stale_verified_file_is_not_trusted(self):
        directory = self.root / "release"
        directory.mkdir()
        (directory / "verified.txt").write_text("stale unverified bytes\n")
        self.manifest_verification()
        self.assertNotIn("stale", (directory / "verified.txt").read_text())

    def test_rpc_success_and_error_are_separate_partial_coverage(self):
        report = qa.Report(self.root, "synthetic")
        with report.case("message-negative"):
            report.rpc_result("signmessage", -5)
        self.assertEqual(report.rpc_results["signmessage"]["success_cases"], [])
        self.assertEqual(report.rpc_results["signmessage"]["error_cases"], ["message-negative"])
        with report.case("message-positive"):
            report.rpc_result("signmessage")
        self.assertEqual(report.rpc_results["signmessage"]["success_cases"], ["message-positive"])

    def test_expected_rejection_does_not_accept_success(self):
        self.assertEqual(qa.reject(lambda: (_ for _ in ()).throw(qa.RpcFailure(-5))), -5)
        with self.assertRaises(AssertionError):
            qa.reject(lambda: True)


if __name__ == "__main__":
    unittest.main()
