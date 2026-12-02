#!/usr/bin/env python3
# Copyright (c) 2017-present The Bitcoin Core developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test loadblock option

Test the option to start a node with the option loadblock which loads
a serialized blockchain from a file (usually called bootstrap.dat).
To generate that file this test uses the helper scripts available
in contrib/linearize.
"""

import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import urllib

from test_framework.blocktools import COINBASE_MATURITY
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal


class LoadblockTest(BitcoinTestFramework):
    def set_test_params(self):
        self.setup_clean_chain = True
        self.num_nodes = 2
        self.supports_cli = False

    def test_linearize_data_short_reads(self, linearize_data_file):
        """Run the real scanner on bounded EOF, resynchronization and truncation cases."""
        netmagic = bytes.fromhex("fabfb5da")

        def block(version, payload):
            header = struct.pack("<I", version) + bytes(76)
            block_hash = hashlib.sha256(hashlib.sha256(header).digest()).digest()[::-1].hex()
            return netmagic + struct.pack("<I", len(header) + len(payload)) + header + payload, block_hash

        first, first_hash = block(1, b"first block payload")
        second, second_hash = block(2, b"second block payload")
        cases = []
        for tail_size in range(8):
            tail = bytes(64) + b"\x42" * tail_size
            cases.append((f"tail-{tail_size}-next-file", [first + tail, second], 1024, None))
            cases.append((f"tail-{tail_size}-missing-block", [first + tail], 1024, "Premature end of block data"))
            cases.append((f"resync-{tail_size}", [b"\x42" * tail_size + first + second], 1024, None))
        for cache_size in (0, 1024):
            cases.append((f"out-of-order-{cache_size}", [second + bytes(64), first], cache_size, None))
            cases.append((f"truncated-cached-body-{cache_size}", [second[:-1], first], cache_size, "Truncated block data"))
        cases.extend([
            ("empty-file-next", [b"", first + second], 1024, None),
            ("empty-file-missing", [b""], 1024, "Premature end of block data"),
            ("truncated-block-header", [first + second[:8 + 79]], 1024, "Truncated block data"),
            ("truncated-block-body", [first + second[:-1]], 1024, "Truncated block data"),
            ("invalid-block-size", [netmagic + struct.pack("<I", 79)], 1024, "Invalid block size"),
        ])
        with tempfile.TemporaryDirectory(dir=self.options.tmpdir, prefix="linearize-short-read-") as tmpdir:
            for name, inputs, cache_size, error in cases:
                case_dir = Path(tmpdir) / name
                case_dir.mkdir()
                for index, data in enumerate(inputs):
                    (case_dir / f"blk{index:05}.dat").write_bytes(data)
                hashes = case_dir / "hashlist.txt"
                hashes.write_text(f"{first_hash}\n{second_hash}\n", encoding="utf8")
                output = case_dir / "bootstrap.dat"
                config = case_dir / "linearize.cfg"
                config.write_text(
                    f"input={case_dir}\noutput_file={output}\nhashlist={hashes}\n"
                    f"genesis={first_hash}\nnetmagic={netmagic.hex()}\nout_of_order_cache_sz={cache_size}\n",
                    encoding="utf8",
                )
                try:
                    result = subprocess.run(
                        [sys.executable, linearize_data_file, config],
                        capture_output=True, text=True, timeout=10 * self.options.timeout_factor,
                    )
                except subprocess.TimeoutExpired as e:
                    raise AssertionError(f"Linearization did not terminate for {name}") from e
                if error is None:
                    assert_equal(result.returncode, 0)
                    assert_equal(output.read_bytes(), first + second)
                else:
                    assert result.returncode != 0, f"Incomplete input reported success for {name}"
                    assert error in result.stderr, f"Unexpected error for {name}: {result.stderr}"

    def run_test(self):
        base_dir = self.config["environment"]["SRCDIR"]
        linearize_dir = Path(base_dir) / "contrib" / "linearize"
        linearize_data_file = linearize_dir / "linearize-data.py"
        self.log.info("Check bounded linearization EOF and truncation cases")
        self.test_linearize_data_short_reads(linearize_data_file)

        self.nodes[1].setnetworkactive(state=False)
        self.generate(self.nodes[0], COINBASE_MATURITY, sync_fun=self.no_op)

        # Parsing the url of our node to get settings for config file
        data_dir = self.nodes[0].datadir_path
        node_url = urllib.parse.urlparse(self.nodes[0].url)
        cfg_file = data_dir / "linearize.cfg"
        bootstrap_file = Path(self.options.tmpdir) / "bootstrap.dat"
        genesis_block = self.nodes[0].getblockhash(0)
        blocks_dir = self.nodes[0].blocks_path
        hash_list = tempfile.NamedTemporaryFile(dir=data_dir,
                                                mode='w',
                                                delete=False,
        )

        self.log.info("Create linearization config file")
        with open(cfg_file, "a") as cfg:
            cfg.write(f"datadir={data_dir}\n")
            cfg.write(f"rpcuser={node_url.username}\n")
            cfg.write(f"rpcpassword={node_url.password}\n")
            cfg.write(f"port={node_url.port}\n")
            cfg.write(f"host={node_url.hostname}\n")
            cfg.write(f"output_file={bootstrap_file}\n")
            cfg.write("max_height=100\n")
            cfg.write("netmagic=fabfb5da\n")
            cfg.write(f"input={blocks_dir}\n")
            cfg.write(f"genesis={genesis_block}\n")
            cfg.write(f"hashlist={hash_list.name}\n")

        self.log.info("Run linearization of block hashes")
        linearize_hashes_file = linearize_dir / "linearize-hashes.py"
        subprocess.run([sys.executable, linearize_hashes_file, cfg_file],
                       stdout=hash_list,
                       check=True)

        self.log.info("Run linearization of block data")
        subprocess.run([sys.executable, linearize_data_file, cfg_file],
                       check=True, timeout=60 * self.options.timeout_factor)

        self.log.info("Restart second, unsynced node with bootstrap file")
        self.restart_node(1, extra_args=[f"-loadblock={bootstrap_file}"])
        assert_equal(self.nodes[1].getblockcount(), 100)  # start_node is blocking on all block files being imported

        assert_equal(self.nodes[1].getblockchaininfo()['blocks'], 100)
        assert_equal(self.nodes[0].getbestblockhash(), self.nodes[1].getbestblockhash())


if __name__ == '__main__':
    LoadblockTest(__file__).main()
