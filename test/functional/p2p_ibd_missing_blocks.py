#!/usr/bin/env python3
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying file COPYING.
"""Test that blocks are requested again soon after their peer has left during initial sync."""
from test_framework.blocktools import create_block, create_coinbase
from test_framework.messages import CBlockHeader, msg_block, msg_headers
from test_framework.p2p import P2PInterface, p2p_lock
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal

# The number of blocks that a node requests from a new peer.
FIRST_REQUESTS = 16


class RecordingPeer(P2PInterface):
    """Records the heights of the requested blocks and delivers them only when told to."""
    def __init__(self, heights):
        super().__init__()
        self.heights = heights
        self.requests = []

    def on_getdata(self, message):
        self.requests += [self.heights[inv.hash] for inv in message.inv]


class MissingBlocksTest(BitcoinTestFramework):
    def set_test_params(self):
        self.setup_clean_chain = True
        self.num_nodes = 1
        self.extra_args = [["-maxibdblocksinflight=64"]]

    def wait_for_requests(self, peer, count):
        def received():
            with p2p_lock:
                return len(peer.requests) >= count
        self.wait_until(received)
        peer.sync_with_ping()

    def run_test(self):
        node = self.nodes[0]
        tip = int(node.getbestblockhash(), 16)
        time = node.getblockheader(node.getbestblockhash())["time"]
        blocks = [None]  # Index by height.
        for height in range(1, 401):
            blocks.append(create_block(tip, create_coinbase(height), time + height))
            blocks[-1].solve()
            tip = blocks[-1].hash_int
        heights = {block.hash_int: height for height, block in enumerate(blocks) if block}

        self.log.info("Every peer gets the blocks after those of the previous one")
        peers = []
        for i in range(3):
            peer = node.add_outbound_p2p_connection(RecordingPeer(heights), p2p_idx=i, connection_type="outbound-full-relay")
            peer.send_and_ping(msg_headers([CBlockHeader(block) for block in blocks[1:]]))
            self.wait_for_requests(peer, FIRST_REQUESTS)
            assert_equal(peer.requests, list(range(i * FIRST_REQUESTS + 1, (i + 1) * FIRST_REQUESTS + 1)))
            peers.append(peer)

        self.log.info("The blocks of a peer that has left come before all blocks that were never requested")
        peers[1].peer_disconnect()
        peers[1].wait_for_disconnect()
        for height in peers[2].requests[:FIRST_REQUESTS]:
            peers[2].send_without_ping(msg_block(blocks[height]))
        self.wait_for_requests(peers[2], FIRST_REQUESTS + 1)
        requests = peers[2].requests[FIRST_REQUESTS:]
        expected = peers[1].requests + list(range(3 * FIRST_REQUESTS + 1, 401))
        assert_equal(requests, expected[:len(requests)])

        self.log.info("The remaining blocks are requested once and in order")
        def deliver(peer, done):
            with p2p_lock:
                wanted = peer.requests[done:]
            for height in wanted:
                peer.send_without_ping(msg_block(blocks[height]))
            peer.sync_with_ping()
            return done + len(wanted)
        done = {peers[0]: 0, peers[2]: FIRST_REQUESTS}
        def finished():
            for peer in done:
                done[peer] = deliver(peer, done[peer])
            return node.getblockcount() == 400
        self.wait_until(finished)
        requested = peers[0].requests + peers[2].requests
        assert_equal(sorted(requested), list(range(1, 401)))
        for peer in done:
            assert_equal(peer.requests[FIRST_REQUESTS:], sorted(peer.requests[FIRST_REQUESTS:]))


if __name__ == "__main__":
    MissingBlocksTest(__file__).main()
