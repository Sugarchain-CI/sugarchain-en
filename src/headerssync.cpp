// Copyright (c) 2022-present The Bitcoin Core developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <headerssync.h>

#include <chainparams.h>
#include <logging.h>
#include <pow.h>
#include <util/check.h>
#include <util/time.h>
#include <util/vector.h>

#include <algorithm>

// Our memory analysis in headerssync-params.py assumes this many bytes for a
// CompressedHeader (we should re-calculate parameters if we compress further).
static_assert(sizeof(CompressedHeader) == 48);

// Bounds the memory for HeadersSyncState::m_message_ends to 2 MiB. Mainnet has about 7 million
// blocks a year, so this is enough for 131 million headers in full messages.
static constexpr size_t MAX_MESSAGE_ENDS{65536};

const CBlockIndex& GetInitialHeadersSyncStart(const CBlockIndex& start, const CBlockIndex& best_header, const CChainParams& params,
        const arith_uint256& minimum_chain_work, uint32_t batch_size, bool align_low_work_sync, bool regtest_shared_ibd)
{
    if (!align_low_work_sync || !node::UseSharedPresyncPolicy(params, regtest_shared_ibd) ||
        best_header.nChainWork >= minimum_chain_work || batch_size == 0) {
        return start;
    }

    // Matching batch boundaries can reuse the exact-header proof cache from
    // an earlier download in this process.
    const auto height{static_cast<uint32_t>(start.nHeight)};
    const int aligned_height{static_cast<int>(height - height % batch_size)};
    return *Assert(start.GetAncestor(aligned_height));
}

void HeadersSyncState::AccountForLocalPresyncProofTime(int64_t previous_height,
        std::chrono::microseconds proof_time, std::chrono::microseconds& deadline,
        std::chrono::microseconds& credit_remaining) const
{
    constexpr auto disabled{std::chrono::microseconds::max()};
    if (m_download_state == State::FINAL || m_current_height <= previous_height ||
        proof_time <= 0us || credit_remaining <= 0us || deadline <= 0us || deadline == disabled) {
        return;
    }
    const auto credit{std::min({proof_time, credit_remaining, disabled - 1us - deadline})};
    deadline += credit;
    credit_remaining -= credit;
}

HeadersSyncState::HeadersSyncState(NodeId id,
                                   const Consensus::Params& consensus_params,
                                   const HeadersSyncParams& params,
                                   const CBlockIndex& chain_start,
                                   const arith_uint256& minimum_required_work)
    : m_commit_offset((assert(params.commitment_period > 0), // HeadersSyncParams field must be initialized to non-zero.
                       FastRandomContext().randrange(params.commitment_period))),
      m_id(id),
      m_consensus_params(consensus_params),
      m_params(params),
      m_chain_start(chain_start),
      m_minimum_required_work(minimum_required_work),
      m_current_chain_work(chain_start.nChainWork),
      m_last_header_received(m_chain_start.GetBlockHeader()),
      m_current_height(chain_start.nHeight)
{
    ResetDifficultyHistory();

    // Estimate the number of blocks that could possibly exist on the peer's
    // chain *right now* using 6 blocks/second (fastest blockrate given the MTP
    // rule) times the number of seconds from the last allowed block until
    // today. This serves as a memory bound on how many commitments we might
    // store from this peer, and we can safely give up syncing if the peer
    // exceeds this bound, because it's not possible for a consensus-valid
    // chain to be longer than this (at the current time -- in the future we
    // could try again, if necessary, to sync a longer chain).
    const auto max_seconds_since_start{(Ticks<std::chrono::seconds>(NodeClock::now() - NodeSeconds{std::chrono::seconds{chain_start.GetMedianTimePast()}}))
                                       + m_consensus_params.max_future_block_time};
    m_max_commitments = 6 * max_seconds_since_start / m_params.commitment_period;

    LogDebug(BCLog::NET, "Initial headers sync started with peer=%d: height=%i, max_commitments=%i, min_work=%s\n", m_id, m_current_height, m_max_commitments, m_minimum_required_work.ToString());
}

