// Copyright (c) 2011-present The Bitcoin Core developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <node/blockstorage.h>

#include <arith_uint256.h>
#include <chain.h>
#include <consensus/params.h>
#include <crypto/hex_base.h>
#include <dbwrapper.h>
#include <flatfile.h>
#include <hash.h>
#include <kernel/blockmanager_opts.h>
#include <kernel/chainparams.h>
#include <kernel/messagestartchars.h>
#include <kernel/notifications_interface.h>
#include <kernel/types.h>
#include <node/startup_progress.h>
#include <pow.h>
#include <primitives/block.h>
#include <primitives/transaction.h>
#include <random.h>
#include <serialize.h>
#include <signet.h>
#include <streams.h>
#include <sync.h>
#include <tinyformat.h>
#include <uint256.h>
#include <undo.h>
#include <util/check.h>
#include <util/expected.h>
#include <util/fs.h>
#if defined(__APPLE__) && defined(__x86_64__)
#include <util/fs_helpers.h>
#endif
#include <util/log.h>
#include <util/obfuscation.h>
#include <util/overflow.h>
#include <util/result.h>
#include <util/signalinterrupt.h>
#include <util/strencodings.h>
#include <util/string.h>
#include <util/syserror.h>
#include <util/time.h>
#include <util/translation.h>
#include <validation.h>

// pdqsort is an implementation detail of integer_sort's small-range fallback.
// IWYU pragma: no_include <boost/sort/pdqsort/pdqsort.hpp>
#include <boost/sort/spreadsort/integer_sort.hpp>

#include <array>
#include <cerrno>
#include <compare>
#include <cstddef>
#include <cstdio>
#include <cstdint>
#include <exception>
#include <initializer_list>
#include <limits>
#include <map>
#include <new>
#include <optional>
#include <ostream>
#include <span>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>
#include <unordered_map>
#include <utility>

#ifdef __APPLE__
#include <sys/stat.h>
#include <unistd.h>
#endif
#ifdef WIN32
#include <cstring>
#include <io.h>
#include <windows.h>
#endif

namespace kernel {
namespace {
std::string FormatGroupedCount(uint64_t count)
{
    std::string result{util::ToString(count)};
    for (size_t pos = result.size(); pos > 3; pos -= 3) result.insert(pos - 3, 1, ',');
    return result;
}
} // namespace

static constexpr uint8_t DB_BLOCK_FILES{'f'};
static constexpr uint8_t DB_BLOCK_INDEX{'b'};
static constexpr uint8_t DB_FLAG{'F'};
static constexpr uint8_t DB_REINDEX_FLAG{'R'};
static constexpr uint8_t DB_LAST_BLOCK{'l'};
// Keys used in previous version that might still be found in the DB:
// BlockTreeDB::DB_TXINDEX_BLOCK{'T'};
// BlockTreeDB::DB_TXINDEX{'t'}
// BlockTreeDB::ReadFlag("txindex")

bool BlockTreeDB::ReadBlockFileInfo(int nFile, CBlockFileInfo& info)
{
    return Read(std::make_pair(DB_BLOCK_FILES, nFile), info);
}

void BlockTreeDB::WriteReindexing(bool fReindexing)
{
    if (fReindexing) {
        Write(DB_REINDEX_FLAG, uint8_t{'1'});
    } else {
        Erase(DB_REINDEX_FLAG);
    }
}

void BlockTreeDB::ReadReindexing(bool& fReindexing)
{
    fReindexing = Exists(DB_REINDEX_FLAG);
}

bool BlockTreeDB::ReadLastBlockFile(int& nFile)
{
    return Read(DB_LAST_BLOCK, nFile);
}

void BlockTreeDB::PopulateBatch(CDBBatch& batch, const std::vector<std::pair<int, const CBlockFileInfo*>>& fileInfo, int nLastFile, const std::vector<const CBlockIndex*>& blockinfo, const Consensus::Params* consensus)
{
    for (const auto& [file, info] : fileInfo) {
        batch.Write(std::make_pair(DB_BLOCK_FILES, file), *info);
    }
    batch.Write(DB_LAST_BLOCK, nLastFile);
    for (const CBlockIndex* bi : blockinfo) {
        batch.Write(std::make_pair(DB_BLOCK_INDEX, bi->GetBlockHash()), CDiskBlockIndex{bi});
        if (consensus && consensus->fYespowerSugar && !EnableFuzzDeterminism()) {
            AssertLockHeld(::cs_main);
            if (!bi->m_checked_yespower) continue;
            const auto header{bi->GetBlockHeader()};
            if (header.GetHash() == bi->GetBlockHash() && DeriveTarget(header.nBits, consensus->powLimit)) {
                batch.Write(std::make_pair(uint8_t{'y'}, header.GetHash()),
                    std::make_pair(uint8_t{2}, GetYespowerEvidenceDigest(header, *consensus)));
            }
        }
    }
}

void BlockTreeDB::WriteBatchSync(const std::vector<std::pair<int, const CBlockFileInfo*>>& fileInfo, int nLastFile, const std::vector<const CBlockIndex*>& blockinfo, const Consensus::Params* consensus)
{
    CDBBatch batch(*this);
    PopulateBatch(batch, fileInfo, nLastFile, blockinfo, consensus);
    WriteBatch(batch, true);
}

void BlockTreeDB::WriteBatchSync(const std::vector<std::pair<int, const CBlockFileInfo*>>& fileInfo, int nLastFile, std::vector<const CBlockIndex*>&& blockinfo, const Consensus::Params* consensus)
{
    CDBBatch batch(*this);
    PopulateBatch(batch, fileInfo, nLastFile, blockinfo, consensus);
    // The serialized batch no longer needs the input pointer array. Return it
    // before LevelDB allocates its memtable for this same atomic write.
    std::vector<const CBlockIndex*>{}.swap(blockinfo);
    WriteBatch(batch, true);
}

bool BlockTreeDB::HasYespowerEvidence(const CBlockHeader& header, const Consensus::Params& consensus) const
{
    if (!consensus.fYespowerSugar || EnableFuzzDeterminism() || !DeriveTarget(header.nBits, consensus.powLimit)) return false;
    std::pair<uint8_t, uint256> evidence;
    return Read(std::make_pair(uint8_t{'y'}, header.GetHash()), evidence) &&
        evidence.first == 2 && evidence.second == GetYespowerEvidenceDigest(header, consensus);
}

namespace {
/** A database value that is copied first and deserialized later. */
struct RawValue {
    std::vector<std::byte> bytes;

