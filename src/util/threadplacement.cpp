// Copyright (c) 2026 The Sugarchain En developers
// Distributed under the MIT software license, see the accompanying file COPYING.

#include <util/threadplacement.h>

#ifdef WIN32
#include <bit>
#include <cstring>
#include <map>
#include <optional>
#include <utility>
#include <vector>

#include <windows.h>

namespace {
/** CPU Set ids of the processors that share a last-level cache. */
struct CacheGroup {
    std::vector<ULONG> cores;      //!< One logical processor of each core.
    std::vector<ULONG> processors; //!< All logical processors.
};

struct CacheGroups {
    using SelectFn = BOOL(WINAPI*)(HANDLE, const ULONG*, ULONG);
    SelectFn select{nullptr};
    std::vector<CacheGroup> groups;
};

CacheGroups FindCacheGroups()
{
    // Resolve these optional APIs at runtime so older Windows versions still load.
    using QueryFn = BOOL(WINAPI*)(PSYSTEM_CPU_SET_INFORMATION, ULONG, PULONG, HANDLE, ULONG);
    const HMODULE kernel{::GetModuleHandleW(L"kernel32.dll")};
    const auto query{std::bit_cast<QueryFn>(::GetProcAddress(kernel, "GetSystemCpuSetInformation"))};
    const auto select{std::bit_cast<CacheGroups::SelectFn>(::GetProcAddress(kernel, "SetThreadSelectedCpuSets"))};
    if (!query || !select) return {};

    ULONG size{0};
    query(nullptr, 0, &size, ::GetCurrentProcess(), 0);
    std::vector<unsigned char> buffer(size);
    if (!query(reinterpret_cast<PSYSTEM_CPU_SET_INFORMATION>(buffer.data()), size, &size, ::GetCurrentProcess(), 0)) return {};

    // Only count processors that the process may use. The mask is zero for a
    // process that spans several processor groups.
    DWORD_PTR allowed{0}, installed{0};
    if (!::GetProcessAffinityMask(::GetCurrentProcess(), &allowed, &installed)) allowed = 0;

    struct Cache {
        std::map<BYTE, ULONG> cores;
        std::vector<ULONG> processors;
    };
    std::map<std::pair<WORD, BYTE>, Cache> caches;
    std::optional<BYTE> performance_class;
    for (size_t offset{0}; offset + sizeof(SYSTEM_CPU_SET_INFORMATION) <= buffer.size();) {
        // Entries may grow in later Windows versions, so step by their own size.
        SYSTEM_CPU_SET_INFORMATION entry;
        std::memcpy(&entry, buffer.data() + offset, sizeof(entry));
        if (entry.Size < sizeof(entry)) break;
        offset += entry.Size;
        if (entry.Type != CpuSetInformation) continue;
        const auto& cpu{entry.CpuSet};
        if (allowed && !((allowed >> cpu.LogicalProcessorIndex) & 1)) continue;
        // Windows already chooses between fast and efficient cores.
        if (performance_class.value_or(cpu.EfficiencyClass) != cpu.EfficiencyClass) return {};
        performance_class = cpu.EfficiencyClass;
        auto& cache{caches[{cpu.Group, cpu.LastLevelCacheIndex}]};
        cache.cores.try_emplace(cpu.CoreIndex, cpu.Id); // Keeps the first processor of the core.
        cache.processors.push_back(cpu.Id);
    }
    if (caches.size() < 2) return {};

    CacheGroups result{.select = select, .groups = {}};
    for (auto& [_, cache] : caches) {
        auto& group{result.groups.emplace_back()};
        for (const auto& [_, id] : cache.cores) group.cores.push_back(id);
        group.processors = std::move(cache.processors);
    }
    return result;
}

const CacheGroups& GetCacheGroups()
{
    static const CacheGroups groups{FindCacheGroups()};
    return groups;
}
} // namespace

bool util::PreferCacheGroup(size_t slot, size_t team_size)
{
    const auto& [select, groups]{GetCacheGroups()};
    if (groups.empty()) return false;
    const auto& group{groups[slot % groups.size()]};
    const size_t sharing{(team_size + groups.size() - 1) / groups.size()};
    const auto& ids{sharing <= group.cores.size() ? group.cores : group.processors};
    return select(::GetCurrentThread(), ids.data(), static_cast<ULONG>(ids.size())) != FALSE;
}

void util::ResetThreadPlacement()
{
    if (const auto select{GetCacheGroups().select}) select(::GetCurrentThread(), nullptr, 0);
}

#else

bool util::PreferCacheGroup(size_t, size_t) { return false; }
void util::ResetThreadPlacement() {}

#endif
