// Copyright (c) 2026 The Sugarchain Komorebi developers
// Distributed under the MIT software license, see the accompanying file COPYING.

#ifndef BITCOIN_NODE_IBD_DOWNLOAD_H
#define BITCOIN_NODE_IBD_DOWNLOAD_H

#include <algorithm>
#include <cassert>
#include <chrono>
#include <cstdint>

namespace node {
/** How long a requested block should wait at a peer behind the peer's earlier requests. This keeps
 *  the peer busy during short interruptions. See doc/ibd-download-window.md for the comparisons. */
static constexpr std::chrono::seconds IBD_QUEUE_TIME_TARGET{1};

/**
 * Number of blocks to request from one peer at a time during initial sync.
 *
 * The time between the request and the arrival of a block shows whether the peer keeps up. The
 * number grows while blocks arrive promptly, and shrinks while they wait too long behind earlier
 * requests. A fast or distant peer gets enough requests to stay busy. A slow peer gets few, because
 * the download window cannot move past a block that is still missing.
 *
 * This is only a scheduling hint. It never changes validation, the window or disconnections.
 */
class IBDBlockDelivery
{
    double m_limit;
    std::chrono::microseconds m_shortest_wait{std::chrono::microseconds::max()};

public:
    explicit IBDBlockDelivery(int initial) : m_limit{static_cast<double>(initial)} {}

    /** @param[in] waited       time since this block was requested
     *  @param[in] outstanding  requested blocks of this peer, including this one */
    void Received(std::chrono::microseconds waited, int64_t outstanding, int minimum, int maximum)
    {
        assert(minimum > 0 && maximum >= minimum);
        if (waited.count() < 0) return; // The clock was set back.
        m_shortest_wait = std::min(m_shortest_wait, waited);
        const double queued{std::chrono::duration<double>{waited - m_shortest_wait} / IBD_QUEUE_TIME_TARGET};
        // Prompt answers to a short queue do not show that the peer could handle a longer one.
        if (queued < 1 && outstanding <= m_limit / 2) return;
        // Up to a quarter more per round trip. Late blocks reduce the number faster the longer they wait.
        m_limit += std::max(-1.0, (1 - queued) / 4);
        m_limit = std::clamp<double>(m_limit, minimum, maximum);
    }

    int Limit(int minimum, int maximum) const { return std::clamp(static_cast<int>(m_limit), minimum, maximum); }
};
} // namespace node

#endif // BITCOIN_NODE_IBD_DOWNLOAD_H
