// Copyright (c) 2026 The Sugarchain En developers
// Distributed under the MIT software license, see the accompanying file COPYING.

#ifndef BITCOIN_UTIL_THREADPLACEMENT_H
#define BITCOIN_UTIL_THREADPLACEMENT_H

#include <cstddef>

namespace util {

/**
 * Make the calling thread prefer the processors of one last-level cache.
 *
 * Threads that each work through several megabytes of private memory slow each
 * other down when they share a cache. Windows favors the fastest cores, which
 * usually belong to a single cache, and leaves the other caches idle.
 *
 * Of a team of threads, those with consecutive slots take turns between the
 * caches. Each is offered one logical processor of every core, or all of them
 * if the team has more threads than cores.
 *
 * This is a preference, not an affinity: Windows may still use other
 * processors, and a process affinity mask takes precedence.
 *
 * @returns false without any effect on other systems, with a single last-level
 *          cache, or with cores of different performance classes.
 */
bool PreferCacheGroup(size_t slot, size_t team_size);

/** Let the system place the calling thread again. */
void ResetThreadPlacement();

/** Prefers a cache group for the calling thread during the lifetime of this object. */
class ScopedCacheGroup
{
    const bool m_placed;

public:
    ScopedCacheGroup(size_t slot, size_t team_size) : m_placed{PreferCacheGroup(slot, team_size)} {}
    ~ScopedCacheGroup()
    {
        if (m_placed) ResetThreadPlacement();
    }
    ScopedCacheGroup(const ScopedCacheGroup&) = delete;
    ScopedCacheGroup& operator=(const ScopedCacheGroup&) = delete;
};

} // namespace util

#endif // BITCOIN_UTIL_THREADPLACEMENT_H
