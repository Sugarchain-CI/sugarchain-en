#!/usr/bin/env python3
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying file COPYING.
"""Test that blocks are processed while the Yespower proofs of headers are being checked, offline.

Only localhost test peers connect. Real mainnet headers keep the workers busy for long enough.
"""
from io import BytesIO
from pathlib import Path

from test_framework.messages import CBlock, CBlockHeader, MAGIC_BYTES, msg_block, msg_headers
from test_framework.p2p import P2PInterface, p2p_lock
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal

BATCH = 2000


class RecordingPeer(P2PInterface):
    """Records what the node asks for."""
    def __init__(self):
        super().__init__()
        self.headers_after = set()
        self.blocks = set()

    def on_getheaders(self, message):
        self.headers_after.add(message.locator.vHave[0])

    def on_getdata(self, message):
        self.blocks.update(inv.hash for inv in message.inv)

    def was_asked_after(self, header):
        with p2p_lock:
            return header.hash_int in self.headers_after

    def was_asked_for(self, block):
        with p2p_lock:
            return block.hash_int in self.blocks


class BlocksDuringHeadersTest(BitcoinTestFramework):
    def set_test_params(self):
        self.chain = ""  # Mainnet
        MAGIC_BYTES[self.chain] = bytes.fromhex("9feb4b9d")
        self.setup_clean_chain = True
        self.num_nodes = 1
        self.supports_cli = False
        self.extra_args = [["-conf=sugarchain.conf", "-disablewallet=1", "-assumevalid=0", "-v2transport=0",
                            "-prune=550", "-debug=net", "-minimumchainwork=0"]]

    def log_position(self, text, start=0):
        """Wait for a text in the log and return its position."""
        def find():
            return self.nodes[0].debug_log_path.read_bytes().find(text.encode(), start)
        self.wait_until(lambda: find() >= 0)
        return find()

    def connect_peers(self):
        return [self.nodes[0].add_p2p_connection(RecordingPeer(), supports_v2_p2p=False) for _ in range(2)]

    def run_test(self):
        node = self.nodes[0]
        source = Path(self.config["environment"]["SRCDIR"])
        raw = (source / "src/test/data/sugarchain_headers.raw").read_bytes()
        headers = []
        for offset in range(0, len(raw), 80):
            header = CBlockHeader()
            header.deserialize(BytesIO(raw[offset:offset + 80]))
            headers.append(header)
        assert_equal(len(headers), 3 * BATCH)
        block = CBlock()
        block.deserialize(BytesIO(bytes.fromhex((source / "test/functional/data/sugarchain_block_1.hex").read_text())))
        assert_equal(block.hash_int, headers[0].hash_int)
        full_message = f"received: headers ({3 + BATCH * 81} bytes)"

        self.log.info("The next headers are requested before the proofs of a full message are checked")
        peer, other = self.connect_peers()
        peer.send_without_ping(msg_headers(headers[:BATCH]))
        self.wait_until(lambda: peer.was_asked_after(headers[BATCH - 1]))
        assert_equal(node.getblockchaininfo()["headers"], 0)
        self.wait_until(lambda: node.getblockchaininfo()["headers"] == BATCH)
        self.wait_until(lambda: peer.was_asked_for(block))

        self.log.info("A block that arrives after a full message is processed first")
        position = self.log_position(full_message) + len(full_message)
        for sender in (peer, other):
            sender.send_without_ping(msg_headers(headers[BATCH:2 * BATCH]))
        peer.send_without_ping(msg_block(block))
        self.wait_until(lambda: node.getblockchaininfo()["headers"] == 2 * BATCH)
        assert_equal(node.getblockcount(), 1)
        assert self.log_position(f"received block {block.hash_hex}", position) < self.log_position(full_message, position)
        # Both peers sent the same headers, so only one of them is asked for more.
        for sender in (peer, other):
            sender.sync_with_ping()
        assert_equal([p.was_asked_after(headers[2 * BATCH - 1]) for p in (peer, other)].count(True), 1)

        self.log.info("The node can stop during a check")
        peer.send_without_ping(msg_headers(headers[2 * BATCH:]))
        self.wait_until(lambda: peer.was_asked_after(headers[-1]))
        self.restart_node(0)
        assert_equal(node.getblockchaininfo()["headers"], 2 * BATCH)

        self.log.info("An invalid proof in a full message ends the connection")
        peer, other = self.connect_peers()
        invalid = CBlockHeader(headers[-1])
        invalid.nNonce ^= 1
        with node.assert_debug_log(["header with invalid proof of work"], timeout=60):
            peer.send_without_ping(msg_headers(headers[2 * BATCH:-1] + [invalid]))
            peer.wait_for_disconnect()
        assert_equal(node.getblockchaininfo()["headers"], 2 * BATCH)
        other.send_without_ping(msg_headers(headers[2 * BATCH:]))
        self.wait_until(lambda: node.getblockchaininfo()["headers"] == 3 * BATCH)


if __name__ == "__main__":
    BlocksDuringHeadersTest(__file__).main()