// Build temporary context for the existing SugarShield target/MTP rules, not a new DAA.
// Low-work headers are not yet in the normal block index; each PRESYNC/REDOWNLOAD
// pass needs its own recent history to check difficulty before accepting them.
void HeadersSyncState::ResetDifficultyHistory()
{
    // Discard the previous pass's temporary history.
    m_difficulty_history.clear();
    m_difficulty_target_sum = arith_uint256{0};
    if (!m_consensus_params.nPowAveragingWindow) return;
    // For a candidate at height h, average targets h-1 through h-510.
    // The older MTP endpoint is h-511: its median includes itself and 10 predecessors
    // (nMedianTimeSpan = 11), reaching h-521. Thus retain 510 + 11 = 521 entries;
    // the newer endpoint's median is already covered by the averaged blocks.
    const size_t limit = m_consensus_params.nPowAveragingWindow + CBlockIndex::nMedianTimeSpan;
    // Copy backwards from the known chain start, storing oldest first. Near genesis,
    // copy only the available ancestors, as the normal chain traversal would do.
    const CBlockIndex* index = &m_chain_start;
    while (index && m_difficulty_history.size() < limit) {
        m_difficulty_history.emplace_front(index->GetBlockHeader());
        m_difficulty_history.front().nHeight = index->nHeight;
        index = index->pprev;
    }
    // Link the copies so the unchanged endpoint MTP calculation can follow pprev.
    CBlockIndex* previous = nullptr;
    for (auto& entry : m_difficulty_history) {
        entry.pprev = previous;
        previous = &entry;
    }
    for (size_t i{0}; i < std::min(size_t(m_consensus_params.nPowAveragingWindow), m_difficulty_history.size()); ++i) {
        m_difficulty_target_sum += arith_uint256{}.SetCompact(m_difficulty_history[m_difficulty_history.size() - 1 - i].nBits);
    }
}

// Check the candidate's SugarShield difficulty, then retain it as context for the next header.
bool HeadersSyncState::CheckDifficultyAndAppend(const CBlockHeader& header)
{
    assert(!m_difficulty_history.empty());
    // Reuse the same target sum and MTP endpoints as full-history GetNextWorkRequired().
    const size_t size{m_difficulty_history.size()};
    const size_t window{size_t(m_consensus_params.nPowAveragingWindow)};
    auto* previous = &m_difficulty_history.back();
    const auto expected{size > window ? CalculateSugarShieldWorkRequired(m_difficulty_target_sum,
        previous->GetMedianTimePast() - m_difficulty_history[size - window - 1].GetMedianTimePast(), m_consensus_params)
        : UintToArith256(m_consensus_params.powLimit).GetCompact()};
    if (header.nBits != expected) return false;
    // Append the accepted header and connect its predecessor and height.
    m_difficulty_history.emplace_back(header);
    auto& entry = m_difficulty_history.back();
    entry.pprev = previous;
    entry.nHeight = previous->nHeight + 1;
    // Exact unsigned arithmetic: replace only the outgoing target, not the MTP history.
    if (size >= window) m_difficulty_target_sum -= arith_uint256{}.SetCompact(m_difficulty_history[size - window].nBits);
    m_difficulty_target_sum += arith_uint256{}.SetCompact(header.nBits);
    // Keep the same 510 targets + 11 older MTP entries needed for the next check.
    const size_t limit = m_consensus_params.nPowAveragingWindow + CBlockIndex::nMedianTimeSpan;
    if (m_difficulty_history.size() > limit) {
        // Drop the oldest entry and remove the now-dangling link to it.
        m_difficulty_history.pop_front();
        m_difficulty_history.front().pprev = nullptr;
    }
    return true;
}

/** Free any memory in use, and mark this object as no longer usable. This is
 * required to guarantee that we won't reuse this object with the same
 * SaltedUint256Hasher for another sync. */
void HeadersSyncState::Finalize()
{
    Assume(m_download_state != State::FINAL);
    ClearShrink(m_header_commitments);
    m_difficulty_history.clear();
    m_last_header_received.SetNull();
    ClearShrink(m_redownloaded_headers);
    m_redownload_buffer_last_hash.SetNull();
    m_redownload_buffer_first_prev_hash.SetNull();
    m_process_all_remaining_headers = false;
    m_current_height = 0;
    ClearShrink(m_message_ends);
    m_redownload_requested = m_redownload_received = 0;

    m_download_state = State::FINAL;
}

/** Process the next batch of headers received from our peer.
 *  Validate and store commitments, and compare total chainwork to our target to
 *  see if we can switch to REDOWNLOAD mode.  */
