#!/usr/bin/env python3
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying file COPYING.
"""Test how many peers repeat the headers of the first, low-work headers sync."""
import time

from test_framework.messages import CBlock, CBlockHeader, CInv, MSG_BLOCK, msg_headers, msg_inv
from test_framework.p2p import P2PInterface, p2p_lock
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal

BATCH = 2000
# Reached within the third message. Every regtest block has two units of work.
FLOOR_HEIGHT = 2 * BATCH + 500
FIRST_PASS = [0, BATCH, 2 * BATCH]
# Reached within the sixth message. The second pass stores headers before it has received all of them.
HIGH_FLOOR_HEIGHT = 5 * BATCH + 500
CHAIN_LENGTH = 7 * BATCH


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

    def announce(self, block):
        self.send_and_ping(msg_inv([CInv(MSG_BLOCK, block)]))


class HeadersSyncPeersTest(BitcoinTestFramework):
    def set_test_params(self):
        self.use_bitcoin_regtest = False
        self.setup_clean_chain = True
        self.num_nodes = 2
        self.work = f"-minimumchainwork={2 * FLOOR_HEIGHT:x}"
        self.extra_args = [[self.work, "-test=sharedibd"], [f"-minimumchainwork={2 * HIGH_FLOOR_HEIGHT:x}", "-test=sharedibd"]]

    def setup_network(self):
        self.setup_nodes()

    def make_headers(self):
        genesis = self.nodes[0].getblockheader(self.nodes[0].getblockhash(0))
        previous = int(genesis["hash"], 16)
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

    def add_peer(self, node=0):
        return self.nodes[node].add_p2p_connection(HeadersPeer(self.headers), supports_v2_p2p=False)

    def check_requests(self, peer, expected):
        def received():
            with p2p_lock:
                return peer.requests == expected
        self.wait_until(received)
        peer.sync_with_ping()
        assert received()

    def start_syncs(self, count):
        """Start the headers sync with several peers. All of them have sent one message."""
        peers = []
        for i in range(count):
            peers.append(self.add_peer())
            if i > 0:
                peers[i].announce(block=1000 + i)  # An unknown block adds one peer to the sync.
            self.check_requests(peers[i], [0])
            peers[i].respond(0)
            self.check_requests(peers[i], FIRST_PASS[:2])
        return peers

    def run_test(self):
        node = self.nodes[0]
        self.headers = self.make_headers()
        now = int(time.time())
        node.setmocktime(now)

        self.log.info("Three peers are enough while they send headers without a break")
        first, second, third = self.start_syncs(3)
        fourth = self.add_peer()
        fourth.announce(block=2000)
        self.check_requests(fourth, [])
        node.setmocktime(now + 2)
        fourth.announce(block=2001)
        self.check_requests(fourth, [0])

        self.log.info("The other syncs end when the first one has completed")
        for start in FIRST_PASS[1:]:
            first.respond(start)
        self.check_requests(first, 2 * FIRST_PASS)
        for start in FIRST_PASS:
            first.respond(start)
        after = len(FIRST_PASS) * BATCH
        assert_equal(node.getblockchaininfo()["headers"], after)
        self.check_requests(first, 2 * FIRST_PASS + [after])
        second.respond(BATCH)
        self.check_requests(second, FIRST_PASS[:2] + [after])
        assert_equal([peer["presynced_headers"] for peer in node.getpeerinfo()], [-1, -1, BATCH, -1])

        self.log.info("Blocks can be requested from such a peer soon")
        second.respond(after)
        assert_equal(node.getblockchaininfo()["headers"], after + BATCH)
        assert_equal(node.getpeerinfo()[1]["synced_headers"], after + BATCH)
        self.wait_until(lambda: len(node.getpeerinfo()[1]["inflight"]) > 0)

        self.log.info("A peer that only sent known headers with little work is asked again")
        node = self.nodes[1]
        node.setmocktime(now)
        first_pass = list(range(0, HIGH_FLOOR_HEIGHT, BATCH))
        first = self.add_peer(node=1)
        for start in first_pass:
            self.wait_until(lambda: first.requests and first.requests[-1] == start)
            first.respond(start)
        self.check_requests(first, 2 * first_pass)
        for start in first_pass[:-1]:
            first.respond(start)
        assert BATCH < node.getblockchaininfo()["headers"] < 2 * BATCH
        second = self.add_peer(node=1)
        second.announce(block=2500)
        self.check_requests(second, [BATCH])
        first.respond(first_pass[-1])
        after = len(first_pass) * BATCH
        assert_equal(node.getblockchaininfo()["headers"], after)
        second.respond(BATCH)
        self.check_requests(second, [BATCH])
        assert_equal(node.getpeerinfo()[1]["synced_headers"], 2 * BATCH)
        assert_equal(node.getpeerinfo()[1]["inflight"], [])
        second.announce(block=2501)
        self.check_requests(second, [BATCH, after])
        second.respond(after)
        self.wait_until(lambda: len(node.getpeerinfo()[1]["inflight"]) > 0)

        self.log.info("Without the initial sync policy, every announced block adds a peer")
        node = self.nodes[0]
        self.restart_node(0, extra_args=[self.work.replace(f"{2 * FLOOR_HEIGHT:x}", f"{4 * CHAIN_LENGTH:x}")])
        node.setmocktime(now)
        peers = [self.add_peer() for _ in range(4)]
        for i, peer in enumerate(peers):
            peer.announce(block=3000 + i)
        for peer in peers:
            self.wait_until(lambda: len(peer.requests) == 1)


if __name__ == "__main__":
    HeadersSyncPeersTest(__file__).main()
