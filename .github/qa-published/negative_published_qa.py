#!/usr/bin/env python3
"""Run the finite wallet error-state supplement on actual published binaries."""
import argparse
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import artifact_qa as api
from qa_indexes import wait_for_indexes


def finish_owned_nodes(nodes, report, metadata):
    """Attempt every owned stop and retain final evidence after cleanup errors."""
    try:
        for index, node in enumerate(nodes):
            try:
                with report.case("negative-clean-owned-stop-" + str(index), fatal=False) as row:
                    api.require(node.process.poll() is None, "Owned node exited before cleanup")
                    node.rpc("stop")
                    node.process.wait(timeout=45)
                    api.require(node.process.returncode == 0, "Owned node exit was nonzero")
                    row.update(exit_code=0)
            except Exception as error:
                report.cases.append({"id": "negative-owned-stop-guard-" + str(index),
                                     "status": "FAIL", **report.diagnostic(error)})
            finally:
                try:
                    node.stop()
                except Exception as error:
                    report.cases.append({"id": "negative-owned-stop-fallback-" + str(index),
                                         "status": "FAIL", **report.diagnostic(error)})
    finally:
        report.finish(metadata)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--fixture-manifest-sha256", required=True)
    parser.add_argument("--asset-directory", type=Path)
    parser.add_argument("--node-timeout", type=int, default=900)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    os.chmod(args.output, 0o700)
    config = json.loads(Path(__file__).with_name("matrix.json").read_text())
    target = config["targets"][args.target]
    report = api.Report(args.output, args.target)
    metadata = {
        "mode": "EMULATED-CLI" if target.get("emulator") else
                ("NATIVE-CI-CLI" if os.environ.get("GITHUB_ACTIONS") == "true" else "NATIVE-LOCAL-CLI"),
        "host": {"system": platform.system(), "machine": platform.machine(),
                 "kernel_release": platform.release(), "logical_cpus": os.cpu_count(),
                 "python": sys.version.split()[0], "byteorder": sys.byteorder},
        "release": config["release"], "source": config["source"],
        "suite": "finite-negative-states-only", "gui": "NOT RUN",
        "private_state_uploaded": False, "old_funded_suite_repeated": False,
        "mining_limit": 4, "qa_node_index_flags": list(api.QA_INDEX_FLAGS),
    }
    nodes, failure = [], False
    try:
        with report.case("negative-controller-source-binding") as row:
            pins_path = Path(__file__).with_name("negative-source-pins.json")
            pins = json.loads(pins_path.read_text())
            for name, expected in pins["files"].items():
                api.require(Path(name).name == name, "Source pin must be a sibling basename")
                api.require(api.sha(pins_path.with_name(name)) == expected, "Frozen negative source changed: " + name)
            row.update(source_files=len(pins["files"]), manifest_sha256=api.sha(pins_path))
        module_path = Path(__file__).with_name("finite_negative_states.py")
        spec = importlib.util.spec_from_file_location("published_finite_negative_states", module_path)
        negative = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(negative)
        if args.asset_directory:
            def local_download(url, path, limit=256 * 1024 * 1024):
                source = args.asset_directory.resolve() / url.rsplit("/", 1)[-1]
                api.require(source.is_file() and source.stat().st_size <= limit, "Local signed asset unavailable")
                shutil.copyfile(source, path)
            api.download = local_download
        with report.case("negative-authenticated-published-package") as row:
            if not target.get("emulator"):
                allowed = {target["machine"], "arm64" if target["machine"] == "aarch64" else target["machine"]}
                api.require(platform.machine().lower() in allowed, "Native host architecture mismatch")
            base, sums = api.verify_release(args.output / "downloads", config, args.public_key.resolve())
            unpacked = api.fetch(base, sums, target["asset"], args.output / "downloads")
            binary = api.find_binary(unpacked, "sugarchaind")
            cli = api.find_binary(unpacked, "sugarchain-cli")
            api.require(binary is not None and cli is not None, "Required target programs absent")
            row.update(asset=target["asset"], sha256=sums[target["asset"]],
                       signer=config["signer_fingerprint"], daemon_abi=api.abi(binary, target),
                       cli_abi=api.abi(cli, target), daemon_sha256=api.sha(binary), cli_sha256=api.sha(cli))
        prefix, env = [], os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(args.output / "config.private")
        if target.get("emulator"):
            emulator, sysroot = target["emulator"], target["sysroot"]
            api.require(shutil.which(emulator) and Path(sysroot).is_dir(), "Required target emulator/sysroot absent")
            binfmt = Path("/proc/sys/fs/binfmt_misc") / emulator
            api.require(binfmt.is_file() and binfmt.read_text().startswith("enabled\n"),
                        "Target dispatcher requires enabled binfmt")
            prefix = [emulator, "-L", sysroot]
            env["QEMU_LD_PREFIX"] = sysroot
            metadata.update(emulator=api.command([emulator, "--version"]).splitlines()[0],
                            sysroot=sysroot, target_byteorder="little" if target["elf_data"] == 1 else "big",
                            emulation_scope="Target user-mode ABI; not a native target-kernel or performance measurement")
        reference = binary
        if target.get("emulator"):
            with report.case("negative-authenticated-native-reference") as row:
                refroot = api.fetch(base, sums, config["reference_asset"], args.output / "downloads")
                reference = api.find_binary(refroot, "sugarchaind")
                api.require(reference is not None, "Native reference daemon absent")
                row.update(asset=config["reference_asset"], sha256=sums[config["reference_asset"]],
                           abi=api.abi(reference, config["targets"]["linux-x86_64"]))
        with report.case("negative-genuine-Testnet7-fixture") as row:
            fixture, bootstrap = api.check_fixture(args.fixture.resolve(), args.fixture_manifest_sha256)
            row.update(height=fixture["height"], tip=fixture["tip"], bootstrap_sha256=fixture["bootstrap_sha256"])
        with report.case("negative-independent-target-reference-startup") as row:
            a = api.Node(binary, args.output / "node-A.private", report, prefix, env, bootstrap, args.node_timeout)
            nodes.append(a)
            b = api.Node(reference, args.output / "node-B.private", report, (), env.copy(), bootstrap, args.node_timeout)
            nodes.append(b)
            for node in (a, b):
                node.wait(lambda node=node: node.rpc("getbestblockhash") == fixture["tip"])
                api.require(node.rpc("getblockhash", [0]) == api.GENESIS and
                            node.rpc("getblockchaininfo")["chain"] == "test", "Wrong isolated chain")
            response = subprocess.run([*prefix, str(cli), "-testnet", "-datadir=" + str(a.directory),
                                       "-rpcport=" + str(a.rpcport), "getblockhash", "0"],
                                      env=env, capture_output=True, text=True, timeout=180)
            api.require(response.returncode == 0 and response.stdout.strip() == api.GENESIS,
                        "Actual target CLI genesis check failed")
            a.rpc("addnode", ["127.0.0.1:" + str(b.p2pport), "onetry"])
            a.wait(lambda: a.rpc("getconnectioncount") > 0)
            row.update(genesis=api.GENESIS, independent_owned_directories=True,
                       target_cli_genesis=True, subversion_observed_only=a.rpc("getnetworkinfo")["subversion"])
        with report.case("negative-fresh-owned-funding-one-block") as row:
            a.rpc("createwallet", {"wallet_name": "A", "load_on_startup": False})
            b.rpc("createwallet", {"wallet_name": "B", "load_on_startup": False})
            b.rpc("createwallet", {"wallet_name": "F", "blank": True, "load_on_startup": False})
            imported = b.rpc("importdescriptors", [[{"desc": fixture["funding_descriptor"], "timestamp": 0}]], "F")
            api.require(all(x["success"] for x in imported), "Known deliberately public funding descriptor import failed")
            aa = a.rpc("getnewaddress", ["finite-negative-A", "legacy"], "A")
            bb = b.rpc("getnewaddress", ["finite-negative-B", "bech32"], "B")
            api.require(a.rpc("getaddressinfo", [aa], "A")["pubkey"] !=
                        b.rpc("getaddressinfo", [bb], "B")["pubkey"], "Payment keys must be independent")
            funded = b.rpc("walletcreatefundedpsbt", [[], {aa: 10, bb: 5}, 0,
                           {"changeAddress": fixture["funding_address"], "fee_rate": 2}], "F")
            signed = b.rpc("walletprocesspsbt", [funded["psbt"]], "F")
            final = b.rpc("finalizepsbt", [signed["psbt"]])
            api.require(final["complete"], "Controlled funding PSBT incomplete")
            txid = b.rpc("sendrawtransaction", [final["hex"]])
            a.wait(lambda: txid in a.rpc("getrawmempool"))
            blocks = b.rpc("generatetoaddress", [1, fixture["funding_address"], 1000000], "F")
            api.require(len(blocks) == 1, "Exactly one unchanged-consensus setup block is allowed")
            a.wait(lambda: a.rpc("getbestblockhash") == blocks[0])
            a.wait(lambda: api.balance(a, "A") == 10)
            b.wait(lambda: api.balance(b, "B") == 5)
            api.require(api.balance(a, "A") == 10 and api.balance(b, "B") == 5, "Fresh A10/B5 ledger mismatch")
            metadata["mined_confirmation_blocks"] = 1
            row.update(funding_txid=txid, height=fixture["height"] + 1,
                       target_units=1000000000, reference_units=500000000,
                       miner="reference-B/F", consensus_overrides=False)
        wait_for_indexes(a, b, report, timeout_seconds=args.node_timeout)
        negative.run(a, b, report, fixture, args.output / "finite-negative-profile", api)
        with report.case("negative-post-profile-ledger-and-height") as row:
            api.require(a.rpc("getblockcount") == fixture["height"] + 1 and
                        b.rpc("getblockcount") == fixture["height"] + 1, "Profile changed the setup block budget")
            api.require(a.rpc("getbestblockhash") == blocks[0] and b.rpc("getbestblockhash") == blocks[0],
                        "Profile changed the controlled chain tip")
            api.require(api.balance(a, "A") == 10 and api.balance(b, "B") == 5, "Negative profile changed the ledger")
            api.require(not a.rpc("getrawmempool") and not b.rpc("getrawmempool"), "Negative profile broadcast a transaction")
            row.update(target_units=1000000000, reference_units=500000000,
                       mempools_empty=True, total_generated_blocks=1)
    except Exception as error:
        failure = True
        report.cases.append({"id": "negative-profile-fatal", "status": "FAIL",
                             **report.diagnostic(error)})
    finally:
        finish_owned_nodes(nodes, report, metadata)
    return 1 if failure or any(c["status"] == "FAIL" for c in report.cases) else 0


if __name__ == "__main__":
    sys.exit(main())
