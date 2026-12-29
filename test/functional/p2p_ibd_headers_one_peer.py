#!/usr/bin/env python3
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying file COPYING.
"""Test that peers do not repeat the download of old headers during initial sync.

Above the minimum chain work, every peer announces new blocks while old headers are still missing.
One peer continues with the headers, and an announced block adds at most one more peer.
"""
import shutil

from test_framework.messages import CBlock, CBlockHeader, CInv, MSG_BLOCK, msg_headers, msg_inv
from test_framework.p2p import P2PInterface, p2p_lock
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal

BATCH = 2000
CHAIN_LENGTH = 5 * BATCH + 100


class HeadersPeer(P2PInterface):
    """Records the heights after which headers are requested, and responds only when told to."""
    def __init__(self, headers):
        super().__init__()
        self.headers = headers
        self.heights = {header.hash_int: height for height, header in enumerate(headers, start=1)}
        self.requests = []

    def on_getheaders(self, message):
        self.requests.append(next((self.heights[have] for have in message.locator.vHave if have in self.heights), 0))

    def respond(self, start):
        self.send_and_ping(msg_headers(self.headers[start:start + BATCH]))

    def announce(self, header):
        self.send_and_ping(msg_headers([header]))


class HeadersOnePeerTest(BitcoinTestFramework):
    def set_test_params(self):
        self.use_bitcoin_regtest = False
        self.setup_clean_chain = True
        self.num_nodes = 1
        # Every regtest block has two units of work, so the first message is enough.
        self.work = f"-minimumchainwork={2 * BATCH:x}"
        self.extra_args = [[self.work, "-test=sharedibd"]]

    def make_header(self, previous, height):
        header = CBlock()
        header.nVersion = 0x20000000
        header.nBits = int(self.genesis["bits"], 16)
        header.nTime = self.genesis["time"] + height
        header.hashPrevBlock = previous
        header.hashMerkleRoot = height
        header.solve()
        return CBlockHeader(header)

    def connect_peers(self, count):
        """Connect peers that all have a request for the first headers."""
        peers = []
        for i in range(count):
            peer = self.nodes[0].add_p2p_connection(HeadersPeer(self.headers), supports_v2_p2p=False)
            if i > 0:
                peer.send_without_ping(msg_inv([CInv(MSG_BLOCK, 1000 + i)]))
            self.check_requests(peer, [0])
            peers.append(peer)
        return peers

    def check_requests(self, peer, expected):
        def received():
            with p2p_lock:
                return peer.requests == expected
        self.wait_until(received)
        peer.sync_with_ping()
        assert received()

    def check_headers(self, height):
        assert_equal(self.nodes[0].getblockchaininfo()["headers"], height)

    def run_test(self):
        node = self.nodes[0]
        self.genesis = node.getblockheader(node.getblockhash(0))
        self.headers = []
        previous = int(self.genesis["hash"], 16)
        for height in range(1, CHAIN_LENGTH + 1):
            self.headers.append(self.make_header(previous, height))
            previous = self.headers[-1].hash_int
        # New blocks, which do not connect to the headers that the node has.
        new_blocks = [self.make_header(previous=100_000 + i, height=CHAIN_LENGTH + 10 + i) for i in range(3)]

        self.log.info("Only the first peer that sends the headers continues")
        first, second, third = self.connect_peers(3)
        first.respond(0)
        self.check_requests(first, [0, BATCH])
        second.respond(0)
        third.respond(0)
        self.check_requests(second, [0])
        self.check_requests(third, [0])

        self.log.info("An announced block adds one more peer, and the faster one continues")
        for peer in (first, second, third):
            peer.announce(new_blocks[0])
        self.check_requests(first, [0, BATCH])
        self.check_requests(second, [0, BATCH])
        self.check_requests(third, [0])
        second.respond(BATCH)
        self.check_requests(second, [0, BATCH, 2 * BATCH])
        first.respond(BATCH)
        self.check_requests(first, [0, BATCH])
        self.check_headers(2 * BATCH)

        self.log.info("Another peer takes over when the last one disconnects")
        second.peer_disconnect()
        second.wait_for_disconnect()
        third.announce(new_blocks[1])
        first.announce(new_blocks[1])
        self.check_requests(third, [0, 2 * BATCH])
        self.check_requests(first, [0, BATCH])
        for height in range(2 * BATCH, CHAIN_LENGTH, BATCH):
            third.respond(height)
        self.check_headers(CHAIN_LENGTH)
        self.check_requests(first, [0, BATCH])

        self.log.info("Without the initial sync policy, every peer continues")
        self.stop_node(0)
        shutil.rmtree(node.chain_path)
        self.start_node(0, extra_args=[self.work])
        peers = self.connect_peers(3)
        for peer in peers:
            peer.respond(0)
            self.check_requests(peer, [0, BATCH])


if __name__ == "__main__":
    HeadersOnePeerTest(__file__).main()
