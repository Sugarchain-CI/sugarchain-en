// Copyright (c) 2026 The Sugarchain En developers
// Distributed under the MIT software license, see the accompanying file COPYING.

// A difficulty-context kernel measurement, not a complete header/node replay.
#include <chain.h>
#include <kernel/chainparams.h>
#include <pow.h>
#include <streams.h>
#include <util/translation.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <limits>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

const std::function<std::string(const char*)> G_TRANSLATION_FUN{nullptr};

namespace {
constexpr size_t HEADER_BYTES{80};
constexpr size_t MIN_CONTEXT{521};
constexpr size_t MAX_HEADERS{1'000'000};

unsigned Number(std::string_view arg, unsigned minimum, unsigned maximum)
{
    unsigned value{};
    const auto [end, error]{std::from_chars(arg.data(), arg.data() + arg.size(), value)};
    if (error != std::errc{} || end != arg.data() + arg.size() || value < minimum || value > maximum) {
        throw std::runtime_error("Invalid numeric argument");
    }
    return value;
}

struct Fixture {
    std::vector<CBlockHeader> headers;
    std::vector<uint256> hashes;
    std::deque<CBlockIndex> indexes;
};

Fixture Load(const std::filesystem::path& path, unsigned first_height,
             size_t context, const CChainParams& chain)
{
    const auto bytes{std::filesystem::file_size(path)};
    if (bytes % HEADER_BYTES || bytes / HEADER_BYTES > MAX_HEADERS || bytes / HEADER_BYTES <= context) {
        throw std::runtime_error("Input must contain complete headers, context and at least one measured header");
    }
    const size_t count{static_cast<size_t>(bytes / HEADER_BYTES)};
    if (first_height > static_cast<unsigned>(std::numeric_limits<int>::max()) - (count - 1)) {
        throw std::runtime_error("Header heights exceed the block-index range");
    }
    std::ifstream input{path, std::ios::binary};
    if (!input) throw std::runtime_error("Cannot open header fixture");
    Fixture fixture;
    fixture.headers.resize(count);
    fixture.hashes.resize(count);
    for (size_t i{0}; i < count; ++i) {
        std::array<char, HEADER_BYTES> raw;
        if (!input.read(raw.data(), raw.size())) throw std::runtime_error("Truncated header fixture");
        DataStream stream{std::as_bytes(std::span{raw})};
        stream >> fixture.headers[i];
        const auto& header{fixture.headers[i]};
        fixture.hashes[i] = header.GetHash();
        if ((i && header.hashPrevBlock != fixture.hashes[i - 1]) ||
            (!i && first_height == 0 && fixture.hashes[i] != chain.GenesisBlock().GetHash()) ||
            (!i && first_height == 1 && header.hashPrevBlock != chain.GenesisBlock().GetHash())) {
            throw std::runtime_error("Header linkage or Mainnet genesis mismatch");
        }
        CBlockIndex* previous{fixture.indexes.empty() ? nullptr : &fixture.indexes.back()};
        fixture.indexes.emplace_back(header);
        auto& index{fixture.indexes.back()};
        index.pprev = previous;
        index.nHeight = static_cast<int>(first_height + i);
        index.phashBlock = &fixture.hashes[i];
    }
    if (input.peek() != std::char_traits<char>::eof() || std::filesystem::file_size(path) != bytes) {
        throw std::runtime_error("Header fixture changed while loading");
    }
    // Only measured headers have the complete lower-endpoint MTP context.
    // This checks serialized results without charging untimed input/validation to an arm.
    for (size_t i{context}; i < count; ++i) {
        const auto& header{fixture.headers[i]};
        const auto* previous{&fixture.indexes[i - 1]};
        if (header.nBits != ::GetNextWorkRequired(previous, &header, chain.GetConsensus()) ||
            header.GetBlockTime() <= previous->GetMedianTimePast()) {
            throw std::runtime_error("Measured header difficulty or median-time mismatch");
        }
    }
    return fixture;
}

void Measure(const Fixture& fixture, size_t context, unsigned batch, unsigned round,
             unsigned position, bool rolling, const Consensus::Params& params,
             unsigned first_height, unsigned pow_workers)
{
    std::optional<SugarShieldTargetWindow> window;
    uint64_t checksum{};
    size_t checked{};
    const auto start{std::chrono::steady_clock::now()};
    for (size_t i{context}; i < fixture.headers.size(); ++i) {
        // The production Windows context lasts for one ProcessNewBlockHeaders batch.
        // Construct it again instead of granting the candidate an unbounded warm window.
        if (rolling && (i - context) % batch == 0) window.emplace();
        std::atomic_signal_fence(std::memory_order_seq_cst);
        const auto& header{fixture.headers[i]};
        const auto* previous{&fixture.indexes[i - 1]};
        const unsigned int bits{rolling ? window->GetNextWorkRequired(previous, &header, params)
                                        : ::GetNextWorkRequired(previous, &header, params)};
        std::atomic_signal_fence(std::memory_order_seq_cst);
        if (bits != header.nBits) throw std::runtime_error("Timed result differs from authentic/reference nBits");
        checksum = (checksum * 0x100000001b3ULL) ^ bits;
        ++checked;
    }
    const double seconds{std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count()};
    std::cout << round << ',' << position << ',' << (rolling ? "rolling" : "reference") << ','
              << first_height << ',' << context << ',' << first_height + context << ',' << checked << ','
              << batch << ',' << pow_workers << ',' << std::setprecision(12) << seconds << ','
              << checked / seconds << ',' << checksum << ','
              << fixture.hashes.front().GetHex() << ',' << fixture.hashes.back().GetHex() << '\n';
}
} // namespace