HeadersSyncState::ProcessingResult HeadersSyncState::ProcessNextHeaders(
        std::span<const CBlockHeader> received_headers, const bool full_headers_message)
{
    ProcessingResult ret;

    Assume(!received_headers.empty());
    if (received_headers.empty()) return ret;

    Assume(m_download_state != State::FINAL);
    if (m_download_state == State::FINAL) return ret;

    if (m_download_state == State::PRESYNC) {
        // During PRESYNC, we minimally validate block headers and
        // occasionally add commitments to them, until we reach our work
        // threshold (at which point m_download_state is updated to REDOWNLOAD).
        ret.success = ValidateAndStoreHeadersCommitments(received_headers);
        if (ret.success) {
            if (m_message_ends.size() < MAX_MESSAGE_ENDS) {
                m_message_ends.push_back(received_headers.back().GetHash());
            } else {
                m_message_ends_complete = false;
            }
            if (full_headers_message || m_download_state == State::REDOWNLOAD) {
                // A full headers message means the peer may have more to give us;
                // also if we just switched to REDOWNLOAD then we need to re-request
                // headers from the beginning.
                ret.request_more = true;
            } else {
                Assume(m_download_state == State::PRESYNC);
                // If we're in PRESYNC and we get a non-full headers
                // message, then the peer's chain has ended and definitely doesn't
                // have enough work, so we can stop our sync.
                LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: incomplete headers message at height=%i (presync phase)\n", m_id, m_current_height);
            }
        }
    } else if (m_download_state == State::REDOWNLOAD) {
        // During REDOWNLOAD, we compare our stored commitments to what we
        // receive, and add headers to our redownload buffer. When the buffer
        // gets big enough (meaning that we've checked enough commitments),
        // we'll return a batch of headers to the caller for processing.
        ret.success = true;
        for (const auto& hdr : received_headers) {
            if (!ValidateAndStoreRedownloadedHeader(hdr)) {
                // Something went wrong -- the peer gave us an unexpected chain.
                // We could consider looking at the reason for failure and
                // punishing the peer, but for now just give up on sync.
                ret.success = false;
                break;
            }
        }
        if (ret.success) ret.success = CountRedownload(received_headers.back().GetHash());

        if (ret.success) {
            // Return any headers that are ready for acceptance.
            ret.pow_validated_headers = PopHeadersReadyForAcceptance();

            // If we hit our target blockhash, then all remaining headers will be
            // returned and we can clear any leftover internal state.
            if (m_redownloaded_headers.empty() && m_process_all_remaining_headers) {
                LogDebug(BCLog::NET, "Initial headers sync complete with peer=%d: releasing all at height=%i (redownload phase)\n", m_id, m_redownload_buffer_last_height);
            } else if (full_headers_message) {
                // If the headers message is full, we need to request more.
                ret.request_more = true;
            } else {
                // For some reason our peer gave us a high-work chain, but is now
                // declining to serve us that full chain again. Give up.
                // Note that there's no more processing to be done with these
                // headers, so we can still return success.
                LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: incomplete headers message at height=%i (redownload phase)\n", m_id, m_redownload_buffer_last_height);
            }
        }
    }

    if (!(ret.success && ret.request_more)) Finalize();
    return ret;
}

bool HeadersSyncState::ValidateAndStoreHeadersCommitments(std::span<const CBlockHeader> headers)
{
    // The caller should not give us an empty set of headers.
    Assume(headers.size() > 0);
    if (headers.size() == 0) return true;

    Assume(m_download_state == State::PRESYNC);
    if (m_download_state != State::PRESYNC) return false;

    if (headers[0].hashPrevBlock != m_last_header_received.GetHash()) {
        // Somehow our peer gave us a header that doesn't connect.
        // This might be benign -- perhaps our peer reorged away from the chain
        // they were on. Give up on this sync for now (likely we will start a
        // new sync with a new starting point).
        LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: non-continuous headers at height=%i (presync phase)\n", m_id, m_current_height);
        return false;
    }

    // If it does connect, (minimally) validate and occasionally store
    // commitments.
    for (const auto& hdr : headers) {
        if (!ValidateAndProcessSingleHeader(hdr)) {
            return false;
        }
    }

    if (m_current_chain_work >= m_minimum_required_work) {
        m_redownloaded_headers.clear();
        m_redownload_buffer_last_height = m_chain_start.nHeight;
        m_redownload_buffer_first_prev_hash = m_chain_start.GetBlockHash();
        m_redownload_buffer_last_hash = m_chain_start.GetBlockHash();
        m_redownload_chain_work = m_chain_start.nChainWork;
        ResetDifficultyHistory();
        m_download_state = State::REDOWNLOAD;
        LogDebug(BCLog::NET, "Initial headers sync transition with peer=%d: reached sufficient work at height=%i, redownloading from height=%i\n", m_id, m_current_height, m_redownload_buffer_last_height);
    }
    return true;
}

