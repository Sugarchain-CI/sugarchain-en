// Copyright (c) 2026 The Sugarchain En developers
// Distributed under the MIT software license, see the accompanying file COPYING.

#include <util/threadplacement.h>

#ifdef WIN32
#include <bit>
#include <cstring>
#include <map>
#include <optional>
#include <set>
#include <utility>
#include <vector>

#include <windows.h>
#endif

#include <cstddef>
#include <thread>

#include <boost/test/unit_test.hpp>

BOOST_AUTO_TEST_SUITE(util_threadplacement_tests)

BOOST_AUTO_TEST_CASE(placement_calls_are_safe_everywhere)
{
    std::thread worker{[] {
        for (size_t slot{0}; slot < 40; ++slot) {
            const util::ScopedCacheGroup placement{slot, /*team_size=*/8};
        }
        util::PreferCacheGroup(0, 0);
        util::ResetThreadPlacement();
        util::ResetThreadPlacement();
    }};
    worker.join();
}

#ifdef WIN32
namespace {
using CacheId = std::pair<WORD, BYTE>;
using CoreId = std::pair<WORD, BYTE>;

struct Processor {
    CacheId cache;
    CoreId core;
};

/** CPU Sets selected for the calling thread, or nothing on Windows versions without them. */
std::optional<std::set<ULONG>> SelectedCpuSets()
{
    using GetFn = BOOL(WINAPI*)(HANDLE, PULONG, ULONG, PULONG);
    const auto get{std::bit_cast<GetFn>(GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "GetThreadSelectedCpuSets"))};
    if (!get) return std::nullopt;
    std::vector<ULONG> ids(4096);
    ULONG count{0};
    BOOST_REQUIRE(get(GetCurrentThread(), ids.data(), static_cast<ULONG>(ids.size()), &count));
    return std::set<ULONG>{ids.begin(), ids.begin() + count};
}

/** Processors that this process may use, by CPU Set id. */
std::map<ULONG, Processor> UsableProcessors()
{
    using QueryFn = BOOL(WINAPI*)(PSYSTEM_CPU_SET_INFORMATION, ULONG, PULONG, HANDLE, ULONG);
    const auto query{std::bit_cast<QueryFn>(GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "GetSystemCpuSetInformation"))};
    std::map<ULONG, Processor> result;
    if (!query) return result;
    DWORD_PTR allowed{0}, installed{0};
    BOOST_REQUIRE(GetProcessAffinityMask(GetCurrentProcess(), &allowed, &installed));
    ULONG size{0};
    query(nullptr, 0, &size, GetCurrentProcess(), 0);
    std::vector<unsigned char> buffer(size);
    BOOST_REQUIRE(query(reinterpret_cast<PSYSTEM_CPU_SET_INFORMATION>(buffer.data()), size, &size, GetCurrentProcess(), 0));
    for (size_t offset{0}; offset + sizeof(SYSTEM_CPU_SET_INFORMATION) <= buffer.size();) {
        SYSTEM_CPU_SET_INFORMATION entry;
        std::memcpy(&entry, buffer.data() + offset, sizeof(entry));
        BOOST_REQUIRE_GT(entry.Size, 0U);
        offset += entry.Size;
        const auto& cpu{entry.CpuSet};
        if (entry.Type != CpuSetInformation || (allowed && !((allowed >> cpu.LogicalProcessorIndex) & 1))) continue;
        result[cpu.Id] = {{cpu.Group, cpu.LastLevelCacheIndex}, {cpu.Group, cpu.CoreIndex}};
    }
    return result;
}
} // namespace

BOOST_AUTO_TEST_CASE(windows_slots_take_turns_between_caches)
{
    std::thread worker{[] {
        const auto before{SelectedCpuSets()};
        if (!before) return;
        BOOST_CHECK(before->empty());
        const auto processors{UsableProcessors()};
        std::map<CacheId, std::set<ULONG>> caches;
        std::map<CacheId, std::set<CoreId>> cores;
        for (const auto& [id, processor] : processors) {
            caches[processor.cache].insert(id);
            cores[processor.cache].insert(processor.core);
        }

        const bool placed{util::PreferCacheGroup(0, 1)};
        if (caches.size() < 2) BOOST_CHECK(!placed);
        if (!placed) {
            // Nothing to spread over, or cores of different kinds: the thread stays untouched.
            BOOST_CHECK(SelectedCpuSets()->empty());
            return;
        }

        std::set<CacheId> visited;
        std::vector<std::set<ULONG>> selections;
        for (size_t slot{0}; slot < 2 * caches.size(); ++slot) {
            BOOST_REQUIRE(util::PreferCacheGroup(slot, /*team_size=*/caches.size()));
            const auto selected{*SelectedCpuSets()};
            BOOST_REQUIRE(!selected.empty());
            const auto cache{processors.at(*selected.begin()).cache};
            std::set<CoreId> selected_cores;
            for (const ULONG id : selected) {
                BOOST_CHECK(processors.at(id).cache == cache);
                BOOST_CHECK(selected_cores.insert(processors.at(id).core).second); // One processor of each core.
            }
            BOOST_CHECK(selected_cores == cores.at(cache));
            if (slot < caches.size()) BOOST_CHECK(visited.insert(cache).second);
            selections.push_back(selected);

            // A team larger than the number of cores may share them.
            BOOST_REQUIRE(util::PreferCacheGroup(slot, /*team_size=*/processors.size() * 2));
            BOOST_CHECK(*SelectedCpuSets() == caches.at(cache));
        }
        BOOST_CHECK_EQUAL(visited.size(), caches.size());
        for (size_t slot{0}; slot < caches.size(); ++slot) {
            BOOST_CHECK(selections[slot] == selections[slot + caches.size()]);
        }

        util::ResetThreadPlacement();
        BOOST_CHECK(SelectedCpuSets()->empty());
        {
            const util::ScopedCacheGroup placement{1, 2};
            BOOST_CHECK(*SelectedCpuSets() == selections[1]);
            // Other threads are not affected.
            std::thread other{[] { BOOST_CHECK(SelectedCpuSets()->empty()); }};
            other.join();
        }
        BOOST_CHECK(SelectedCpuSets()->empty());
    }};
    worker.join();
}
#endif

BOOST_AUTO_TEST_SUITE_END()