    template <typename Stream>
    void Unserialize(Stream& s)
    {
        bytes.resize(s.size());
        s.read(bytes);
    }
};
} // namespace

std::optional<std::string> BlockTreeDB::VerifyHistoricalPoW(const Consensus::Params& consensus,
    const util::SignalInterrupt& interrupt, HistoricalPoWStats& stats, unsigned pause_ms,
    const std::function<bool(const CBlockHeader&)>& live_verified, int pow_workers)
{
    stats.state = HistoricalPoWStats::RUNNING;
    const int workers{std::clamp(pow_workers, 1, MAX_HEADER_POW_WORKERS)};
    HeaderPoWVerifier verifier{workers};
    // Rules are fixed for this scan; keep the persisted evidence format intact.
    const auto rules_hash{GetYespowerEvidenceRulesHash(consensus)};
    const auto evidence_digest = [&](const CBlockHeader& header) {
        return (HashWriter{} << rules_hash << header).GetHash();
    };
    std::optional<uint256> last;
    LogInfo("Lazy PoW workers: %d, pause between computed DB batches: %u ms\n", workers, pause_ms);
    LogInfo("Lazy PoW started: %u entries\n", stats.total.load());
    LogInfo("Lazy PoW: 0/%u (0%%) checked, 0 verified, 0 reused\n", stats.total.load());
    auto last_progress_log{std::chrono::steady_clock::now()};
    // Short-lived DB snapshots avoid pinning obsolete table files for hours.
    // Keys are block identities, not heights; forks are checked independently.
    while (!interrupt) {
        constexpr auto unreadable_entry{"Lazy PoW: unreadable block-index entry (not a PoW failure)."};
        std::vector<std::pair<uint256, RawValue>> values;
        values.reserve(512);
        {
            std::unique_ptr<CDBIterator> cursor{NewIterator()};
            cursor->Seek(std::make_pair(DB_BLOCK_INDEX, last.value_or(uint256{})));
            while (!interrupt && cursor->Valid() && cursor->KeyHasPrefix(DB_BLOCK_INDEX)) {
                std::pair<uint8_t, uint256> key;
                RawValue value;
                if (!cursor->GetKey(key) || !cursor->GetValue(value, true)) {
                    stats.state = HistoricalPoWStats::FAILED;
                    return unreadable_entry;
                }
                if (!last || key.second != *last) values.emplace_back(key.second, std::move(value));
                cursor->Next();
                if (values.size() == 512) break;
            }
            cursor->CheckStatus();
        }
        std::vector<std::pair<uint256, CDiskBlockIndex>> entries;
        entries.reserve(values.size());
        {
            // Deserializing an entry locks cs_main. The threads that process blocks keep it busy, so
            // lock it only once per batch, but not while reading from a disk that may be slow.
            LOCK(::cs_main);
            for (const auto& [hash, value] : values) {
                CDiskBlockIndex disk;
                try {
                    SpanReader{value.bytes} >> disk;
                } catch (const std::exception&) {
                    stats.state = HistoricalPoWStats::FAILED;
                    return unreadable_entry;
                }
                entries.emplace_back(hash, std::move(disk));
            }
        }
        // An interrupted empty/partial read is not a completed scan.
        if (interrupt) break;
        if (entries.empty()) {
            stats.total = stats.processed.load();
            stats.state = HistoricalPoWStats::COMPLETE;
            LogInfo("Lazy PoW complete: %u entries, %u verified, %u reused\n",
                stats.processed.load(), stats.verified.load(), stats.reused.load());
            return std::nullopt;
        }
        // Retain table handles only for this batch. Exact seeks treat deleted
        // evidence as a miss without scanning the remaining tombstone range.
        // No snapshot remains alive during hashing.
        std::vector<std::pair<uint8_t, uint256>> evidence(entries.size());
        {
            std::unique_ptr<CDBIterator> proofs{NewIterator()};
            for (size_t i{0}; i < entries.size() && !interrupt; ++i) {
                const auto expected{std::make_pair(uint8_t{'y'}, entries[i].first)};
                if (proofs->SeekExact(expected)) {
                    if (!proofs->GetValue(evidence[i])) evidence[i] = {};
                }
            }
            proofs->CheckStatus();
        }
        if (interrupt) break;
        // Owned header copies survive all queue work. No DB iterator or index
        // pointer is retained while workers compute. A batch is at most 512.
        std::vector<CBlockHeader> headers;
        std::vector<CBlockHeader> missing;
        std::vector<bool> reused;
        std::vector<bool> live;
        headers.reserve(entries.size());
        missing.reserve(entries.size());
        for (size_t i{0}; i < entries.size() && !interrupt; ++i) {
            const auto& [hash, disk]{entries[i]};
            auto header{disk.GetBlockHeader()};
            header.hashPrevBlock = disk.hashPrev;
            if (header.GetHash() != hash) {
                stats.state = HistoricalPoWStats::FAILED;
                return strprintf("Lazy PoW: block-index identity mismatch at height %d, hash %s. Back up data and recover with -fast-startup=0 -reindex.", disk.nHeight, hash.ToString());
            }
            const auto& saved{evidence[i]};
            const bool saved_valid{consensus.fYespowerSugar && !EnableFuzzDeterminism() &&
                DeriveTarget(header.nBits, consensus.powLimit) && saved.first == 2 &&
                saved.second == evidence_digest(header)};
            const bool live_valid{!saved_valid && live_verified && live_verified(header)};
            headers.push_back(header);
            reused.push_back(saved_valid);
            live.push_back(live_valid);
            if (!saved_valid && !live_valid) missing.push_back(header);
        }
        // Do not start hashing a partially classified batch after shutdown.
        if (interrupt) break;
        // Already submitted work joins before returning. Preserve a completed
        // successful batch, but do not recompute failures after shutdown.
        const bool batch_valid{missing.empty() || verifier.CheckEach(missing, consensus, /*cache_result=*/false)};
        if (!batch_valid && interrupt) {
            stats.state = HistoricalPoWStats::FAILED;
            return "Lazy PoW failed: invalid PoW in a verification batch during shutdown. "
                   "Back up data and recover with -fast-startup=0 -reindex. "
                   "Reindexing cannot repair invalid PoW or damaged block files.";
        }
        CDBBatch batch{*this};
        bool dirty{false};
        for (size_t i{0}; i < headers.size(); ++i) {
            const auto& header{headers[i]};
            const auto& [hash, disk]{entries[i]};
            if (reused[i]) {
                ++stats.reused;
            } else {
                // A failed queue batch is not evidence for every member. Locate
                // its failure individually; cache hits are genuine prior checks.
                if (!live[i] && !batch_valid && !CheckBlockProofOfWork(header, consensus, /*cache_result=*/false)) {
                    if (dirty) WriteBatch(batch, true);
                    stats.state = HistoricalPoWStats::FAILED;
                    return strprintf("Lazy PoW failed at height %d, hash %s. Shutting down. Back up data and recover with -fast-startup=0 -reindex. Reindexing cannot repair invalid PoW or damaged block files.", disk.nHeight, hash.ToString());
                }
                if (consensus.fYespowerSugar && !EnableFuzzDeterminism()) {
                    batch.Write(std::make_pair(uint8_t{'y'}, hash),
                        std::make_pair(uint8_t{2}, evidence_digest(header)));
                    dirty = true;
                }
                ++stats.verified;
            }
            ++stats.processed;
            last = hash;
        }
        if (dirty) WriteBatch(batch, true);
        // Rate-limit progress only; zero, completion, interruption and errors
        // are emitted separately. Check the clock per DB batch, not per header.
        const auto now{std::chrono::steady_clock::now()};
        if (now - last_progress_log >= std::chrono::seconds{10}) {
            const auto processed{stats.processed.load()};
            const auto total{std::max(stats.total.load(), processed)};
            const double percent{total ? 100.0 * static_cast<double>(processed) / static_cast<double>(total) : 0.0};
            LogInfo("Lazy PoW: %u/%u (%.2f%%) checked, %u verified, %u reused\n",
                processed, total, percent, stats.verified.load(), stats.reused.load());
            last_progress_log = now;
        }
        // Optional throttling is per DB batch, never per header or warm reuse.
        for (unsigned elapsed{0}; !missing.empty() && elapsed < pause_ms && !interrupt; ++elapsed) {
            std::this_thread::sleep_for(std::chrono::milliseconds{1});
        }
    }
    stats.state = HistoricalPoWStats::INTERRUPTED;
    LogInfo("Lazy PoW interrupted; committed evidence retained\n");
    return std::nullopt;
}

void BlockTreeDB::WriteFlag(const std::string& name, bool fValue)
{
    Write(std::make_pair(DB_FLAG, name), fValue ? uint8_t{'1'} : uint8_t{'0'});
}

bool BlockTreeDB::ReadFlag(const std::string& name, bool& fValue)
{
    uint8_t ch;
    if (!Read(std::make_pair(DB_FLAG, name), ch)) {
        return false;
    }
    fValue = ch == uint8_t{'1'};
    return true;
}

bool BlockTreeDB::LoadBlockIndexGuts(const Consensus::Params& consensusParams, std::function<CBlockIndex*(const uint256&)> insertBlockIndex, const util::SignalInterrupt& interrupt, int pow_workers, bool fast_startup, std::function<void(uint64_t)> reserveBlockIndex, bool startup_optimizations, kernel::Notifications* notifications)
{
    AssertLockHeld(::cs_main);
    const auto startup_message = [notifications](const std::string& message, bool log) {
        if (notifications) notifications->startupMessage(message, log);
        else if (log) LogInfo("%s", message);
    };
    uint64_t total_entries{0};
    if (startup_optimizations) {
        startup_message("Counting block index entries...", true);
        {
            std::unique_ptr<CDBIterator> count_cursor(NewIterator());
            count_cursor->Seek(std::make_pair(DB_BLOCK_INDEX, uint256()));
            // The same open DB is used for both passes, before networking starts.
            // Inspect only serialized keys; do not read values or construct indexes.
            while (count_cursor->Valid() && count_cursor->KeyHasPrefix(DB_BLOCK_INDEX, 1 + uint256::size())) {
                if (interrupt) return false;
                ++total_entries;
                count_cursor->Next();
            }
        }
        LogInfo("Counted %s block index entries", FormatGroupedCount(total_entries));
        if (reserveBlockIndex) reserveBlockIndex(total_entries);
    }
    std::unique_ptr<CDBIterator> pcursor(NewIterator());
    pcursor->Seek(std::make_pair(DB_BLOCK_INDEX, uint256()));

    uint64_t processed{0};
    unsigned next_percent{1};
    unsigned next_log_percent{0};
    const auto progress_threshold = [&](unsigned percent) {
        // Ceil(percent * total / 100) without overflowing uint64_t.
        return (total_entries / 100) * percent + ((total_entries % 100) * percent + 99) / 100;
    };
    uint64_t next_threshold{progress_threshold(next_percent)};
    const bool check_yespower{consensusParams.fYespowerSugar && !EnableFuzzDeterminism()};
    const bool parallel_pow{check_yespower && pow_workers > 1};
    // Keep database iteration and block-index construction in order; only
    // the expensive PoW checks use the bounded -parpow worker queue.
    HeaderPoWVerifier verifier{parallel_pow ? pow_workers : 1};
    // Preserve the index corresponding to each copied header for ordered diagnostics.
    std::vector<CBlockHeader> pending_headers;
    std::vector<CBlockIndex*> pending_indexes;
    if (parallel_pow) {
        pending_headers.reserve(pow_workers);
        pending_indexes.reserve(pow_workers);
    }
    const auto log_progress = [&](unsigned percent) {
        std::string message;
        bool log{true};
        if (startup_optimizations) {
            message = strprintf("Loading block index: %s / %s (%u%%)",
                FormatGroupedCount(processed), FormatGroupedCount(total_entries), percent);
            log = percent >= next_log_percent;
            while (percent >= next_log_percent) next_log_percent += 25;
        } else {
            // Legacy loading still reports at the original 2,000-entry boundaries.
            message = strprintf("Loading block index: %s", FormatGroupedCount(processed));
        }
        startup_message(message, log);
    };
    if (startup_optimizations) log_progress(0);
    const auto report_progress = [&] {
        if (!startup_optimizations) {
            if (processed % 2000 == 0) log_progress(0);
            return;
        }
        // Publish 100% only after the iterator has reached the end.
        if (processed >= total_entries || next_percent >= 100 || processed < next_threshold) return;
        // Tiny databases can cross several 1% buckets with a single entry.
        unsigned percent{next_percent};
        while (percent < 99 && processed >= progress_threshold(percent + 1)) ++percent;
        next_percent = percent + 1;
        next_threshold = progress_threshold(next_percent);
        log_progress(percent);
    };
    // Validate the pending batch before publishing any process-local proof status.
    const auto flush_pow = [&]() EXCLUSIVE_LOCKS_REQUIRED(::cs_main) {
        if (pending_headers.empty()) return true;
        if (!verifier.CheckEach(pending_headers, consensusParams)) {
            // CheckEach reports only batch failure. Recheck this bounded batch
            // in database order to preserve the first-invalid-index diagnostic.
            for (CBlockIndex* index : pending_indexes) {
                if (!CheckBlockProofOfWork(index->GetBlockHeader(), consensusParams)) {
                    LogError("LoadBlockIndexGuts: CheckProofOfWork failed: %s\n", index->ToString());
                    return false;
                }
            }
            return false;
        }
        // Never publish partial-batch success if another header failed.
        for (CBlockIndex* index : pending_indexes) index->m_checked_yespower = true;
        processed += pending_headers.size();
        pending_headers.clear();
        pending_indexes.clear();
        report_progress();
        return true;
    };

    // Load m_block_index
    while (pcursor->Valid()) {
        if (interrupt) return false;
        // Keys are a fixed byte prefix plus a uint256. The parsed key hash was
        // unused; retain the same size/prefix checks without decoding it.
        std::pair<uint8_t, uint256> key;
        const bool block_key{startup_optimizations ? pcursor->KeyHasPrefix(DB_BLOCK_INDEX, 1 + uint256::size()) :
            (pcursor->GetKey(key) && key.first == DB_BLOCK_INDEX)};
        if (block_key) {
            CDiskBlockIndex diskindex;
            if (pcursor->GetValue(diskindex, /*direct_read=*/startup_optimizations)) {
                // Construct block index object
                CBlockIndex* pindexNew = insertBlockIndex(diskindex.ConstructBlockHash());
                pindexNew->pprev          = insertBlockIndex(diskindex.hashPrev);
                pindexNew->nHeight        = diskindex.nHeight;
                pindexNew->nFile          = diskindex.nFile;
                pindexNew->nDataPos       = diskindex.nDataPos;
                pindexNew->nUndoPos       = diskindex.nUndoPos;
                pindexNew->nVersion       = diskindex.nVersion;
                pindexNew->hashMerkleRoot = diskindex.hashMerkleRoot;
                pindexNew->nTime          = diskindex.nTime;
                pindexNew->nBits          = diskindex.nBits;
                pindexNew->nNonce         = diskindex.nNonce;
                pindexNew->nStatus        = diskindex.nStatus;
                pindexNew->nTx            = diskindex.nTx;

                // Opt-in: trust only persisted TREE-or-higher entries without
                // failure flags. This does not establish live proof evidence.
                const bool trust_disk_pow{fast_startup && check_yespower &&
                    pindexNew->GetBlockHash() != consensusParams.hashGenesisBlock &&
                    (pindexNew->nStatus & BLOCK_VALID_MASK) >= BLOCK_VALID_TREE &&
                    !(pindexNew->nStatus & (BLOCK_FAILED_VALID | BLOCK_FAILED_CHILD)) &&
                    DeriveTarget(pindexNew->nBits, consensusParams.powLimit).has_value()};
                if (trust_disk_pow) {
                    // Commit earlier unchecked entries before advancing past this one.
                    if (parallel_pow && !flush_pow()) return false;
                    ++processed;
                    report_progress();
                } else if (parallel_pow) {
                    pending_headers.push_back(pindexNew->GetBlockHeader());
                    pending_indexes.push_back(pindexNew);
                    // Bound speculative work by -parpow and finish each progress
                    // bucket before processing entries in the next one.
                    if ((pending_headers.size() == static_cast<size_t>(pow_workers) ||
                         (startup_optimizations ? processed + pending_headers.size() >= next_threshold :
                          (processed + pending_headers.size()) % 2000 == 0)) && !flush_pow()) return false;
                } else {
                    if (!CheckBlockProofOfWork(pindexNew->GetBlockHeader(), consensusParams)) {
                        LogError("%s: CheckProofOfWork failed: %s\n", __func__, pindexNew->ToString());
                        return false;
                    }
                    // Recomputed in this process, never restored from disk flags.
                    pindexNew->m_checked_yespower = consensusParams.fYespowerSugar && !EnableFuzzDeterminism();
                    ++processed;
                    report_progress();
                }
                pcursor->Next();
            } else {
                LogError("%s: failed to read value\n", __func__);
                return false;
            }
        } else {
            break;
        }
    }

    if (parallel_pow && !flush_pow()) return false;
    if (startup_optimizations) {
        if (processed != total_entries) return false;
        log_progress(100);
    } else if (processed % 2000 != 0) {
        log_progress(0);
    }
    return true;
}

std::string CBlockFileInfo::ToString() const
{
    return strprintf("CBlockFileInfo(blocks=%u, size=%u, heights=%u...%u, time=%s...%s)", nBlocks, nSize, nHeightFirst, nHeightLast, FormatISO8601Date(nTimeFirst), FormatISO8601Date(nTimeLast));
}
} // namespace kernel

