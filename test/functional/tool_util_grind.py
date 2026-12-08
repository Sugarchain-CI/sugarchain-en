#!/usr/bin/env python3
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test that sugarchain-util grind satisfies YespowerSugar.

The header is ground for the default MAIN chain and submitted to an offline
MAIN node as an alternate block 1. The node accepts it only if its Yespower
hash meets the target; the block identifier remains SHA256d.
"""

import hashlib
import subprocess

from test_framework.messages import CBlockHeader, from_hex
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal

GENESIS_HASH = "7d5eaec2dbb75f99feadfa524c78b7cabc1d8c8204f79d4f3a83381b811b0adc"
GENESIS_TIME = 1565881200
INITIAL_BITS = 0x1f3fffff


class ToolUtilGrindTest(BitcoinTestFramework):
    def set_test_params(self):
        self.num_nodes = 1
        self.setup_clean_chain = True
        self.chain = ""
        # Prune to avoid the MAIN low disk space warning on small runners.
        self.extra_args = [["-prune=550"]]

    def skip_test_if_missing_module(self):
        self.skip_if_no_bitcoin_util()

    def grind(self, header):
        argv = self.get_binaries().util_argv() + ["grind", header.serialize().hex()]
        result = subprocess.run(argv, capture_output=True, text=True, check=True)
        return from_hex(CBlockHeader(), result.stdout.strip())

    def run_test(self):
        node = self.nodes[0]
        assert_equal(node.getbestblockhash(), GENESIS_HASH)

        header = CBlockHeader()
        header.nVersion = 0x20000000
        header.hashPrevBlock = int(GENESIS_HASH, 16)
        header.hashMerkleRoot = int.from_bytes(hashlib.sha256(b"sugarchain-util grind").digest(), "little")
        header.nTime = GENESIS_TIME + 1
        header.nBits = INITIAL_BITS
        header.nNonce = 0

        self.log.info("Grind a MAIN header with sugarchain-util")
        ground = self.grind(header)
        assert_equal(ground.nBits, INITIAL_BITS)
        assert_equal(ground.nTime, header.nTime)
        assert_equal(ground.hashMerkleRoot, header.hashMerkleRoot)

        self.log.info("The node accepts the ground header")
        assert_equal(node.submitheader(hexdata=ground.serialize().hex()), None)
        block_header = node.getblockheader(ground.hash_hex)
        assert_equal(block_header["height"], 1)
        assert_equal(block_header["nonce"], ground.nNonce)


if __name__ == '__main__':
    ToolUtilGrindTest(__file__).main()
