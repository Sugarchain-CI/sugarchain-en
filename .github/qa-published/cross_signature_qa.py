#!/usr/bin/env python3
"""Receive an existing public Linux GUI signature using a published native CLI."""
import argparse
import contextlib
import json
import os
import platform
import shutil
from pathlib import Path

import artifact_qa as api


class GuardedReport(api.Report):
    @contextlib.contextmanager
    def case(self, name, fatal=True):
        with super().case(name, fatal=fatal) as row:
            try:
                yield row
            except BaseException as error:
                row.update(status="FAIL", **self.diagnostic(error))
                raise


class NormalNode(api.Node):
    def __init__(self, *args, registry, **kwargs):
        registry.append(self)
        self.stop_receipt = None
        super().__init__(*args, **kwargs)

    def stop(self):
        process = getattr(self, "process", None)
        if process is None:
            return
        if self.stop_receipt is not None:
            api.require(self.stop_receipt["exit_code"] == 0, "Earlier owned stop failed")
            return
        api.require(process.poll() is None, "Owned node exited before its normal stop")
        self.rpc("stop", timeout=10)
        process.wait(timeout=45)
        api.require(process.returncode == 0, "Owned node did not stop normally")
        self.stop_receipt = {"exit_code": process.returncode, "forced": False}
        self.log.close()