namespace node {

#if defined(WIN32) || defined(__APPLE__)
namespace {
bool CachedBlockFileMatchesPath(std::FILE* file, const fs::path& path)
{
#ifdef WIN32
    const int descriptor{::_fileno(file)};
    const HANDLE cached{descriptor >= 0 ? reinterpret_cast<HANDLE>(::_get_osfhandle(descriptor)) : INVALID_HANDLE_VALUE};
    if (cached == INVALID_HANDLE_VALUE) return false;
    const HANDLE current{::CreateFileW(path.c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr)};
    if (current == INVALID_HANDLE_VALUE) return false;
    FILE_ID_INFO cached_id{}, current_id{};
    const bool success{::GetFileInformationByHandleEx(cached, FileIdInfo, &cached_id, sizeof(cached_id)) &&
        ::GetFileInformationByHandleEx(current, FileIdInfo, &current_id, sizeof(current_id))};
    ::CloseHandle(current);
    return success && cached_id.VolumeSerialNumber == current_id.VolumeSerialNumber &&
        std::memcmp(cached_id.FileId.Identifier, current_id.FileId.Identifier, sizeof(cached_id.FileId.Identifier)) == 0;
#else
    struct stat cached{}, current{};
    return ::fstat(::fileno(file), &cached) == 0 && ::stat(path.c_str(), &current) == 0 &&
        cached.st_dev == current.st_dev && cached.st_ino == current.st_ino;
#endif
}
} // namespace
#endif

bool CBlockIndexWorkComparator::operator()(const CBlockIndex* pa, const CBlockIndex* pb) const
{
    // First sort by most total work, ...
    if (pa->nChainWork > pb->nChainWork) return false;
    if (pa->nChainWork < pb->nChainWork) return true;

    // ... then by earliest activatable time, ...
    if (pa->nSequenceId < pb->nSequenceId) return false;
    if (pa->nSequenceId > pb->nSequenceId) return true;

    // Use pointer address as tie breaker (should only happen with blocks
    // loaded from disk, as those share the same id: 0 for blocks on the
    // best chain, 1 for all others).
    if (pa < pb) return false;
    if (pa > pb) return true;

    // Identical blocks.
    return false;
}

bool CBlockIndexHeightOnlyComparator::operator()(const CBlockIndex* pa, const CBlockIndex* pb) const
{
    return pa->nHeight < pb->nHeight;
}

void SortBlockIndicesByHeight(std::vector<CBlockIndex*>& indices)
{
    const auto pointer_sort = [&] {
        boost::sort::spreadsort::integer_sort(
            indices.begin(), indices.end(),
            [](const CBlockIndex* index, unsigned shift) { return index->nHeight >> shift; },
            CBlockIndexHeightOnlyComparator());
    };
    if (indices.size() < 4096) {
        pointer_sort();
        return;
    }
    // Two stable 16-bit radix passes use one pointer-sized scratch array,
    // instead of caching a height plus a pointer for every index. Flip the
    // sign bit so negative heights retain the signed comparator's ordering.
    if (indices.size() > std::numeric_limits<uint32_t>::max()) {
        pointer_sort();
        return;
    }
    constexpr size_t BUCKETS{1 << 16};
    std::vector<CBlockIndex*> scratch;
    std::vector<uint32_t> offsets;
    try {
        scratch.resize(indices.size());
        offsets.resize(2 * BUCKETS);
    } catch (const std::bad_alloc&) {
        std::vector<CBlockIndex*>{}.swap(scratch);
        std::vector<uint32_t>{}.swap(offsets);
        pointer_sort();
        return;
    }
    const auto key = [](const CBlockIndex* index) {
        return static_cast<uint32_t>(index->nHeight) ^ uint32_t{0x80000000};
    };
    for (const auto* index : indices) {
        const uint32_t height{key(index)};
        ++offsets[height & 0xffff];
        ++offsets[BUCKETS + (height >> 16)];
    }
    for (size_t base : {size_t{0}, BUCKETS}) {
        uint32_t sum{0};
        for (size_t i = 0; i < BUCKETS; ++i) {
            const uint32_t count{offsets[base + i]};
            offsets[base + i] = sum;
            sum += count;
        }
    }
    for (auto* index : indices) scratch[offsets[key(index) & 0xffff]++] = index;
    for (auto* index : scratch) indices[offsets[BUCKETS + (key(index) >> 16)]++] = index;
}

std::vector<CBlockIndex*> BlockManager::GetAllBlockIndices(const char* startup_stage)
{
    AssertLockHeld(cs_main);
    std::vector<CBlockIndex*> rv;
    rv.reserve(m_block_index.size());
    if (startup_stage) {
        StartupProgress progress{m_opts.notifications, startup_stage, m_block_index.size()};
        for (auto& [_, block_index] : m_block_index) {
            rv.push_back(&block_index);
            progress.Advance();
        }
        progress.Finish();
    } else {
        for (auto& [_, block_index] : m_block_index) rv.push_back(&block_index);
    }
    return rv;
}

CBlockIndex* BlockManager::LookupBlockIndex(const uint256& hash)
{
    AssertLockHeld(cs_main);
    BlockMap::iterator it = m_block_index.find(hash);
    return it == m_block_index.end() ? nullptr : &it->second;
}

const CBlockIndex* BlockManager::LookupBlockIndex(const uint256& hash) const
{
    AssertLockHeld(cs_main);
    BlockMap::const_iterator it = m_block_index.find(hash);
    return it == m_block_index.end() ? nullptr : &it->second;
}

CBlockIndex* BlockManager::AddToBlockIndex(const CBlockHeader& block, CBlockIndex*& best_header)
{
    AssertLockHeld(cs_main);

    auto [mi, inserted] = m_block_index.try_emplace(block.GetHash(), block);
    if (!inserted) {
        return &mi->second;
    }
    CBlockIndex* pindexNew = &(*mi).second;

    // We assign the sequence id to blocks only when the full data is available,
    // to avoid miners withholding blocks but broadcasting headers, to get a
    // competitive advantage.
    pindexNew->nSequenceId = SEQ_ID_INIT_FROM_DISK;

    pindexNew->phashBlock = &((*mi).first);
    BlockMap::iterator miPrev = m_block_index.find(block.hashPrevBlock);
    if (miPrev != m_block_index.end()) {
        pindexNew->pprev = &(*miPrev).second;
        pindexNew->nHeight = pindexNew->pprev->nHeight + 1;
        pindexNew->BuildSkip();
    }
    pindexNew->nTimeMax = (pindexNew->pprev ? std::max(pindexNew->pprev->nTimeMax, pindexNew->nTime) : pindexNew->nTime);
    pindexNew->nChainWork = (pindexNew->pprev ? pindexNew->pprev->nChainWork : 0) + GetBlockProof(*pindexNew);
    pindexNew->RaiseValidity(BLOCK_VALID_TREE);
    if (best_header == nullptr || best_header->nChainWork < pindexNew->nChainWork) {
        best_header = pindexNew;
    }

    m_dirty_blockindex.insert(pindexNew);

    return pindexNew;
}

void BlockManager::PruneOneBlockFile(const int fileNumber)
{
    AssertLockHeld(cs_main);
    LOCK(cs_LastBlockFile);

    for (auto& entry : m_block_index) {
        CBlockIndex* pindex = &entry.second;
        if (pindex->nFile == fileNumber) {
            pindex->nStatus &= ~BLOCK_HAVE_DATA;
            pindex->nStatus &= ~BLOCK_HAVE_UNDO;
            pindex->nFile = 0;
            pindex->nDataPos = 0;
            pindex->nUndoPos = 0;
            m_dirty_blockindex.insert(pindex);

            // Prune from m_blocks_unlinked -- any block we prune would have
            // to be downloaded again in order to consider its chain, at which
            // point it would be considered as a candidate for
            // m_blocks_unlinked or setBlockIndexCandidates.
            auto range = m_blocks_unlinked.equal_range(pindex->pprev);
            while (range.first != range.second) {
                std::multimap<CBlockIndex*, CBlockIndex*>::iterator _it = range.first;
                range.first++;
                if (_it->second == pindex) {
                    m_blocks_unlinked.erase(_it);
                }
            }
        }
    }

    m_blockfile_info.at(fileNumber) = CBlockFileInfo{};
    m_dirty_fileinfo.insert(fileNumber);
}

void BlockManager::FindFilesToPruneManual(
    std::set<int>& setFilesToPrune,
    int nManualPruneHeight,
    const Chainstate& chain)
{
    assert(IsPruneMode() && nManualPruneHeight > 0);

    LOCK2(cs_main, cs_LastBlockFile);
    if (chain.m_chain.Height() < 0) {
        return;
    }

    const auto [min_block_to_prune, last_block_can_prune] = chain.GetPruneRange(nManualPruneHeight);

    int count = 0;
    for (int fileNumber = 0; fileNumber < this->MaxBlockfileNum(); fileNumber++) {
        const auto& fileinfo = m_blockfile_info[fileNumber];
        if (fileinfo.nSize == 0 || fileinfo.nHeightLast > (unsigned)last_block_can_prune || fileinfo.nHeightFirst < (unsigned)min_block_to_prune) {
            continue;
        }

        PruneOneBlockFile(fileNumber);
        setFilesToPrune.insert(fileNumber);
        count++;
    }
    LogInfo("[%s] Prune (Manual): prune_height=%d removed %d blk/rev pairs",
        chain.GetRole(), last_block_can_prune, count);
}

void BlockManager::FindFilesToPrune(
    std::set<int>& setFilesToPrune,
    int last_prune,
    const Chainstate& chain,
    ChainstateManager& chainman)
{
    LOCK2(cs_main, cs_LastBlockFile);
    // Compute `target` value with maximum size (in bytes) of blocks below the
    // `last_prune` height which should be preserved and not pruned. The
    // `target` value will be derived from the -prune preference provided by the
    // user. If there is a historical chainstate being used to populate indexes
    // and validate the snapshot, the target is divided by two so half of the
    // block storage will be reserved for the historical chainstate, and the
    // other half will be reserved for the most-work chainstate.
    const int num_chainstates{chainman.HistoricalChainstate() ? 2 : 1};
    const auto target = std::max(
        MIN_DISK_SPACE_FOR_BLOCK_FILES, GetPruneTarget() / num_chainstates);
    const uint64_t target_sync_height = chainman.m_best_header->nHeight;

    if (chain.m_chain.Height() < 0 || target == 0) {
        return;
    }
    if (static_cast<uint64_t>(chain.m_chain.Height()) <= chainman.GetParams().PruneAfterHeight()) {
        return;
    }

    const auto [min_block_to_prune, last_block_can_prune] = chain.GetPruneRange(last_prune);

    uint64_t nCurrentUsage = CalculateCurrentUsage();
    // We don't check to prune until after we've allocated new space for files
    // So we should leave a buffer under our target to account for another allocation
    // before the next pruning.
    uint64_t nBuffer = BLOCKFILE_CHUNK_SIZE + UNDOFILE_CHUNK_SIZE;
    uint64_t nBytesToPrune;
    int count = 0;

    if (nCurrentUsage + nBuffer >= target) {
        // On a prune event, the chainstate DB is flushed.
        // To avoid excessive prune events negating the benefit of high dbcache
        // values, we should not prune too rapidly.
        // So when pruning in IBD, increase the buffer to avoid a re-prune too soon.
        const auto chain_tip_height = chain.m_chain.Height();
        if (chainman.IsInitialBlockDownload() && target_sync_height > (uint64_t)chain_tip_height) {
            // Since this is only relevant during IBD, we assume blocks are at least 1 MB on average
            static constexpr uint64_t average_block_size = 1000000;  /* 1 MB */
            const uint64_t remaining_blocks = target_sync_height - chain_tip_height;
            nBuffer += average_block_size * remaining_blocks;
        }

        for (int fileNumber = 0; fileNumber < this->MaxBlockfileNum(); fileNumber++) {
            const auto& fileinfo = m_blockfile_info[fileNumber];
            nBytesToPrune = fileinfo.nSize + fileinfo.nUndoSize;

            if (fileinfo.nSize == 0) {
                continue;
            }

            if (nCurrentUsage + nBuffer < target) { // are we below our target?
                break;
            }

            // don't prune files that could have a block that's not within the allowable
            // prune range for the chain being pruned.
            if (fileinfo.nHeightLast > (unsigned)last_block_can_prune || fileinfo.nHeightFirst < (unsigned)min_block_to_prune) {
                continue;
            }

            PruneOneBlockFile(fileNumber);
            // Queue up the files for removal
            setFilesToPrune.insert(fileNumber);
            nCurrentUsage -= nBytesToPrune;
            count++;
        }
    }

    LogDebug(BCLog::PRUNE, "[%s] target=%dMiB actual=%dMiB diff=%dMiB min_height=%d max_prune_height=%d removed %d blk/rev pairs\n",
             chain.GetRole(), target / 1024 / 1024, nCurrentUsage / 1024 / 1024,
             (int64_t(target) - int64_t(nCurrentUsage)) / 1024 / 1024,
             min_block_to_prune, last_block_can_prune, count);
}

void BlockManager::UpdatePruneLock(const std::string& name, const PruneLockInfo& lock_info) {
    AssertLockHeld(::cs_main);
    m_prune_locks[name] = lock_info;
}

CBlockIndex* BlockManager::InsertBlockIndex(const uint256& hash, std::vector<CBlockIndex*>* inserted_indices)
{
    AssertLockHeld(cs_main);

    if (hash.IsNull()) {
        return nullptr;
    }

    const auto [mi, inserted]{m_block_index.try_emplace(hash)};
    CBlockIndex* pindex = &(*mi).second;
    if (inserted) {
        pindex->phashBlock = &((*mi).first);
        if (inserted_indices) inserted_indices->push_back(pindex);
    }
    return pindex;
}

bool BlockManager::LoadBlockIndex(const std::optional<uint256>& snapshot_blockhash, std::set<int>& block_files, std::vector<CBlockIndex*>& vSortedByHeight)
{
    std::vector<CBlockIndex*> loaded_indices;
    if (m_opts.startup_optimizations) {
        // Retain in-memory entries on reload, then append newly inserted indexes
        // (including parent placeholders) without a second post-load map traversal.
        loaded_indices = GetAllBlockIndices();
        if (!m_block_tree_db->LoadBlockIndexGuts(
                GetConsensus(), [this, &loaded_indices](const uint256& hash) EXCLUSIVE_LOCKS_REQUIRED(cs_main) { return this->InsertBlockIndex(hash, &loaded_indices); }, m_interrupt, m_opts.startup_pow_workers, m_opts.fast_startup,
                [this, &loaded_indices](uint64_t count) EXCLUSIVE_LOCKS_REQUIRED(cs_main) {
                    loaded_indices.reserve(std::max<uint64_t>(loaded_indices.size(), count));
                    // Reserve modest lookup headroom: 1.5x balanced startup time
                    // and bucket memory in repeated snapshot measurements.
                    // References survive rehash; later entries grow normally.
                    if (count <= m_block_index.size() || count > m_block_index.max_size()) return;
                    if (count <= m_block_index.bucket_count() * static_cast<double>(m_block_index.max_load_factor())) return;
                    const uint64_t capacity = count <= m_block_index.max_size() - count / 2 ? count + count / 2 : count;
                    try {
                        m_block_index.reserve(static_cast<size_t>(capacity));
                    } catch (const std::bad_alloc&) {
                        LogWarning("Unable to reserve block index buckets; using incremental growth.");
                    }
                }, m_opts.startup_optimizations, &m_opts.notifications)) {
            return false;
        }
    } else if (!m_block_tree_db->LoadBlockIndexGuts(
                   GetConsensus(), [this](const uint256& hash) EXCLUSIVE_LOCKS_REQUIRED(cs_main) {
                       return this->InsertBlockIndex(hash);
                   }, m_interrupt, m_opts.startup_pow_workers, m_opts.fast_startup, {}, false, &m_opts.notifications)) {
        return false;
    }

    if (snapshot_blockhash) {
        const std::optional<AssumeutxoData> maybe_au_data = GetParams().AssumeutxoForBlockhash(*snapshot_blockhash);
        if (!maybe_au_data) {
            m_opts.notifications.fatalError(strprintf(_("Assumeutxo data not found for the given blockhash '%s'."), snapshot_blockhash->ToString()));
            return false;
        }
        const AssumeutxoData& au_data = *Assert(maybe_au_data);
        m_snapshot_height = au_data.height;
        CBlockIndex* base{LookupBlockIndex(*snapshot_blockhash)};

        // Since m_chain_tx_count (responsible for estimated progress) isn't persisted
        // to disk, we must bootstrap the value for assumedvalid chainstates
        // from the hardcoded assumeutxo chainparams.
        base->m_chain_tx_count = au_data.m_chain_tx_count;
        LogInfo("[snapshot] set m_chain_tx_count=%d for %s", au_data.m_chain_tx_count, snapshot_blockhash->ToString());
    } else {
        // If this isn't called with a snapshot blockhash, make sure the cached snapshot height
        // is null. This is relevant during snapshot completion, when the blockman may be loaded
        // with a height that then needs to be cleared after the snapshot is fully validated.
        m_snapshot_height.reset();
    }

    Assert(m_snapshot_height.has_value() == snapshot_blockhash.has_value());

    // Calculate nChainWork
    if (m_opts.startup_optimizations) {
        vSortedByHeight = std::move(loaded_indices);
        LogInfo("Prepared block index during loading: %u entries", vSortedByHeight.size());
    } else {
        vSortedByHeight = GetAllBlockIndices("Preparing block index");
    }
    StartupProgress sorting{m_opts.notifications, "Sorting block index", vSortedByHeight.size(), false};
    // Radix passes bound both sorting work and temporary memory.
    // The same height-only ordering still places every parent before its child.
    if (m_opts.startup_optimizations) {
        SortBlockIndicesByHeight(vSortedByHeight);
    } else {
        std::sort(vSortedByHeight.begin(), vSortedByHeight.end(), CBlockIndexHeightOnlyComparator());
    }

    sorting.FinishSort();
    StartupProgress linking{m_opts.notifications, "Linking block index", vSortedByHeight.size()};
    CBlockIndex* previous_index{nullptr};
    for (size_t position = 0; position < vSortedByHeight.size(); ++position) {
#if defined(__GNUC__) || defined(__clang__)
        // Hide scattered index-read latency without changing linking order.
        constexpr size_t PREFETCH_DISTANCE{8};
        if (m_opts.startup_optimizations && vSortedByHeight.size() - position > PREFETCH_DISTANCE) {
            const auto* upcoming{vSortedByHeight[position + PREFETCH_DISTANCE]};
            __builtin_prefetch(upcoming, 0, 3);
            __builtin_prefetch(&upcoming->nStatus, 0, 3);
            __builtin_prefetch(&upcoming->nBits, 0, 3);
        }
#endif
        CBlockIndex* pindex{vSortedByHeight[position]};
        if (m_interrupt) return false;
        if (previous_index && pindex->nHeight > previous_index->nHeight + 1) {
            LogError("%s: block index is non-contiguous, index of height %d missing\n", __func__, previous_index->nHeight + 1);
            return false;
        }
        previous_index = pindex;
        pindex->nChainWork = (pindex->pprev ? pindex->pprev->nChainWork : 0) + GetBitsProof(pindex->nBits, m_opts.startup_optimizations);
        pindex->nTimeMax = (pindex->pprev ? std::max(pindex->pprev->nTimeMax, pindex->nTime) : pindex->nTime);

        // We can link the chain of blocks for which we've received transactions at some point, or
        // blocks that are assumed-valid on the basis of snapshot load (see
        // PopulateAndValidateSnapshot()).
        // Pruned nodes may have deleted the block.
        if (pindex->nTx > 0) {
            if (pindex->pprev) {
                if (m_snapshot_height && pindex->nHeight == *m_snapshot_height &&
                        pindex->GetBlockHash() == *snapshot_blockhash) {
                    // Should have been set above; don't disturb it with code below.
                    Assert(pindex->m_chain_tx_count > 0);
                } else if (pindex->pprev->m_chain_tx_count > 0) {
                    pindex->m_chain_tx_count = pindex->pprev->m_chain_tx_count + pindex->nTx;
                } else {
                    pindex->m_chain_tx_count = 0;
                    m_blocks_unlinked.insert(std::make_pair(pindex->pprev, pindex));
                }
            } else {
                pindex->m_chain_tx_count = pindex->nTx;
            }
        }

        if (pindex->nStatus & BLOCK_FAILED_CHILD) {
            // BLOCK_FAILED_CHILD is deprecated, but may still exist on disk. Replace it with BLOCK_FAILED_VALID.
            pindex->nStatus = (pindex->nStatus & ~BLOCK_FAILED_CHILD) | BLOCK_FAILED_VALID;
            m_dirty_blockindex.insert(pindex);
        }
        if (!(pindex->nStatus & BLOCK_FAILED_VALID) && pindex->pprev && (pindex->pprev->nStatus & BLOCK_FAILED_VALID)) {
            // All descendants of invalid blocks are invalid too.
            pindex->nStatus |= BLOCK_FAILED_VALID;
            m_dirty_blockindex.insert(pindex);
        }

        if (pindex->pprev) {
            pindex->BuildSkip();
        }
        // Reuse this all-index traversal for file-presence checks, including
        // side branches and invalid blocks with data. Metadata reconstruction
        // above never changes BLOCK_HAVE_DATA or nFile.
        if (m_opts.startup_optimizations && (pindex->nStatus & BLOCK_HAVE_DATA)) block_files.insert(pindex->nFile);
        linking.Advance();
    }
    linking.Finish();

    return true;
}

void BlockManager::WriteBlockIndexDB()
{
    AssertLockHeld(::cs_main);
#if defined(__APPLE__) && defined(__x86_64__)
    {
        LOCK(cs_LastBlockFile);
        // Cover both normal and snapshot cursors, including header-triggered
        // writes. Never consume dirty indexes before their records are durable.
        const bool blocks_flushed{m_block_writer.Flush(-1, /*commit=*/true)};
        const bool undo_flushed{m_undo_writer.Flush(-1, /*commit=*/true)};
        if (!blocks_flushed || !undo_flushed) {
            throw std::runtime_error("Failed to commit buffered block or undo data before writing block index");
        }
        DirectoryCommit(m_opts.blocks_dir);
    }
#endif
    std::vector<std::pair<int, const CBlockFileInfo*>> vFiles;
    vFiles.reserve(m_dirty_fileinfo.size());
    for (std::set<int>::iterator it = m_dirty_fileinfo.begin(); it != m_dirty_fileinfo.end();) {
        vFiles.emplace_back(*it, &m_blockfile_info[*it]);
        m_dirty_fileinfo.erase(it++);
    }
    auto vBlocks = m_dirty_blockindex.Take();
    int max_blockfile = WITH_LOCK(cs_LastBlockFile, return this->MaxBlockfileNum());
    m_block_tree_db->WriteBatchSync(vFiles, max_blockfile, std::move(vBlocks), &GetConsensus());
}

bool BlockManager::LoadBlockIndexDB(const std::optional<uint256>& snapshot_blockhash, std::vector<CBlockIndex*>* sorted_indices)
{
#if defined(WIN32) || defined(__APPLE__)
    {
        LOCK(cs_LastBlockFile);
        const bool block_closed{m_block_writer.Close()};
        const bool undo_closed{m_undo_writer.Close()};
#ifdef __APPLE__
        m_block_read_file.reset();
#endif
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
        CloseBlockReadStream();
#endif
        if (!block_closed || !undo_closed) return false;
    }
#endif
    // Per-load output avoids retaining stale references across reload/pruning.
    std::set<int> setBlkDataFiles;
    std::vector<CBlockIndex*> loaded_indices;
    if (!LoadBlockIndex(snapshot_blockhash, setBlkDataFiles, loaded_indices)) {
        return false;
    }
    // Legacy loading used a local sorting vector, released before file checks.
    if (!m_opts.startup_optimizations && !sorted_indices) std::vector<CBlockIndex*>{}.swap(loaded_indices);
    {
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
        // The raw reader also uses file sizes for the read-ahead limit.
        LOCK(cs_LastBlockFile);
        CloseBlockReadStream();
#endif
        int max_blockfile_num{0};

        // Load block file info
        m_block_tree_db->ReadLastBlockFile(max_blockfile_num);
        m_blockfile_info.resize(max_blockfile_num + 1);
        LogInfo("Loading block index db: last block file = %i", max_blockfile_num);
        for (int nFile = 0; nFile <= max_blockfile_num; nFile++) {
            m_block_tree_db->ReadBlockFileInfo(nFile, m_blockfile_info[nFile]);
        }
        LogInfo("Loading block index db: last block file info: %s", m_blockfile_info[max_blockfile_num].ToString());
        for (int nFile = max_blockfile_num + 1; true; nFile++) {
            CBlockFileInfo info;
            if (m_block_tree_db->ReadBlockFileInfo(nFile, info)) {
                m_blockfile_info.push_back(info);
            } else {
                break;
            }
        }
    }

    // Check presence of blk files
    LogInfo("Checking all blk files are present...");
    if (!m_opts.startup_optimizations) {
        for (const auto& [_, block_index] : m_block_index) {
            if (block_index.nStatus & BLOCK_HAVE_DATA) setBlkDataFiles.insert(block_index.nFile);
        }
    }
    StartupProgress checking{m_opts.notifications, "Checking block files", setBlkDataFiles.size()};
    for (std::set<int>::iterator it = setBlkDataFiles.begin(); it != setBlkDataFiles.end(); it++) {
        FlatFilePos pos(*it, 0);
        if (OpenBlockFile(pos, /*fReadOnly=*/true).IsNull()) {
            return false;
        }
        checking.Advance();
    }
    checking.Finish();

    {
        // Initialize the blockfile cursors.
        LOCK(cs_LastBlockFile);
        for (size_t i = 0; i < m_blockfile_info.size(); ++i) {
            const auto last_height_in_file = m_blockfile_info[i].nHeightLast;
            m_blockfile_cursors[BlockfileTypeForHeight(last_height_in_file)] = {static_cast<int>(i), 0};
        }
    }

    // Check whether we have ever pruned block & undo files
    m_block_tree_db->ReadFlag("prunedblockfiles", m_have_pruned);
    if (m_have_pruned) {
        LogInfo("Loading block index db: Block files have previously been pruned");
    }

    // Check whether we need to continue reindexing
    bool fReindexing = false;
    m_block_tree_db->ReadReindexing(fReindexing);
    if (fReindexing) m_blockfiles_indexed = false;

    // Publish only after the file checks succeed. No persistent pointer cache.
    if (sorted_indices) *sorted_indices = std::move(loaded_indices);
    return true;
}

void BlockManager::ScanAndUnlinkAlreadyPrunedFiles()
{
    AssertLockHeld(::cs_main);
    int max_blockfile = WITH_LOCK(cs_LastBlockFile, return this->MaxBlockfileNum());
    if (!m_have_pruned) {
        return;
    }

    std::set<int> block_files_to_prune;
    for (int file_number = 0; file_number < max_blockfile; file_number++) {
        if (m_blockfile_info[file_number].nSize == 0) {
            block_files_to_prune.insert(file_number);
        }
    }

    UnlinkPrunedFiles(block_files_to_prune);
}

bool BlockManager::IsBlockPruned(const CBlockIndex& block) const
{
    AssertLockHeld(::cs_main);
    return m_have_pruned && !(block.nStatus & BLOCK_HAVE_DATA) && (block.nTx > 0);
}

const CBlockIndex& BlockManager::GetFirstBlock(const CBlockIndex& upper_block, uint32_t status_mask, const CBlockIndex* lower_block) const
{
    AssertLockHeld(::cs_main);
    const CBlockIndex* last_block = &upper_block;
    assert((last_block->nStatus & status_mask) == status_mask); // 'upper_block' must satisfy the status mask
    while (last_block->pprev && ((last_block->pprev->nStatus & status_mask) == status_mask)) {
        if (lower_block) {
            // Return if we reached the lower_block
            if (last_block == lower_block) return *lower_block;
            // if range was surpassed, means that 'lower_block' is not part of the 'upper_block' chain
            // and so far this is not allowed.
            assert(last_block->nHeight >= lower_block->nHeight);
        }
        last_block = last_block->pprev;
    }
    assert(last_block != nullptr);
    return *last_block;
}

bool BlockManager::CheckBlockDataAvailability(const CBlockIndex& upper_block, const CBlockIndex& lower_block, BlockStatus block_status)
{
    if (!(upper_block.nStatus & block_status)) return false;
    const auto& first_block = GetFirstBlock(upper_block, block_status, &lower_block);
    // Special case: the genesis block has no undo data
    if (block_status & BLOCK_HAVE_UNDO && lower_block.nHeight == 0 && first_block.nHeight == 1) {
        // This might indicate missing data, or it could simply reflect the expected absence of undo data for the genesis block.
        // To distinguish between the two, check if all required block data *except* undo is available up to the genesis block.
        BlockStatus flags{block_status & ~BLOCK_HAVE_UNDO};
        return first_block.pprev && first_block.pprev->nStatus & flags;
    }
    return &first_block == &lower_block;
}

// If we're using -prune with -reindex, then delete block files that will be ignored by the
// reindex.  Since reindexing works by starting at block file 0 and looping until a blockfile
// is missing, do the same here to delete any later block files after a gap.  Also delete all
// rev files since they'll be rewritten by the reindex anyway.  This ensures that m_blockfile_info
// is in sync with what's actually on disk by the time we start downloading, so that pruning
// works correctly.
void BlockManager::CleanupBlockRevFiles() const
{
    std::map<std::string, fs::path> mapBlockFiles;

    // Glob all blk?????.dat and rev?????.dat files from the blocks directory.
    // Remove the rev files immediately and insert the blk file paths into an
    // ordered map keyed by block file index.
    LogInfo("Removing unusable blk?????.dat and rev?????.dat files for -reindex with -prune");
    for (fs::directory_iterator it(m_opts.blocks_dir); it != fs::directory_iterator(); it++) {
        const std::string path = fs::PathToString(it->path().filename());
        if (fs::is_regular_file(*it) &&
            path.length() == 12 &&
            path.ends_with(".dat"))
        {
            if (path.starts_with("blk")) {
                mapBlockFiles[path.substr(3, 5)] = it->path();
            } else if (path.starts_with("rev")) {
                remove(it->path());
            }
        }
    }

    // Remove all block files that aren't part of a contiguous set starting at
    // zero by walking the ordered map (keys are block file indices) by
    // keeping a separate counter.  Once we hit a gap (or if 0 doesn't exist)
    // start removing block files.
    int nContigCounter = 0;
    for (const std::pair<const std::string, fs::path>& item : mapBlockFiles) {
        if (LocaleIndependentAtoi<int>(item.first) == nContigCounter) {
            nContigCounter++;
            continue;
        }
        remove(item.second);
    }
}

CBlockFileInfo* BlockManager::GetBlockFileInfo(size_t n)
{
    LOCK(cs_LastBlockFile);

    return &m_blockfile_info.at(n);
}

bool BlockManager::ReadBlockUndo(CBlockUndo& blockundo, const CBlockIndex& index) const
{
    const FlatFilePos pos{WITH_LOCK(::cs_main, return index.GetUndoPos())};

    // Open history file to read
    AutoFile file{OpenUndoFile(pos, true)};
    if (file.IsNull()) {
        LogError("OpenUndoFile failed for %s while reading block undo", pos.ToString());
        return false;
    }
    BufferedReader filein{std::move(file)};

    try {
        // Read block
        HashVerifier verifier{filein}; // Use HashVerifier, as reserializing may lose data, c.f. commit d3424243

        verifier << index.pprev->GetBlockHash();
        verifier >> blockundo;

        uint256 hashChecksum;
        filein >> hashChecksum;

        // Verify checksum
        if (hashChecksum != verifier.GetHash()) {
            LogError("Checksum mismatch at %s while reading block undo", pos.ToString());
            return false;
        }
    } catch (const std::exception& e) {
        LogError("Deserialize or I/O error - %s at %s while reading block undo", e.what(), pos.ToString());
        return false;
    }

    return true;
}

bool BlockManager::FlushUndoFile(int block_file, bool finalize)
{
    bool closed{true};
#if defined(WIN32) || defined(__APPLE__)
    LOCK(cs_LastBlockFile);
    closed = m_undo_writer.Close(block_file);
#endif
    FlatFilePos undo_pos_old(block_file, m_blockfile_info[block_file].nUndoSize);
    if (!m_undo_file_seq.Flush(undo_pos_old, finalize) || !closed) {
#if defined(__APPLE__) && defined(__x86_64__)
        m_undo_writer.RecordError();
#endif
        m_opts.notifications.flushError(_("Flushing undo file to disk failed. This is likely the result of an I/O error."));
        return false;
    }
    return true;
}

bool BlockManager::FlushBlockFile(int blockfile_num, bool fFinalize, bool finalize_undo)
{
    bool success = true;
    LOCK(cs_LastBlockFile);

    if (m_blockfile_info.size() < 1) {
        // Return if we haven't loaded any blockfiles yet. This happens during
        // chainstate init, when we call ChainstateManager::MaybeRebalanceCaches() (which
        // then calls FlushStateToDisk()), resulting in a call to this function before we
        // have populated `m_blockfile_info` via LoadBlockIndexDB().
        return true;
    }
    assert(static_cast<int>(m_blockfile_info.size()) > blockfile_num);

    FlatFilePos block_pos_old(blockfile_num, m_blockfile_info[blockfile_num].nSize);
    bool closed{true};
#if defined(WIN32) || defined(__APPLE__)
    closed = m_block_writer.Close(blockfile_num);
#endif
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    if (fFinalize) CloseBlockReadStream(blockfile_num);
#endif
    if (!m_block_file_seq.Flush(block_pos_old, fFinalize) || !closed) {
#if defined(__APPLE__) && defined(__x86_64__)
        m_block_writer.RecordError();
#endif
        m_opts.notifications.flushError(_("Flushing block file to disk failed. This is likely the result of an I/O error."));
        success = false;
    }
    // we do not always flush the undo file, as the chain tip may be lagging behind the incoming blocks,
    // e.g. during IBD or a sync after a node going offline
    if (!fFinalize || finalize_undo) {
        if (!FlushUndoFile(blockfile_num, finalize_undo)) {
            success = false;
        }
    }
    return success;
}

BlockfileType BlockManager::BlockfileTypeForHeight(int height)
{
    if (!m_snapshot_height) {
        return BlockfileType::NORMAL;
    }
    return (height >= *m_snapshot_height) ? BlockfileType::ASSUMED : BlockfileType::NORMAL;
}

bool BlockManager::FlushChainstateBlockFile(int tip_height)
{
    LOCK(cs_LastBlockFile);
    auto& cursor = m_blockfile_cursors[BlockfileTypeForHeight(tip_height)];
    // If the cursor does not exist, it means an assumeutxo snapshot is loaded,
    // but no blocks past the snapshot height have been written yet, so there
    // is no data associated with the chainstate, and it is safe not to flush.
    if (cursor) {
        return FlushBlockFile(cursor->file_num, /*fFinalize=*/false, /*finalize_undo=*/false);
    }
    // No need to log warnings in this case.
    return true;
}

uint64_t BlockManager::CalculateCurrentUsage()
{
    LOCK(cs_LastBlockFile);

    uint64_t retval = 0;
    for (const CBlockFileInfo& file : m_blockfile_info) {
        retval += file.nSize + file.nUndoSize;
    }
    return retval;
}

void BlockManager::UnlinkPrunedFiles(const std::set<int>& setFilesToPrune) const
{
#if defined(WIN32) || defined(__APPLE__)
    LOCK(cs_LastBlockFile);
#endif
    std::error_code ec;
    for (std::set<int>::iterator it = setFilesToPrune.begin(); it != setFilesToPrune.end(); ++it) {
#if defined(WIN32) || defined(__APPLE__)
        const bool block_closed{m_block_writer.Close(*it)};
        const bool undo_closed{m_undo_writer.Close(*it)};
        if (!block_closed || !undo_closed) {
#if defined(__APPLE__) && defined(__x86_64__)
            throw std::runtime_error("Failed to flush block data before pruning");
#else
            continue;
#endif
        }
#endif
#ifdef __APPLE__
        if (m_block_read_file_num == *it) m_block_read_file.reset();
#endif
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
        CloseBlockReadStream(*it);
#endif
        FlatFilePos pos(*it, 0);
        const bool removed_blockfile{fs::remove(m_block_file_seq.FileName(pos), ec)};
        const bool removed_undofile{fs::remove(m_undo_file_seq.FileName(pos), ec)};
        if (removed_blockfile || removed_undofile) {
            LogDebug(BCLog::BLOCKSTORAGE, "Prune: %s deleted blk/rev (%05u)\n", __func__, *it);
        }
    }
}

#if defined(WIN32) || defined(__APPLE__)
BlockManager::WriteFileCache::~WriteFileCache()
{
    (void)Close();
}

#if defined(__APPLE__) && defined(__x86_64__)
void BlockManager::WriteFileCache::RecordError()
{
    if (!m_write_error) m_write_error = errno ? errno : EIO;
    errno = m_write_error;
}

bool BlockManager::WriteFileCache::Flush(int file_num, bool commit)
{
    if (m_write_error) {
        errno = m_write_error;
        return false;
    }
    if (!m_file || (file_num != -1 && file_num != m_file_num)) return true;
    if (std::ferror(m_file) || (m_pending_bytes && std::fflush(m_file) != 0)) {
        RecordError();
        return false;
    }
    m_pending_bytes = 0;
    if (commit && m_needs_commit) {
        if (!FileCommit(m_file)) {
            RecordError();
            return false;
        }
        m_needs_commit = false;
    }
    return true;
}

void BlockManager::WriteFileCache::Abort(AutoFile& file)
{
    // A failed serialization may already have attempted to flush earlier records.
    // Reclaim the stream before unwinding so the failure cannot be forgotten.
    RecordError();
    assert(!m_file);
    m_file = file.release();
    (void)Close();
}
#endif

bool BlockManager::WriteFileCache::Close(int file_num)
{
#if defined(__APPLE__) && defined(__x86_64__)
    if (!m_file || (file_num != -1 && file_num != m_file_num)) return !m_write_error;
    bool success{Flush(file_num, /*commit=*/true)};
    if (std::fclose(std::exchange(m_file, nullptr)) != 0) {
        RecordError();
        success = false;
    }
    m_file_pos.reset();
    m_pending_bytes = 0;
    m_needs_commit = false;
    return success && !m_write_error;
#else
    if (!m_file || (file_num != -1 && file_num != m_file_num)) return true;
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    m_file_pos.reset();
#endif
    if (std::fclose(std::exchange(m_file, nullptr)) != 0) {
        LogError("Failed to close cached block storage file %05d: %s", m_file_num, SysErrorString(errno));
        return false;
    }
    return true;
#endif
}

AutoFile BlockManager::WriteFileCache::Open(const FlatFileSeq& sequence, const FlatFilePos& pos, const Obfuscation& obfuscation)
{
#if defined(__APPLE__) && defined(__x86_64__)
    if (m_write_error) {
        errno = m_write_error;
        return AutoFile{nullptr};
    }
#endif
    if (m_file && pos.nFile == m_file_num && !CachedBlockFileMatchesPath(m_file, sequence.FileName(pos))) {
        if (!Close()) return AutoFile{nullptr};
    }
    if (m_file && pos.nFile == m_file_num) {
#if defined(__APPLE__) || (defined(WIN32) && (defined(__x86_64__) || defined(_M_X64)))
        // Reuse the current writer position when appending contiguously.
        if (m_file_pos && *m_file_pos == pos.nPos) {
            return AutoFile{std::exchange(m_file, nullptr), obfuscation, *m_file_pos};
        }
#endif
#if defined(__APPLE__) && defined(__x86_64__)
        if (!Flush()) return AutoFile{nullptr};
#endif
        // Use the absolute offset so AutoFile starts with the correct XOR position.
        if (std::fseek(m_file, pos.nPos, SEEK_SET) == 0) {
#if defined(__APPLE__) && defined(__x86_64__)
            m_file_pos = pos.nPos;
#endif
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
            return AutoFile{std::exchange(m_file, nullptr), obfuscation, pos.nPos};
#else
            return AutoFile{std::exchange(m_file, nullptr), obfuscation};
#endif
        }
#if defined(__APPLE__) && defined(__x86_64__)
        RecordError();
#endif
        LogError("Failed to seek cached block storage file to %s: %s", pos.ToString(), SysErrorString(errno));
        (void)Close();
        return AutoFile{nullptr};
    }
    if (!Close()) return AutoFile{nullptr};
#if defined(__APPLE__) && defined(__x86_64__)
    m_file_pos = pos.nPos;
    if (!m_stdio_buffer) m_stdio_buffer = std::make_unique_for_overwrite<char[]>(MAX_PENDING_BYTES);
    auto* opened{sequence.Open(pos, /*read_only=*/false, {m_stdio_buffer.get(), MAX_PENDING_BYTES})};
    if (!opened) RecordError();
    return AutoFile{opened, obfuscation};
#elif defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    auto* opened{sequence.Open(pos)};
    if (!opened) return AutoFile{nullptr};
    return AutoFile{opened, obfuscation, pos.nPos};
#else
    return AutoFile{sequence.Open(pos), obfuscation};
#endif
}

bool BlockManager::WriteFileCache::Keep(AutoFile& file, int file_num)
{
    assert(!m_file);
#if defined(__APPLE__) && defined(__x86_64__)
    const auto next_pos{file.GetPosition()};
    const uint64_t added{next_pos && m_file_pos && *next_pos >= *m_file_pos ?
        static_cast<uint64_t>(*next_pos - *m_file_pos) : MAX_PENDING_BYTES};
    m_pending_bytes += std::min<uint64_t>(added, MAX_PENDING_BYTES - m_pending_bytes);
    m_needs_commit = true;
#endif
#ifdef __APPLE__
    m_file_pos = file.GetPosition();
#elif defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    const auto next_pos{file.GetPosition()};
#endif
    m_file = file.release();
    m_file_num = file_num;
#if defined(__APPLE__) && defined(__x86_64__)
    if (std::ferror(m_file)) RecordError();
    // Completed records must also be visible to independent file readers.
    // Retain the handle and cursor; durable commits stay at existing flush points.
    return Flush();
#else
    // Publish bytes to other handles before exposing the record's index.
    // The block manager still commits them to disk at the usual flush points.
    if (std::fflush(m_file) == 0) {
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
        m_file_pos = next_pos;
#endif
        return true;
    }
    const int write_error{errno};
    (void)Close();
    errno = write_error;
    return false;
#endif
}
#endif

AutoFile BlockManager::OpenBlockFile(const FlatFilePos& pos, bool fReadOnly) const
{
#if defined(__APPLE__) && defined(__x86_64__)
    if (fReadOnly) {
        LOCK(cs_LastBlockFile);
        if (!m_block_writer.Flush(pos.nFile)) {
            m_opts.notifications.fatalError(_("Failed to flush buffered block data before reading."));
            return AutoFile{nullptr};
        }
    }
#endif
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    if (!fReadOnly) {
        LOCK(cs_LastBlockFile);
        auto* opened{m_block_file_seq.Open(pos, fReadOnly)};
        if (opened) {
            // The returned writable handle can outlive this lock and overwrite
            // existing records. Future reads must go directly to the file.
            CloseBlockReadStream(pos.nFile);
            m_block_read_ahead_enabled = false;
            m_block_read_ahead_size = 0;
        }
        return AutoFile{opened, m_obfuscation};
    }
#endif
    return AutoFile{m_block_file_seq.Open(pos, fReadOnly), m_obfuscation};
}

/** Open an undo file (rev?????.dat) */
AutoFile BlockManager::OpenUndoFile(const FlatFilePos& pos, bool fReadOnly) const
{
#if defined(__APPLE__) && defined(__x86_64__)
    if (fReadOnly) {
        LOCK(cs_LastBlockFile);
        if (!m_undo_writer.Flush(pos.nFile)) {
            m_opts.notifications.fatalError(_("Failed to flush buffered undo data before reading."));
            return AutoFile{nullptr};
        }
    }
#endif
    return AutoFile{m_undo_file_seq.Open(pos, fReadOnly), m_obfuscation};
}

fs::path BlockManager::GetBlockPosFilename(const FlatFilePos& pos) const
{
    return m_block_file_seq.FileName(pos);
}

FlatFilePos BlockManager::FindNextBlockPos(unsigned int nAddSize, unsigned int nHeight, uint64_t nTime)
{
    LOCK(cs_LastBlockFile);

    const BlockfileType chain_type = BlockfileTypeForHeight(nHeight);

    if (!m_blockfile_cursors[chain_type]) {
        // If a snapshot is loaded during runtime, we may not have initialized this cursor yet.
        assert(chain_type == BlockfileType::ASSUMED);
        const auto new_cursor = BlockfileCursor{this->MaxBlockfileNum() + 1};
        m_blockfile_cursors[chain_type] = new_cursor;
        LogDebug(BCLog::BLOCKSTORAGE, "[%s] initializing blockfile cursor to %s\n", chain_type, new_cursor);
    }
    const int last_blockfile = m_blockfile_cursors[chain_type]->file_num;

    int nFile = last_blockfile;
    if (static_cast<int>(m_blockfile_info.size()) <= nFile) {
        m_blockfile_info.resize(nFile + 1);
    }

    bool finalize_undo = false;
    unsigned int max_blockfile_size{MAX_BLOCKFILE_SIZE};
    // Use smaller blockfiles in test-only -fastprune mode - but avoid
    // the possibility of having a block not fit into the block file.
    if (m_opts.fast_prune) {
        max_blockfile_size = 0x10000; // 64kiB
        if (nAddSize >= max_blockfile_size) {
            // dynamically adjust the blockfile size to be larger than the added size
            max_blockfile_size = nAddSize + 1;
        }
    }
    assert(nAddSize < max_blockfile_size);

    while (m_blockfile_info[nFile].nSize + nAddSize >= max_blockfile_size) {
        // when the undo file is keeping up with the block file, we want to flush it explicitly
        // when it is lagging behind (more blocks arrive than are being connected), we let the
        // undo block write case handle it
        finalize_undo = (static_cast<int>(m_blockfile_info[nFile].nHeightLast) ==
                         Assert(m_blockfile_cursors[chain_type])->undo_height);

        // Try the next unclaimed blockfile number
        nFile = this->MaxBlockfileNum() + 1;
        // Set to increment MaxBlockfileNum() for next iteration
        m_blockfile_cursors[chain_type] = BlockfileCursor{nFile};

        if (static_cast<int>(m_blockfile_info.size()) <= nFile) {
            m_blockfile_info.resize(nFile + 1);
        }
    }
    FlatFilePos pos;
    pos.nFile = nFile;
    pos.nPos = m_blockfile_info[nFile].nSize;

    if (nFile != last_blockfile) {
        LogDebug(BCLog::BLOCKSTORAGE, "Leaving block file %i: %s (onto %i) (height %i)\n",
                 last_blockfile, m_blockfile_info[last_blockfile].ToString(), nFile, nHeight);

        // Do not propagate the return code. The flush concerns a previous block
        // and undo file that has already been written to. If a flush fails
        // here, and we crash, there is no expected additional block data
        // inconsistency arising from the flush failure here. However, the undo
        // data may be inconsistent after a crash if the flush is called during
        // a reindex. A flush error might also leave some of the data files
        // untrimmed.
        if (!FlushBlockFile(last_blockfile, /*fFinalize=*/true, finalize_undo)) {
            LogWarning(
                          "Failed to flush previous block file %05i (finalize=1, finalize_undo=%i) before opening new block file %05i\n",
                          last_blockfile, finalize_undo, nFile);
#if defined(__APPLE__) && defined(__x86_64__)
            m_opts.notifications.fatalError(_("Failed to flush block data before opening a new block file."));
            return {};
#endif
        }
        // No undo data yet in the new file, so reset our undo-height tracking.
        m_blockfile_cursors[chain_type] = BlockfileCursor{nFile};
    }

    m_blockfile_info[nFile].AddBlock(nHeight, nTime);
    m_blockfile_info[nFile].nSize += nAddSize;

    bool out_of_space;
    size_t bytes_allocated = m_block_file_seq.Allocate(pos, nAddSize, out_of_space);
    if (out_of_space) {
        m_opts.notifications.fatalError(_("Disk space is too low!"));
        return {};
    }
    if (bytes_allocated != 0 && IsPruneMode()) {
        m_check_for_pruning = true;
    }

    m_dirty_fileinfo.insert(nFile);
    return pos;
}

void BlockManager::UpdateBlockInfo(const CBlock& block, unsigned int nHeight, const FlatFilePos& pos)
{
    LOCK(cs_LastBlockFile);

    // Update the cursor so it points to the last file.
    const BlockfileType chain_type{BlockfileTypeForHeight(nHeight)};
    auto& cursor{m_blockfile_cursors[chain_type]};
    if (!cursor || cursor->file_num < pos.nFile) {
        m_blockfile_cursors[chain_type] = BlockfileCursor{pos.nFile};
    }

    // Update the file information with the current block.
    const unsigned int added_size = ::GetSerializeSize(TX_WITH_WITNESS(block));
    const int nFile = pos.nFile;
    if (static_cast<int>(m_blockfile_info.size()) <= nFile) {
        m_blockfile_info.resize(nFile + 1);
    }
    m_blockfile_info[nFile].AddBlock(nHeight, block.GetBlockTime());
    m_blockfile_info[nFile].nSize = std::max(pos.nPos + added_size, m_blockfile_info[nFile].nSize);
    m_dirty_fileinfo.insert(nFile);
}

bool BlockManager::FindUndoPos(BlockValidationState& state, int nFile, FlatFilePos& pos, unsigned int nAddSize)
{
    pos.nFile = nFile;

    LOCK(cs_LastBlockFile);

    pos.nPos = m_blockfile_info[nFile].nUndoSize;
    m_blockfile_info[nFile].nUndoSize += nAddSize;
    m_dirty_fileinfo.insert(nFile);

    bool out_of_space;
    size_t bytes_allocated = m_undo_file_seq.Allocate(pos, nAddSize, out_of_space);
    if (out_of_space) {
        return FatalError(m_opts.notifications, state, _("Disk space is too low!"));
    }
    if (bytes_allocated != 0 && IsPruneMode()) {
        m_check_for_pruning = true;
    }

    return true;
}

bool BlockManager::WriteBlockUndo(const CBlockUndo& blockundo, BlockValidationState& state, CBlockIndex& block)
{
    AssertLockHeld(::cs_main);
    const BlockfileType type = BlockfileTypeForHeight(block.nHeight);
#if defined(WIN32) || defined(__APPLE__)
    LOCK(cs_LastBlockFile);
    auto& cursor = *Assert(m_blockfile_cursors[type]);
#else
    auto& cursor = *Assert(WITH_LOCK(cs_LastBlockFile, return m_blockfile_cursors[type]));
#endif

    // Write undo information to disk
    if (block.GetUndoPos().IsNull()) {
        FlatFilePos pos;
        const auto blockundo_size{static_cast<uint32_t>(GetSerializeSize(blockundo))};
        if (!FindUndoPos(state, block.nFile, pos, blockundo_size + UNDO_DATA_DISK_OVERHEAD)) {
            LogError("FindUndoPos failed for %s while writing block undo", pos.ToString());
            return false;
        }

        // Open history file to append
#if defined(WIN32) || defined(__APPLE__)
        AutoFile file{m_undo_writer.Open(m_undo_file_seq, pos, m_obfuscation)};
#else
        AutoFile file{OpenUndoFile(pos)};
#endif
        if (file.IsNull()) {
            LogError("OpenUndoFile failed for %s while writing block undo", pos.ToString());
            return FatalError(m_opts.notifications, state, _("Failed to write undo data."));
        }
#if defined(__APPLE__) && defined(__x86_64__)
        try
#endif
        {
#if defined(__APPLE__) || (defined(WIN32) && (defined(__x86_64__) || defined(_M_X64)))
            // A spare byte keeps smaller records on the scope-exit flush path.
            BufferedWriter fileout{file, std::min<size_t>(size_t{blockundo_size} + UNDO_DATA_DISK_OVERHEAD + 1, 64 * 1024)};
#else
            BufferedWriter fileout{file};
#endif

            // Write index header
            fileout << GetParams().MessageStart() << blockundo_size;
            pos.nPos += STORAGE_HEADER_BYTES;
            {
                // Calculate checksum
                HashWriter hasher{};
                hasher << block.pprev->GetBlockHash() << blockundo;
                // Write undo data & checksum
                fileout << blockundo << hasher.GetHash();
            }
#if defined(__APPLE__) && defined(__x86_64__)
            fileout.flush();
#endif
            // BufferedWriter will flush pending data to file when fileout goes out of scope.
        }

#if defined(__APPLE__) && defined(__x86_64__)
        catch (...) {
            m_undo_writer.Abort(file);
            throw;
        }
#endif

#if defined(WIN32) || defined(__APPLE__)
        if (!m_opts.keep_block_files_open) {
            if (file.fclose() != 0) {
                LogError("Failed to close block undo file %s: %s", pos.ToString(), SysErrorString(errno));
                return FatalError(m_opts.notifications, state, _("Failed to close block undo file."));
            }
        } else
#endif
#if defined(WIN32) || defined(__APPLE__)
        if (!m_undo_writer.Keep(file, pos.nFile)) {
            LogError("Failed to flush block undo file %s: %s", pos.ToString(), SysErrorString(errno));
            return FatalError(m_opts.notifications, state, _("Failed to write undo data."));
        }
#else
        // Make sure that the file is closed before we call `FlushUndoFile`.
        if (file.fclose() != 0) {
            LogError("Failed to close block undo file %s: %s", pos.ToString(), SysErrorString(errno));
            return FatalError(m_opts.notifications, state, _("Failed to close block undo file."));
        }
#endif

        // rev files are written in block height order, whereas blk files are written as blocks come in (often out of order)
        // we want to flush the rev (undo) file once we've written the last block, which is indicated by the last height
        // in the block file info as below; note that this does not catch the case where the undo writes are keeping up
        // with the block writes (usually when a synced up node is getting newly mined blocks) -- this case is caught in
        // the FindNextBlockPos function
        if (pos.nFile < cursor.file_num && static_cast<uint32_t>(block.nHeight) == m_blockfile_info[pos.nFile].nHeightLast) {
            // Do not propagate the return code, a failed flush here should not
            // be an indication for a failed write. If it were propagated here,
            // the caller would assume the undo data not to be written, when in
            // fact it is. Note though, that a failed flush might leave the data
            // file untrimmed.
            if (!FlushUndoFile(pos.nFile, true)) {
                LogWarning("Failed to flush undo file %05i\n", pos.nFile);
#if defined(__APPLE__) && defined(__x86_64__)
                return FatalError(m_opts.notifications, state, _("Failed to flush undo data."));
#endif
            }
        } else if (pos.nFile == cursor.file_num && block.nHeight > cursor.undo_height) {
            cursor.undo_height = block.nHeight;
        }
        // update nUndoPos in block index
        block.nUndoPos = pos.nPos;
        block.nStatus |= BLOCK_HAVE_UNDO;
        m_dirty_blockindex.insert(&block);
    }

    return true;
}

bool BlockManager::ReadBlock(CBlock& block, const FlatFilePos& pos, const std::optional<uint256>& expected_hash) const
{
    block.SetNull();

    // Open history file to read
    const auto block_data{ReadRawBlock(pos)};
    if (!block_data) {
        return false;
    }

    try {
        // Read block
        SpanReader{*block_data} >> TX_WITH_WITNESS(block);
    } catch (const std::exception& e) {
        LogError("Deserialize or I/O error - %s at %s while reading block", e.what(), pos.ToString());
        return false;
    }

    const auto block_hash{block.GetHash()};

    // Check the header
    if (!CheckBlockProofOfWork(block, GetConsensus())) {
        LogError("Errors in block header at %s while reading block", pos.ToString());
        return false;
    }

    // Signet only: check block solution
    if (GetConsensus().signet_blocks && !CheckSignetBlockSolution(block, GetConsensus())) {
        LogError("Errors in block solution at %s while reading block", pos.ToString());
        return false;
    }

    if (expected_hash && block_hash != *expected_hash) {
        LogError("GetHash() doesn't match index at %s while reading block (%s != %s)",
                 pos.ToString(), block_hash.ToString(), expected_hash->ToString());
        return false;
    }

    return true;
}

void BlockManager::CacheKnownBlockProof(const CBlockIndex& index) const
{
    AssertLockHeld(::cs_main);
    if (!GetConsensus().fYespowerSugar) return;
    bool stored_evidence{false};
    if (!index.HasCurrentProcessYespowerEvidence()) {
        const auto header{index.GetBlockHeader()};
        if (IsBlockProofCached(header)) return;
        // Headers without current-process evidence were loaded at startup. The background scan
        // confirms the evidence of all of them. Before it has finished, read that of this header.
        stored_evidence = m_historical_pow.state == kernel::HistoricalPoWStats::COMPLETE ||
            m_block_tree_db->HasYespowerEvidence(header, GetConsensus());
    }
    CacheVerifiedBlockIndexProof(index, GetConsensus(), stored_evidence);
}

bool BlockManager::ReadBlock(CBlock& block, const CBlockIndex& index) const
{
    FlatFilePos block_pos;
    {
        LOCK(cs_main);
        CacheKnownBlockProof(index);
        block_pos = index.GetBlockPos();
    }
    return ReadBlock(block, block_pos, index.GetBlockHash());
}

#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
void BlockManager::CloseBlockReadStream(int file_num) const
{
    AssertLockHeld(cs_LastBlockFile);
    if (file_num == -1 || file_num == m_block_read_stream_num) {
        m_block_read_stream.reset();
        m_block_read_stream_num = -1;
        m_block_read_stream_offset = 0;
        m_block_read_handle_offset = 0;
        m_block_read_ahead_size = 0;
    }
}
#endif

BlockManager::ReadRawBlockResult BlockManager::ReadRawBlock(const FlatFilePos& pos, std::optional<std::pair<size_t, size_t>> block_part) const
{
    if (pos.nPos < STORAGE_HEADER_BYTES) {
        // If nPos is less than STORAGE_HEADER_BYTES, we can't read the header that precedes the block data
        // This would cause an unsigned integer underflow when trying to position the file cursor
        // This can happen after pruning or default constructed positions
        LogError("Failed for %s while reading raw block storage header", pos.ToString());
        return util::Unexpected{ReadRawError::IO};
    }
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    LOCK(cs_LastBlockFile);
    if (m_block_read_stream && m_block_read_stream_num == pos.nFile &&
        !CachedBlockFileMatchesPath(m_block_read_stream.get(), m_block_file_seq.FileName(pos))) CloseBlockReadStream();
    if (!m_block_read_stream || m_block_read_stream_num != pos.nFile) {
        CloseBlockReadStream();
        m_block_read_stream.reset(m_block_file_seq.Open({pos.nFile, 0}, /*read_only=*/true));
        if (!m_block_read_stream) {
            LogError("OpenBlockFile failed for %s while reading raw block", pos.ToString());
            return util::Unexpected{ReadRawError::IO};
        }
        m_block_read_stream_num = pos.nFile;
    }
    try {
        auto result{ReadRawBlockImpl(pos, block_part)};
        if (!m_opts.keep_block_files_open || (!result && result.error() == ReadRawError::IO)) CloseBlockReadStream();
        return result;
    } catch (...) {
        if (!m_opts.keep_block_files_open) CloseBlockReadStream();
        throw;
    }
}

// Windows supplies its retained stream to the common raw record parser.
// Other platforms continue directly into this body from ReadRawBlock.
BlockManager::ReadRawBlockResult BlockManager::ReadRawBlockImpl(const FlatFilePos& pos,
    std::optional<std::pair<size_t, size_t>> block_part) const
{
#endif
#ifdef __APPLE__
    std::shared_ptr<std::FILE> read_handle;
    {
        LOCK(cs_LastBlockFile);
#if defined(__x86_64__)
        if (!m_block_writer.Flush(pos.nFile)) {
            m_opts.notifications.fatalError(_("Failed to flush buffered block data before reading."));
            return util::Unexpected{ReadRawError::IO};
        }
#endif
        if (m_block_read_file && m_block_read_file_num == pos.nFile &&
            !CachedBlockFileMatchesPath(m_block_read_file.get(), m_block_file_seq.FileName(pos))) m_block_read_file.reset();
        if (!m_block_read_file || m_block_read_file_num != pos.nFile) {
            auto* opened{m_block_file_seq.Open({pos.nFile, 0}, /*read_only=*/true)};
            if (!opened) {
                LogError("OpenBlockFile failed for %s while reading raw block", pos.ToString());
                return util::Unexpected{ReadRawError::IO};
            }
            m_block_read_file.reset(opened, [](std::FILE* stream) {
                if (std::fclose(stream) != 0) {
                    LogError("Failed to close cached block reader: %s", SysErrorString(errno));
                }
            });
            m_block_read_file_num = pos.nFile;
        }
        read_handle = m_block_read_file;
        if (!m_opts.keep_block_files_open) m_block_read_file.reset();
    }

    const int fd{::fileno(read_handle.get())};
    off_t read_offset{pos.nPos - STORAGE_HEADER_BYTES};
    const auto read_bytes = [&](std::span<std::byte> dst) {
        // Positional reads leave the cached stream cursor untouched and see
        // newly flushed records without stale stdio read-ahead.
        auto remaining = dst;
        while (!remaining.empty()) {
            const ssize_t count{::pread(fd, remaining.data(), remaining.size(),
                read_offset + static_cast<off_t>(dst.size() - remaining.size()))};
            if (count < 0) {
                if (errno == EINTR) continue;
                throw std::ios_base::failure("pread failed: " + SysErrorString(errno));
            }
            if (count == 0) throw std::ios_base::failure("Unexpected end of block file");
            remaining = remaining.subspan(static_cast<size_t>(count));
        }
        m_obfuscation(dst, read_offset);
        read_offset += static_cast<off_t>(dst.size());
    };
#elif defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    AssertLockHeld(cs_LastBlockFile);
    const int fd{::_fileno(m_block_read_stream.get())};
    const HANDLE handle{fd >= 0 ? reinterpret_cast<HANDLE>(::_get_osfhandle(fd)) : INVALID_HANDLE_VALUE};
    if (handle == INVALID_HANDLE_VALUE) {
        LogError("Failed to obtain the raw block read handle for %s", pos.ToString());
        return util::Unexpected{ReadRawError::IO};
    }
    // FILE owns the handle. Read directly through Windows so the CRT cannot
    // retain bytes from a preallocated range that was written later.
    // A first, nonadjacent, or partial read only requests its own bytes.
    const bool prefetch_sequential{m_block_read_ahead_enabled && !block_part &&
        m_block_read_stream_offset > 0 && m_block_read_stream_offset == pos.nPos - STORAGE_HEADER_BYTES};
    const int64_t written_end{pos.nFile >= 0 && static_cast<size_t>(pos.nFile) < m_blockfile_info.size()
        ? m_blockfile_info[static_cast<size_t>(pos.nFile)].nSize : 0};
    if (m_block_read_ahead_start + static_cast<int64_t>(m_block_read_ahead_size) > written_end) {
        m_block_read_ahead_size = 0;
    }
    const auto seek_handle = [&](int64_t offset) EXCLUSIVE_LOCKS_REQUIRED(cs_LastBlockFile) {
        if (m_block_read_handle_offset == offset) return true;
        LARGE_INTEGER target{};
        target.QuadPart = offset;
        const bool success{::SetFilePointerEx(handle, target, nullptr, FILE_BEGIN) != 0};
        m_block_read_handle_offset = success ? offset : -1;
        return success;
    };
    const auto read_handle = [&](std::span<std::byte> output, DWORD& count) EXCLUSIVE_LOCKS_REQUIRED(cs_LastBlockFile) {
        static_assert(MAX_SIZE <= std::numeric_limits<DWORD>::max());
        if (!::ReadFile(handle, output.data(), static_cast<DWORD>(output.size()), &count, nullptr)) {
            m_block_read_handle_offset = -1;
            return false;
        }
        m_block_read_handle_offset += count;
        return true;
    };
    const auto seek_cached = [&](int64_t offset) EXCLUSIVE_LOCKS_REQUIRED(cs_LastBlockFile) {
        m_block_read_stream_offset = offset;
    };
    const auto copy_ahead = [&](std::span<std::byte> output) EXCLUSIVE_LOCKS_REQUIRED(cs_LastBlockFile) {
        const int64_t offset{m_block_read_stream_offset - m_block_read_ahead_start};
        if (!m_block_read_ahead_enabled || offset < 0 || static_cast<uint64_t>(offset) >= m_block_read_ahead_size) {
            return output;
        }
        const size_t start{static_cast<size_t>(offset)};
        const size_t count{std::min(output.size(), m_block_read_ahead_size - start)};
        std::copy_n(m_block_read_ahead.data() + start, count, output.data());
        m_block_read_stream_offset += static_cast<int64_t>(count);
        return output.subspan(count);
    };
    const auto read_cached = [&](std::span<std::byte> dst) EXCLUSIVE_LOCKS_REQUIRED(cs_LastBlockFile) {
        const int64_t start{m_block_read_stream_offset};
        auto remaining{copy_ahead(dst)};
        const int64_t unread_written{written_end - m_block_read_stream_offset};
        if (prefetch_sequential && !remaining.empty() && unread_written > 0) {
            const size_t prefetch{std::min(m_block_read_ahead.size(), static_cast<size_t>(unread_written))};
            if (prefetch > remaining.size() && seek_handle(m_block_read_stream_offset)) {
                DWORD count{};
                m_block_read_ahead_size = 0;
                if (read_handle(std::span{m_block_read_ahead}.first(prefetch), count) && count != 0) {
                    m_block_read_ahead_start = m_block_read_stream_offset;
                    m_block_read_ahead_size = count;
                    remaining = copy_ahead(remaining);
                }
            }
        }
        // A speculative read can fail even when the requested bytes are present.
        // Continue at the first requested byte not already copied.
        if (!remaining.empty() && !seek_handle(m_block_read_stream_offset)) {
            throw std::ios_base::failure("SetFilePointerEx failed: " + Win32ErrorString(::GetLastError()));
        }
        while (!remaining.empty()) {
            DWORD count{};
            if (!read_handle(remaining, count)) {
                throw std::ios_base::failure("ReadFile failed: " + Win32ErrorString(::GetLastError()));
            }
            if (count == 0) throw std::ios_base::failure("Unexpected end of block file");
            remaining = remaining.subspan(count);
            m_block_read_stream_offset += count;
        }
        m_obfuscation(dst, start);
    };
#else
    AutoFile filein{OpenBlockFile({pos.nFile, pos.nPos - STORAGE_HEADER_BYTES}, /*fReadOnly=*/true)};
    if (filein.IsNull()) {
        LogError("OpenBlockFile failed for %s while reading raw block", pos.ToString());
        return util::Unexpected{ReadRawError::IO};
    }
#endif
    try {
        MessageStartChars blk_start;
        unsigned int blk_size;

#ifdef __APPLE__
        std::array<std::byte, STORAGE_HEADER_BYTES> header;
        read_bytes(header);
        SpanReader{header} >> blk_start >> blk_size;
#elif defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
        seek_cached(pos.nPos - STORAGE_HEADER_BYTES);
        std::array<std::byte, STORAGE_HEADER_BYTES> header;
        read_cached(header);
        SpanReader{header} >> blk_start >> blk_size;
#else
        filein >> blk_start >> blk_size;
#endif

        if (blk_start != GetParams().MessageStart()) {
            LogError("Block magic mismatch for %s: %s versus expected %s while reading raw block",
                pos.ToString(), HexStr(blk_start), HexStr(GetParams().MessageStart()));
            return util::Unexpected{ReadRawError::IO};
        }

        if (blk_size > MAX_SIZE) {
            LogError("Block data is larger than maximum deserialization size for %s: %s versus %s while reading raw block",
                pos.ToString(), blk_size, MAX_SIZE);
            return util::Unexpected{ReadRawError::IO};
        }

        if (block_part) {
            const auto [offset, size]{*block_part};
            if (size == 0 || SaturatingAdd(offset, size) > blk_size) {
                return util::Unexpected{ReadRawError::BadPartRange}; // Avoid logging - offset/size come from untrusted REST input
            }
#ifdef __APPLE__
            read_offset += static_cast<off_t>(offset);
#elif defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
            seek_cached(m_block_read_stream_offset + static_cast<int64_t>(offset));
#else
            filein.seek(offset, SEEK_CUR);
#endif
            blk_size = size;
        }

        std::vector<std::byte> data(blk_size); // Zeroing of memory is intentional here
#ifdef __APPLE__
        read_bytes(data);
#elif defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
        read_cached(data);
#else
        filein.read(data);
#endif
        return data;
    } catch (const std::exception& e) {
        LogError("Read from block file failed: %s for %s while reading raw block", e.what(), pos.ToString());
        return util::Unexpected{ReadRawError::IO};
    }
}

FlatFilePos BlockManager::WriteBlock(const CBlock& block, int nHeight)
{
#if defined(WIN32) || defined(__APPLE__)
    LOCK(cs_LastBlockFile);
#endif
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    // Position allocation advances nSize before the record is written.
    // A failed write must leave subsequent reads on the exact path.
    const bool resume_read_ahead{std::exchange(m_block_read_ahead_enabled, false)};
#endif
    const unsigned int block_size{static_cast<unsigned int>(GetSerializeSize(TX_WITH_WITNESS(block)))};
    FlatFilePos pos{FindNextBlockPos(block_size + STORAGE_HEADER_BYTES, nHeight, block.GetBlockTime())};
    if (pos.IsNull()) {
        LogError("FindNextBlockPos failed for %s while writing block", pos.ToString());
        return FlatFilePos();
    }
#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    if (m_block_read_stream_num == pos.nFile) m_block_read_ahead_size = 0;
#endif
#if defined(WIN32) || defined(__APPLE__)
    AutoFile file{m_block_writer.Open(m_block_file_seq, pos, m_obfuscation)};
#else
    AutoFile file{OpenBlockFile(pos, /*fReadOnly=*/false)};
#endif
    if (file.IsNull()) {
        LogError("OpenBlockFile failed for %s while writing block", pos.ToString());
        m_opts.notifications.fatalError(_("Failed to write block."));
        return FlatFilePos();
    }
#if defined(__APPLE__) && defined(__x86_64__)
    try
#endif
    {
#if defined(__APPLE__) || (defined(WIN32) && (defined(__x86_64__) || defined(_M_X64)))
        BufferedWriter fileout{file, std::min<size_t>(size_t{block_size} + STORAGE_HEADER_BYTES + 1, 64 * 1024)};
#else
        BufferedWriter fileout{file};
#endif

        // Write index header
        fileout << GetParams().MessageStart() << block_size;
        pos.nPos += STORAGE_HEADER_BYTES;
        // Write block
        fileout << TX_WITH_WITNESS(block);
#if defined(__APPLE__) && defined(__x86_64__)
        fileout.flush();
#endif
    }

#if defined(__APPLE__) && defined(__x86_64__)
    catch (...) {
        m_block_writer.Abort(file);
        throw;
    }
#endif

#if defined(WIN32) || defined(__APPLE__)
    if (!m_opts.keep_block_files_open) {
        if (file.fclose() != 0) {
            LogError("Failed to close block file %s: %s", pos.ToString(), SysErrorString(errno));
            m_opts.notifications.fatalError(_("Failed to close file when writing block."));
            return FlatFilePos();
        }
    } else
#endif
#if defined(WIN32) || defined(__APPLE__)
    if (!m_block_writer.Keep(file, pos.nFile)) {
        LogError("Failed to flush block file %s: %s", pos.ToString(), SysErrorString(errno));
        m_opts.notifications.fatalError(_("Failed to write block."));
        return FlatFilePos();
    }
#else
    if (file.fclose() != 0) {
        LogError("Failed to close block file %s: %s", pos.ToString(), SysErrorString(errno));
        m_opts.notifications.fatalError(_("Failed to close file when writing block."));
        return FlatFilePos();
    }
#endif

#if defined(WIN32) && (defined(__x86_64__) || defined(_M_X64))
    m_block_read_ahead_enabled = resume_read_ahead;
#endif
    return pos;
}

static auto InitBlocksdirXorKey(const BlockManager::Options& opts)
{
    // Bytes are serialized without length indicator, so this is also the exact
    // size of the XOR-key file.
    std::array<std::byte, Obfuscation::KEY_SIZE> obfuscation{};

    // Consider this to be the first run if the blocksdir contains only hidden
    // files (those which start with a .). Checking for a fully-empty dir would
    // be too aggressive as a .lock file may have already been written.
    bool first_run = true;
    for (const auto& entry : fs::directory_iterator(opts.blocks_dir)) {
        const std::string path = fs::PathToString(entry.path().filename());
        if (!entry.is_regular_file() || !path.starts_with('.')) {
            first_run = false;
            break;
        }
    }

    if (opts.use_xor && first_run) {
        // Only use random fresh key when the boolean option is set and on the
        // very first start of the program.
        FastRandomContext{}.fillrand(obfuscation);
    }

    const fs::path xor_key_path{opts.blocks_dir / "xor.dat"};
    if (fs::exists(xor_key_path)) {
        // A pre-existing xor key file has priority.
        AutoFile xor_key_file{fsbridge::fopen(xor_key_path, "rb")};
        xor_key_file >> obfuscation;
    } else {
        // Create initial or missing xor key file
        AutoFile xor_key_file{fsbridge::fopen(xor_key_path,
#ifdef __MINGW64__
            "wb" // Temporary workaround for https://github.com/bitcoin/bitcoin/issues/30210
#else
            "wbx"
#endif
        )};
        xor_key_file << obfuscation;
        if (xor_key_file.fclose() != 0) {
            throw std::runtime_error{strprintf("Error closing XOR key file %s: %s",
                                               fs::PathToString(xor_key_path),
                                               SysErrorString(errno))};
        }
    }
    // If the user disabled the key, it must be zero.
    if (!opts.use_xor && obfuscation != decltype(obfuscation){}) {
        throw std::runtime_error{
            strprintf("The blocksdir XOR-key can not be disabled when a random key was already stored! "
                      "Stored key: '%s', stored path: '%s'.",
                      HexStr(obfuscation), fs::PathToString(xor_key_path)),
        };
    }
    LogInfo("Using obfuscation key for blocksdir *.dat files (%s): '%s'\n", fs::PathToString(opts.blocks_dir), HexStr(obfuscation));
    return Obfuscation{obfuscation};
}

BlockManager::BlockManager(const util::SignalInterrupt& interrupt, Options opts)
    : m_prune_mode{opts.prune_target > 0},
      m_obfuscation{InitBlocksdirXorKey(opts)},
      m_opts{std::move(opts)},
      m_block_file_seq{FlatFileSeq{m_opts.blocks_dir, "blk", m_opts.fast_prune ? 0x4000 /* 16kB */ : BLOCKFILE_CHUNK_SIZE}},
      m_undo_file_seq{FlatFileSeq{m_opts.blocks_dir, "rev", UNDOFILE_CHUNK_SIZE}},
      m_interrupt{interrupt},
      m_block_index{m_opts.startup_optimizations}
{
    auto db_params{m_opts.block_tree_db_params};
    db_params.reclaim_read_cache = m_opts.startup_optimizations;
    m_block_tree_db = std::make_unique<BlockTreeDB>(db_params);

    if (m_opts.block_tree_db_params.wipe_data) {
        m_block_tree_db->WriteReindexing(true);
        m_blockfiles_indexed = false;
        // If we're reindexing in prune mode, wipe away unusable block files and all undo data files
        if (m_prune_mode) {
            CleanupBlockRevFiles();
        }
    }
}

class ImportingNow
{
    std::atomic<bool>& m_importing;

public:
    ImportingNow(std::atomic<bool>& importing) : m_importing{importing}
    {
        assert(m_importing == false);
        m_importing = true;
    }
    ~ImportingNow()
    {
        assert(m_importing == true);
        m_importing = false;
    }
};

void ImportBlocks(ChainstateManager& chainman, std::span<const fs::path> import_paths)
{
    ImportingNow imp{chainman.m_blockman.m_importing};

    // -reindex
    if (!chainman.m_blockman.m_blockfiles_indexed) {
        int total_files{0};
        while (fs::exists(chainman.m_blockman.GetBlockPosFilename(FlatFilePos(total_files, 0)))) {
            total_files++;
        }

        // Map of disk positions for blocks with unknown parent (only used for reindex);
        // parent hash -> child disk position, multiple children can have the same parent.
        std::multimap<uint256, FlatFilePos> blocks_with_unknown_parent;

        for (int nFile{0}; nFile < total_files; ++nFile) {
            FlatFilePos pos(nFile, 0);
            AutoFile file{chainman.m_blockman.OpenBlockFile(pos, /*fReadOnly=*/true)};
            if (file.IsNull()) {
                break; // This error is logged in OpenBlockFile
            }
            LogInfo("Reindexing block file blk%05u.dat (%d%% complete)...", (unsigned int)nFile, nFile * 100 / total_files);
            chainman.LoadExternalBlockFile(file, &pos, &blocks_with_unknown_parent);
            if (chainman.m_interrupt) {
                LogInfo("Interrupt requested. Exit reindexing.");
                return;
            }
        }
        WITH_LOCK(::cs_main, chainman.m_blockman.m_block_tree_db->WriteReindexing(false));
        chainman.m_blockman.m_blockfiles_indexed = true;
        LogInfo("Reindexing finished");
        // To avoid ending up in a situation without genesis block, re-try initializing (no-op if reindexing worked):
        chainman.ActiveChainstate().LoadGenesisBlock();
    }

    // -loadblock=
    for (const fs::path& path : import_paths) {
        AutoFile file{fsbridge::fopen(path, "rb")};
        if (!file.IsNull()) {
            LogInfo("Importing blocks file %s...", fs::PathToString(path));
            chainman.LoadExternalBlockFile(file);
            if (chainman.m_interrupt) {
                LogInfo("Interrupt requested. Exit block importing.");
                return;
            }
        } else {
            LogWarning("Could not open blocks file %s", fs::PathToString(path));
        }
    }

    // scan for better chains in the block chain database, that are not yet connected in the active best chain
    if (auto result = chainman.ActivateBestChains(); !result) {
        chainman.GetNotifications().fatalError(util::ErrorString(result));
    }
    // End scope of ImportingNow
}

std::ostream& operator<<(std::ostream& os, const BlockfileType& type) {
    switch(type) {
        case BlockfileType::NORMAL: os << "normal"; break;
        case BlockfileType::ASSUMED: os << "assumed"; break;
        default: os.setstate(std::ios_base::failbit);
    }
    return os;
}

std::ostream& operator<<(std::ostream& os, const BlockfileCursor& cursor) {
    os << strprintf("BlockfileCursor(file_num=%d, undo_height=%d)", cursor.file_num, cursor.undo_height);
    return os;
}
} // namespace node