bool HeadersSyncState::ValidateAndProcessSingleHeader(const CBlockHeader& current)
{
    Assume(m_download_state == State::PRESYNC);
    if (m_download_state != State::PRESYNC) return false;

    int next_height = m_current_height + 1;

    // Verify that the difficulty isn't growing too fast; an adversary with
    // limited hashing capability has a greater chance of producing a high
    // work chain if they compress the work into as few blocks as possible,
    // so don't let anyone give a chain that would violate the difficulty
    // adjustment maximum.
    if (m_consensus_params.nPowAveragingWindow
            ? !CheckDifficultyAndAppend(current)
            : !PermittedDifficultyTransition(m_consensus_params, next_height,
                m_last_header_received.nBits, current.nBits)) {
        LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: invalid difficulty transition at height=%i (presync phase)\n", m_id, next_height);
        return false;
    }

    if (next_height % m_params.commitment_period == m_commit_offset) {
        // Add a commitment.
        m_header_commitments.push_back(m_hasher(current.GetHash()) & 1);
        if (m_header_commitments.size() > m_max_commitments) {
            // The peer's chain is too long; give up.
            // It's possible the chain grew since we started the sync; so
            // potentially we could succeed in syncing the peer's chain if we
            // try again later.
            LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: exceeded max commitments at height=%i (presync phase)\n", m_id, next_height);
            return false;
        }
    }

    m_current_chain_work += GetBlockProof(current);
    m_last_header_received = current;
    m_current_height = next_height;

    return true;
}

bool HeadersSyncState::ValidateAndStoreRedownloadedHeader(const CBlockHeader& header)
{
    Assume(m_download_state == State::REDOWNLOAD);
    if (m_download_state != State::REDOWNLOAD) return false;

    int64_t next_height = m_redownload_buffer_last_height + 1;

    // Ensure that we're working on a header that connects to the chain we're
    // downloading.
    if (header.hashPrevBlock != m_redownload_buffer_last_hash) {
        LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: non-continuous headers at height=%i (redownload phase)\n", m_id, next_height);
        return false;
    }

    // Check that the difficulty adjustments are within our tolerance:
    uint32_t previous_nBits{0};
    if (!m_redownloaded_headers.empty()) {
        previous_nBits = m_redownloaded_headers.back().nBits;
    } else {
        previous_nBits = m_chain_start.nBits;
    }

    if (m_consensus_params.nPowAveragingWindow
            ? !CheckDifficultyAndAppend(header)
            : !PermittedDifficultyTransition(m_consensus_params, next_height,
                previous_nBits, header.nBits)) {
        LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: invalid difficulty transition at height=%i (redownload phase)\n", m_id, next_height);
        return false;
    }

    // Track work on the redownloaded chain
    m_redownload_chain_work += GetBlockProof(header);

    if (m_redownload_chain_work >= m_minimum_required_work) {
        m_process_all_remaining_headers = true;
    }

    // If we're at a header for which we previously stored a commitment, verify
    // it is correct. Failure will result in aborting download.
    // Also, don't check commitments once we've gotten to our target blockhash;
    // it's possible our peer has extended its chain between our first sync and
    // our second, and we don't want to return failure after we've seen our
    // target blockhash just because we ran out of commitments.
    if (!m_process_all_remaining_headers && next_height % m_params.commitment_period == m_commit_offset) {
        if (m_header_commitments.size() == 0) {
            LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: commitment overrun at height=%i (redownload phase)\n", m_id, next_height);
            // Somehow our peer managed to feed us a different chain and
            // we've run out of commitments.
            return false;
        }
        bool commitment = m_hasher(header.GetHash()) & 1;
        bool expected_commitment = m_header_commitments.front();
        m_header_commitments.pop_front();
        if (commitment != expected_commitment) {
            LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: commitment mismatch at height=%i (redownload phase)\n", m_id, next_height);
            return false;
        }
    }

    // Store this header for later processing.
    m_redownloaded_headers.emplace_back(header);
    m_redownload_buffer_last_height = next_height;
    m_redownload_buffer_last_hash = header.GetHash();

    return true;
}

