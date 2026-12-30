#!/usr/bin/env python3
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying file COPYING.
"""Test that a low-work headers sync keeps its progress.

On Mainnet this sync takes hours, while a new block is announced every few seconds.
A getheaders that does not come from the sync brings headers that do not continue it,
and the node then drops the sync and starts again. Check that the node
- sends no such getheaders when the peer announces a block,
- sends no such getheaders when the peer could become the only sync peer, and
- does not evict an outbound peer that keeps answering, but does evict a silent one.
"""
import time

from test_framework.messages import (
    CBlock,
    CBlockHeader,
    CInv,
    MSG_BLOCK,
    msg_headers,
    msg_inv,
)
from test_framework.p2p import (
    P2PInterface,
    p2p_lock,
)
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal

MAX_HEADERS_RESULTS = 2000
# The regtest value. During REDOWNLOAD, the node holds back this many headers.
REDOWNLOAD_BUFFER_SIZE = 7017
CHAIN_SYNC_TIMEOUT = 20 * 60

UNKNOWN_BLOCK = 0x1234


class LowWorkHeadersSyncTest(BitcoinTestFramework):
    def set_test_params(self):
        self.setup_clean_chain = True
        # Every test needs a node without headers.
        self.num_nodes = 3
        # A regtest block has a work of 2, so the node needs more than 10000 headers.
        self.extra_args = [["-minimumchainwork=0x5000", "-checkblockindex=0"]] * self.num_nodes

    def setup_network(self):
        self.setup_nodes()

    def build_headers(self, count):
        genesis = self.nodes[0].getblockheader(self.nodes[0].getblockhash(0))
        self.hashes = [int(genesis["hash"], 16)]  # Indexed by height.
        self.headers = []
        for height in range(1, count + 1):
            block = CBlock()
            block.nVersion = 4
            block.nBits = int(genesis["bits"], 16)
            block.nTime = genesis["time"] + height
            block.hashPrevBlock = self.hashes[-1]
            block.hashMerkleRoot = height
            block.solve()
            self.hashes.append(block.hash_int)
            self.headers.append(CBlockHeader(block))

    def send_batch(self, peer, height):
        """Wait until the node asks for the headers after this height, and send them."""
        peer.wait_for_getheaders(block_hash=self.hashes[height])
        peer.send_and_ping(msg_headers(self.headers[height:height + MAX_HEADERS_RESULTS]))

    def start_redownload(self, node, peer):
        """Complete PRESYNC, then continue REDOWNLOAD until the node accepts headers."""
        for height in range(0, len(self.headers), MAX_HEADERS_RESULTS):
            self.send_batch(peer, height)
        assert_equal(node.getblockchaininfo()["headers"], 0)
        for height in range(0, 8000, MAX_HEADERS_RESULTS):
            self.send_batch(peer, height)
        assert_equal(node.getblockchaininfo()["headers"], 8000 - REDOWNLOAD_BUFFER_SIZE)
        # The node has already sent its request for the next headers.
        peer.wait_for_getheaders(block_hash=self.hashes[8000])

    def finish_redownload(self, node, peer):
        with p2p_lock:
            assert "getheaders" not in peer.last_message
        with node.assert_debug_log(["Initial headers sync complete"], unexpected_msgs=["Initial headers sync aborted"]):
            peer.send_and_ping(msg_headers(self.headers[8000:10000]))
            self.send_batch(peer, 10000)
        assert_equal(node.getblockchaininfo()["headers"], len(self.headers))

    def test_block_announcement(self, node):
        self.log.info("A block announcement does not disturb the sync")
        peer = node.add_p2p_connection(P2PInterface())
        self.start_redownload(node, peer)
        peer.send_and_ping(msg_inv([CInv(MSG_BLOCK, UNKNOWN_BLOCK)]))
        self.finish_redownload(node, peer)

    def test_lost_sync_peer(self, node):
        self.log.info("Losing the initial sync peer does not disturb the sync with another peer")
        silent_peer = node.add_p2p_connection(P2PInterface())
        silent_peer.wait_for_getheaders(block_hash=self.hashes[0])
        peer = node.add_p2p_connection(P2PInterface())
        # The announcement makes the node start a sync with this peer, too.
        peer.send_and_ping(msg_inv([CInv(MSG_BLOCK, UNKNOWN_BLOCK)]))
        self.start_redownload(node, peer)
        with node.assert_debug_log(["Cleared nodestate for peer=0"], timeout=10):
            silent_peer.peer_disconnect()
            silent_peer.wait_for_disconnect()
        peer.sync_with_ping()
        self.finish_redownload(node, peer)

    def test_outbound_eviction(self, node):
        self.log.info("An outbound peer that keeps answering is not evicted")
        node.setmocktime(int(time.time()))
        peer = node.add_outbound_p2p_connection(P2PInterface(), p2p_idx=0, connection_type="outbound-full-relay")
        for height in (0, 2000, 4000):
            self.send_batch(peer, height)
            node.bumpmocktime(CHAIN_SYNC_TIMEOUT - 1)
            peer.sync_with_ping()
        assert_equal(node.getpeerinfo()[0]["presynced_headers"], 6000)

        self.log.info("An outbound peer that stops answering is evicted")
        # The node asks one last time before it disconnects the peer.
        node.bumpmocktime(CHAIN_SYNC_TIMEOUT + 1)
        peer.sync_with_ping()
        with node.assert_debug_log(["Outbound peer has old chain"]):
            node.bumpmocktime(CHAIN_SYNC_TIMEOUT + 1)
            peer.wait_for_disconnect()

    def run_test(self):
        self.build_headers(12000)
        self.test_block_announcement(self.nodes[0])
        self.test_lost_sync_peer(self.nodes[1])
        self.test_outbound_eviction(self.nodes[2])


if __name__ == '__main__':
    LowWorkHeadersSyncTest(__file__).main()