int main(int argc, char** argv)
{
    try {
        if (argc < 4 || argc > 7) {
            throw std::runtime_error("Usage: bench_sugarchain_context RAW_HEADERS FIRST_HEIGHT CONTEXT_HEADERS [ROUNDS=4] [BATCH_HEADERS=2000] [POW_WORKERS=0]");
        }
        const unsigned first_height{Number(argv[2], 0, std::numeric_limits<int>::max())};
        const unsigned context{Number(argv[3], MIN_CONTEXT, MAX_HEADERS - 1)};
        const unsigned rounds{argc > 4 ? Number(argv[4], 1, 20) : 4};
        const unsigned batch{argc > 5 ? Number(argv[5], 1, 2000) : 2000};
        const unsigned pow_workers{argc > 6 ? Number(argv[6], 0, MAX_HEADER_POW_WORKERS) : 0};
        const auto chain{CChainParams::Main()};
        const Fixture fixture{Load(argv[1], first_height, context, *chain)};
        if (pow_workers) {
            InitYespowerVerificationCache(DEFAULT_YESPOWER_CACHE_BYTES);
            HeaderPoWVerifier verifier{static_cast<int>(pow_workers)};
            for (size_t pos{0}; pos < fixture.headers.size(); pos += 2000) {
                if (!verifier.Check(std::span{fixture.headers}.subspan(pos, std::min(size_t{2000}, fixture.headers.size() - pos)), chain->GetConsensus())) {
                    throw std::runtime_error("Mainnet proof preflight failed");
                }
            }
        }
        std::cout << "round,position,mode,file_first_height,context_headers,first_measured_height,checked_headers,batch_headers,pow_workers,seconds,headers_per_second,target_checksum,first_hash,last_hash\n";
        for (unsigned round{0}; round < rounds; ++round) {
            const bool rolling_first{round % 2 != 0};
            Measure(fixture, context, batch, round + 1, 1, rolling_first, chain->GetConsensus(), first_height, pow_workers);
            Measure(fixture, context, batch, round + 1, 2, !rolling_first, chain->GetConsensus(), first_height, pow_workers);
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
    return 0;
}