std::vector<CBlockHeader> HeadersSyncState::PopHeadersReadyForAcceptance()
{
    std::vector<CBlockHeader> ret;

    Assume(m_download_state == State::REDOWNLOAD);
    if (m_download_state != State::REDOWNLOAD) return ret;

    while (m_redownloaded_headers.size() > m_params.redownload_buffer_size ||
            (m_redownloaded_headers.size() > 0 && m_process_all_remaining_headers)) {
        ret.emplace_back(m_redownloaded_headers.front().GetFullHeader(m_redownload_buffer_first_prev_hash));
        m_redownloaded_headers.pop_front();
        m_redownload_buffer_first_prev_hash = ret.back().GetHash();
    }
    return ret;
}

std::optional<CBlockLocator> HeadersSyncState::PreviewPresyncLead(std::span<const CBlockHeader> headers, bool full_headers_message) const
{
    if (m_download_state != State::PRESYNC || !full_headers_message || headers.empty() ||
        m_current_chain_work >= m_minimum_required_work) return std::nullopt;

    auto previous{m_last_header_received.GetHash()};
    auto height{m_current_height};
    auto remaining_work{m_minimum_required_work - m_current_chain_work};
    auto commitments{m_header_commitments.size()};
    for (const auto& header : headers) {
        if (header.hashPrevBlock != previous || !DeriveTarget(header.nBits, m_consensus_params.powLimit)) return std::nullopt;
        // Subtract from the work margin to avoid modular wrap on arbitrary targets.
        // The response that reaches the floor must request REDOWNLOAD instead.
        const auto work{GetBlockProof(header)};
        if (work >= remaining_work) return std::nullopt;
        remaining_work -= work;
        if (++height % m_params.commitment_period == m_commit_offset && ++commitments > m_max_commitments) return std::nullopt;
        previous = header.GetHash();
    }
    return ContinuationLocator(previous);
}

CBlockLocator HeadersSyncState::ContinuationLocator(const uint256& last_hash) const
{
    auto chain_start_locator = LocatorEntries(&m_chain_start);
    std::vector<uint256> locator{last_hash};
    locator.insert(locator.end(), chain_start_locator.begin(), chain_start_locator.end());

    return CBlockLocator{std::move(locator)};
}

CBlockLocator HeadersSyncState::NextHeadersRequestLocator() const
{
    Assume(m_download_state != State::FINAL);
    if (m_download_state == State::FINAL) return {};

    return ContinuationLocator(m_download_state == State::PRESYNC ? m_last_header_received.GetHash() : m_redownload_buffer_last_hash);
}

std::vector<CBlockLocator> HeadersSyncState::NextRequestLocators(size_t max_outstanding)
{
    // Start to request ahead only at the beginning of the second pass.
    const bool can_start{m_download_state == State::REDOWNLOAD && max_outstanding > 1 && m_message_ends_complete &&
        m_redownload_buffer_last_hash == m_chain_start.GetBlockHash()};
    const bool all_repeated{m_redownload_received >= m_message_ends.size()};
    if (m_redownload_requested == 0 ? !can_start : all_repeated) return {NextHeadersRequestLocator()};

    std::vector<CBlockLocator> locators;
    while (m_redownload_requested < m_message_ends.size() && OutstandingRedownloads() < max_outstanding) {
        // A message starts where the message before it ends.
        locators.push_back(ContinuationLocator(m_redownload_requested == 0 ? m_chain_start.GetBlockHash() : m_message_ends[m_redownload_requested - 1]));
        ++m_redownload_requested;
    }
    return locators;
}

bool HeadersSyncState::CountRedownload(const uint256& last_hash)
{
    if (m_redownload_received >= m_redownload_requested) return true; // Not requested ahead.
    const size_t message{m_redownload_received++};
    // No request follows the last message. It can be longer than before if the chain has grown.
    if (message + 1 == m_message_ends.size() || last_hash == m_message_ends[message]) return true;
    LogDebug(BCLog::NET, "Initial headers sync aborted with peer=%d: different headers message at height=%i (redownload phase)\n", m_id, m_redownload_buffer_last_height);
    return false;
}
