// Copyright (c) 2026 The Sugarchain En developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or https://opensource.org/license/mit/.

#include <node/ibd_download.h>

#include <boost/test/unit_test.hpp>

#include <algorithm>
#include <chrono>
#include <deque>
#include <iterator>
#include <utility>

using namespace std::chrono_literals;

BOOST_AUTO_TEST_SUITE(ibd_download_tests)

/** Download for one minute from a peer that reads one block after the other.
 *  @return the final request limit and the longest wait for a block in the second half */
static std::pair<int, std::chrono::microseconds> SimulateIBDDelivery(std::chrono::microseconds service, std::chrono::microseconds latency, int maximum)
{
    constexpr int minimum{4};
    node::IBDBlockDelivery delivery{/*initial=*/16};
    std::deque<std::pair<std::chrono::microseconds, std::chrono::microseconds>> queue; // Request and arrival times.
    std::chrono::microseconds now{0}, peer_free{0}, longest_wait{0};
    while (now < 60s) {
        const int limit{delivery.Limit(minimum, maximum)};
        if (std::ssize(queue) <= limit * 3 / 4) {
            while (std::ssize(queue) < limit) {
                peer_free = std::max(peer_free, now + latency / 2) + service;
                queue.emplace_back(now, peer_free + latency / 2);
            }
        }
        const auto [requested, arrival]{queue.front()};
        now = arrival;
        delivery.Received(now - requested, std::ssize(queue), minimum, maximum);
        queue.pop_front();
        if (now > 30s) longest_wait = std::max(longest_wait, now - requested);
    }
    return {delivery.Limit(minimum, maximum), longest_wait};
}

BOOST_AUTO_TEST_CASE(ibd_delivery_limit_follows_the_speed_of_the_peer)
{
    // Fast peers get the maximum, also when they are far away.
    BOOST_CHECK_EQUAL(SimulateIBDDelivery(/*service=*/100us, /*latency=*/40ms, /*maximum=*/2048).first, 2048);
    BOOST_CHECK_EQUAL(SimulateIBDDelivery(/*service=*/100us, /*latency=*/300ms, /*maximum=*/2048).first, 2048);
    BOOST_CHECK_EQUAL(SimulateIBDDelivery(/*service=*/100us, /*latency=*/40ms, /*maximum=*/64).first, 64);
    {
        // 300 ms of travel need 43 requests to keep a peer busy that delivers a block every 7 ms.
        const auto [limit, longest_wait]{SimulateIBDDelivery(/*service=*/7ms, /*latency=*/300ms, /*maximum=*/512)};
        BOOST_CHECK_GE(limit, 43);
        BOOST_CHECK_LE(limit, 256);
        BOOST_CHECK(longest_wait < 2s);
    }
    {
        // The initial 16 requests would take this peer 4.7 seconds.
        const auto [limit, longest_wait]{SimulateIBDDelivery(/*service=*/250ms, /*latency=*/700ms, /*maximum=*/512)};
        BOOST_CHECK_LT(limit, 10);
        BOOST_CHECK(longest_wait < 3s);
    }
}

BOOST_AUTO_TEST_CASE(ibd_delivery_limit_is_bounded)
{
    node::IBDBlockDelivery delivery{/*initial=*/16};
    BOOST_CHECK_EQUAL(delivery.Limit(4, 512), 16);
    BOOST_CHECK_EQUAL(delivery.Limit(4, 8), 8);
    // Prompt answers to a few requests do not raise the limit.
    for (int i{0}; i < 1000; ++i) delivery.Received(100ms, /*outstanding=*/8, 4, 512);
    BOOST_CHECK_EQUAL(delivery.Limit(4, 512), 16);
    for (int i{0}; i < 10'000; ++i) delivery.Received(100ms, /*outstanding=*/512, 4, 512);
    BOOST_CHECK_EQUAL(delivery.Limit(4, 512), 512);
    // Every late block takes away one request at most, also after a very long wait.
    delivery.Received(std::chrono::microseconds::max(), /*outstanding=*/512, 4, 512);
    BOOST_CHECK_EQUAL(delivery.Limit(4, 512), 511);
    for (int i{0}; i < 1000; ++i) delivery.Received(10s, /*outstanding=*/1, 4, 512);
    BOOST_CHECK_EQUAL(delivery.Limit(4, 512), 4);
    delivery.Received(0us, /*outstanding=*/4, 4, 512);
    BOOST_CHECK_EQUAL(delivery.Limit(4, 512), 4);
    // A clock that was set back must not become the shortest wait.
    node::IBDBlockDelivery set_back{/*initial=*/16};
    set_back.Received(-1h, /*outstanding=*/16, 4, 512);
    for (int i{0}; i < 10'000; ++i) set_back.Received(300ms, /*outstanding=*/512, 4, 512);
    BOOST_CHECK_EQUAL(set_back.Limit(4, 512), 512);
}

BOOST_AUTO_TEST_SUITE_END()