def finish_owned_nodes(owned, report, metadata, completed, failed):
    try:
        for index, node in enumerate(owned):
            try:
                with report.case("cross-normal-owned-stop-" + str(index), fatal=False) as row:
                    node.stop()
                    api.require(node.stop_receipt is not None, "Owned process never reached a normal stop")
                    api.require(node.stop_receipt.get("exit_code") == 0 and node.stop_receipt.get("forced") is False,
                                "Owned stop receipt did not prove normal exit0")
                    row.update(node.stop_receipt)
            except BaseException as error:
                failed = True
                report.cases.append({"id": "cross-stop-interrupted-" + str(index),
                                     "status": "FAIL", **report.diagnostic(error)})
    finally:
        metadata["owned_launches"] = len(owned)
        metadata["normal_stops"] = sum(isinstance(getattr(node, "stop_receipt", None), dict) and
                                       node.stop_receipt.get("exit_code") == 0 and
                                       node.stop_receipt.get("forced") is False for node in owned)
        all_stopped = metadata["normal_stops"] == len(owned)
        metadata["status"] = "FAIL" if failed or not completed or not all_stopped or any(
            case["status"] == "FAIL" for case in report.cases) else "PASS"
        report.finish(metadata)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=("macos-arm64", "linux-x86_64"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--asset-directory", type=Path)
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    os.chmod(output, 0o700)
    report = GuardedReport(output, args.target)
    owned, failed, completed = [], False, False
    metadata = {"suite": "public-cross-P0-message-signature-only", "gui": "NOT RUN",
                "mode": "NATIVE-CI-CLI" if os.environ.get("GITHUB_ACTIONS") == "true" else "NATIVE-LOCAL-CLI",
                "host": {"system": platform.system(), "machine": platform.machine(),
                         "kernel_release": platform.release(), "logical_cpus": os.cpu_count()},
                "actual_generated_blocks": 0, "funding_or_wallet_creation": False,
                "private_state_uploaded": False, "prior_suites_repeated": False,
                "source_platform": "Native Linux en.13 GUI; existing public vector",
                "network_scope": "Offline signature transfer, not live cross-host peering"}
    try:
        with report.case("cross-source-binding") as row:
            pins_path = here / "cross-signature-source-pins.json"
            pins = json.loads(pins_path.read_text())
            for name, digest in pins["files"].items():
                api.require(Path(name).name == name, "Source pin must be a sibling basename")
                api.require(api.sha(here / name) == digest, "Cross-signature source pin changed")
            config = json.loads((here / "matrix.json").read_text())
            target = config["targets"][args.target]
            api.require(not target.get("emulator"), "Native receiver required")
            machines = {target["machine"], "arm64" if target["machine"] == "aarch64" else target["machine"]}
            api.require(platform.machine().lower() in machines, "Native architecture mismatch")
            api.require(platform.system() == ("Darwin" if args.target.startswith("macos") else "Linux"), "Native OS mismatch")
            vector_path = here / "public-linux-gui-signature.json"
            vector = json.loads(vector_path.read_text())
            api.require(vector["source"]["source_commit"] == config["source"], "Producer source mismatch")
            api.require(set(vector["vector"]) == {"address", "message", "signature"}, "Unexpected vector fields")
            metadata.update(source=config["source"], release=config["release"],
                            public_vector_sha256=api.sha(vector_path), vector_provenance=vector["source"])
            row.update(source_files=len(pins["files"]), source_pins_sha256=api.sha(pins_path))
        if args.asset_directory:
            def cached_download(url, path, limit=256 * 1024 * 1024):
                source = args.asset_directory.resolve() / url.rsplit("/", 1)[-1]
                api.require(source.is_file() and source.stat().st_size <= limit, "Cached signed asset unavailable")
                shutil.copyfile(source, path)
            api.download = cached_download
        with report.case("cross-authenticated-published-package") as row:
            base, sums = api.verify_release(output / "downloads", config, here / "release-public.asc")
            api.require(sums[target["asset"]] == pins["frozen_asset_sha256"][target["asset"]],
                        "Published asset differs from the frozen QA selection")
            unpacked = api.fetch(base, sums, target["asset"], output / "downloads")
            daemon, cli = (api.find_binary(unpacked, name) for name in ("sugarchaind", "sugarchain-cli"))
            api.require(daemon is not None and cli is not None, "Published receiver programs absent")
            daemon_hash, cli_hash = api.sha(daemon), api.sha(cli)
            row.update(asset=target["asset"], asset_sha256=sums[target["asset"]],
                       signer=config["signer_fingerprint"], daemon_sha256=daemon_hash, cli_sha256=cli_hash,
                       daemon_abi=api.abi(daemon, target), cli_abi=api.abi(cli, target))
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(output / "config.private")
        with report.case("cross-owned-Testnet7-genesis-only") as row:
            node = NormalNode(daemon, output / "receiver.private", report, env=env, timeout=60, registry=owned)
            node.rpc("setnetworkactive", [False], timeout=10)
            info = node.rpc("getblockchaininfo", timeout=10)
            api.require(info["chain"] == "test" and info["blocks"] == 0, "Receiver is not empty Testnet7")
            api.require(node.rpc("getblockhash", [0], timeout=10) == api.GENESIS, "Receiver genesis mismatch")
            api.require(not node.rpc("getpeerinfo", timeout=10), "Unexpected peer")
            row.update(chain="test", blocks=0, genesis=api.GENESIS, connections=0)
        public = vector["vector"]
        cli_args = [str(cli), "-testnet", f"-datadir={node.directory}", f"-rpcport={node.rpcport}",
                    "verifymessage", public["address"], public["signature"]]
        with report.case("cross-Linux-GUI-public-vector-positive") as row:
            result = json.loads(api.command([*cli_args, public["message"]], env=env, timeout=20))
            api.require(result is True, "Foreign Linux GUI signature rejected")
            row.update(actual_published_cli=True, received_original=True, message_bytes=len(public["message"].encode()))
        with report.case("cross-altered-message-negative") as row:
            result = json.loads(api.command([*cli_args, public["message"] + " altered"], env=env, timeout=20))
            api.require(result is False, "Altered foreign message accepted")
            row.update(actual_published_cli=True, altered_message_accepted=False)
        with report.case("cross-no-wallet-mining-peer-or-binary-side-effects") as row:
            api.require(node.rpc("getblockcount", timeout=10) == 0, "Unexpected generated block")
            api.require(not node.rpc("listwallets", timeout=10), "Unexpected wallet")
            api.require(not node.rpc("getrawmempool", timeout=10) and not node.rpc("getpeerinfo", timeout=10), "Unexpected transaction or peer")
            api.require(api.sha(daemon) == daemon_hash and api.sha(cli) == cli_hash, "Published binaries changed")
            api.require(api.sha(vector_path) == metadata["public_vector_sha256"], "Public input changed")
            row.update(blocks=0, wallets=0, peers=0, published_binaries_unchanged=True, public_vector_unchanged=True)
        completed = True
    except BaseException as error:
        failed = True
        report.cases.append({"id": "cross-controller-fatal", "status": "FAIL", **report.diagnostic(error)})
    finally:
        finish_owned_nodes(owned, report, metadata, completed, failed)
    if metadata["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
