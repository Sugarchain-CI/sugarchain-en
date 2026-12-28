#!/usr/bin/env python3
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying file COPYING.
"""Test that the second pass of a low-work headers sync requests known messages ahead."""
import shutil

from test_framework.messages import CBlock, CBlockHeader, msg_headers
from test_framework.p2p import P2PInterface, p2p_lock
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal

BATCH = 2000
CHAIN_LENGTH = 11 * BATCH
# Reached within the tenth message. Every regtest block has two units of work.
FLOOR_HEIGHT = 9 * BATCH + 500
FIRST_PASS = [i * BATCH for i in range(10)]
MAX_REQUESTS = 8


class HeadersPeer(P2PInterface):
    """Records the heights after which headers are requested, and responds only when told to."""
    def __init__(self, headers):
        super().__init__()
        self.headers = headers
        self.heights = {header.hash_int: height for height, header in enumerate(headers, start=1)}
        self.requests = []

    def on_getheaders(self, message):
        self.requests.append(next((self.heights[have] for have in message.locator.vHave if have in self.heights), 0))

    def respond(self, start, count=BATCH):
        self.send_without_ping(msg_headers(self.headers[start:start + count]))


class HeadersRedownloadAheadTest(BitcoinTestFramework):
    def set_test_params(self):
        self.use_bitcoin_regtest = False
        self.setup_clean_chain = True
        self.num_nodes = 1
        self.work = f"-minimumchainwork={2 * FLOOR_HEIGHT:x}"
        self.extra_args = [[self.work, "-test=sharedibd"]]

    def make_headers(self):
        genesis_hash = self.nodes[0].getblockhash(0)
        genesis = self.nodes[0].getblockheader(genesis_hash)
        previous = int(genesis_hash, 16)
        headers = []
        for height in range(1, CHAIN_LENGTH + 1):
            header = CBlock()
            header.nVersion = 0x20000000
            header.nBits = int(genesis["bits"], 16)
            header.nTime = genesis["time"] + height
            header.hashPrevBlock = previous
            header.hashMerkleRoot = height
            header.solve()
            previous = header.hash_int
            headers.append(CBlockHeader(header))
        return headers

    def wait_for_requests(self, peer, expected):
        def received():
            with p2p_lock:
                return peer.requests == expected
        self.wait_until(received)

    def first_pass(self, headers):
        """Serve the first pass, in which every request waits for the previous response."""
        node = self.nodes[0]
        peer = node.add_p2p_connection(HeadersPeer(headers), supports_v2_p2p=False)
        for i, start in enumerate(FIRST_PASS):
            self.wait_for_requests(peer, FIRST_PASS[:i + 1])
            peer.respond(start)
        assert_equal(node.getblockchaininfo()["headers"], 0)
        return peer

    def run_test(self):
        node = self.nodes[0]
        headers = self.make_headers()

        self.log.info("The second pass keeps several requests on their way")
        peer = self.first_pass(headers)
        requests = FIRST_PASS + FIRST_PASS[:MAX_REQUESTS]
        self.wait_for_requests(peer, requests)
        peer.sync_with_ping()
        self.wait_for_requests(peer, requests)
        # Each response allows one more request, until the message that reached the minimum work.
        for start in FIRST_PASS:
            peer.respond(start)
            peer.sync_with_ping()
            following = start + MAX_REQUESTS * BATCH
            if following in FIRST_PASS:
                requests.append(following)
            elif start == FIRST_PASS[-1]:
                # Continue normally above the minimum work.
                requests.append(len(FIRST_PASS) * BATCH)
            self.wait_for_requests(peer, requests)
        assert_equal(node.getblockchaininfo()["headers"], len(FIRST_PASS) * BATCH)
        peer.respond(len(FIRST_PASS) * BATCH)
        # The node credits the headers to the peer shortly after storing them.
        self.wait_until(lambda: node.getpeerinfo()[0]["synced_headers"] == CHAIN_LENGTH)
        assert_equal(node.getblockchaininfo()["headers"], CHAIN_LENGTH)

        self.log.info("A different response ends the sync and the connection")
        self.stop_node(0)
        shutil.rmtree(node.chain_path)
        self.start_node(0)
        peer = self.first_pass(headers)
        self.wait_for_requests(peer, FIRST_PASS + FIRST_PASS[:MAX_REQUESTS])
        peer.respond(0)
        # The headers are valid, but the request after them does not continue from their end.
        peer.respond(BATCH, count=BATCH - 1)
        peer.wait_for_disconnect()
        assert_equal(node.getblockchaininfo()["headers"], 0)

        self.log.info("Without the initial sync policy, every request waits for the previous response")
        self.restart_node(0, extra_args=[self.work])
        peer = self.first_pass(headers)
        requests = list(FIRST_PASS)
        for start in FIRST_PASS + [len(FIRST_PASS) * BATCH]:
            requests.append(start)
            self.wait_for_requests(peer, requests)
            peer.sync_with_ping()
            self.wait_for_requests(peer, requests)
            peer.respond(start)
        self.wait_until(lambda: node.getblockchaininfo()["headers"] == CHAIN_LENGTH)


if __name__ == "__main__":
    HeadersRedownloadAheadTest(__file__).main()
