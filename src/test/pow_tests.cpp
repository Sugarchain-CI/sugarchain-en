// Copyright (c) 2015-present The Bitcoin Core developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <chain.h>
#include <chainparams.h>
#include <pow.h>
#include <test/util/pow.h>
#include <test/util/random.h>
#include <test/util/common.h>
#include <test/util/setup_common.h>
#include <util/chaintype.h>

#include <boost/test/unit_test.hpp>

#include <vector>

BOOST_FIXTURE_TEST_SUITE(pow_tests, BasicTestingSetup)

/* Test calculation of next difficulty target with no constraints applying */
BOOST_AUTO_TEST_CASE(get_next_work)
{
    const auto consensus = BitcoinMainnetPowParams();
    int64_t nLastRetargetTime = 1261130161; // Block #30240
    CBlockIndex pindexLast;
    pindexLast.nHeight = 32255;
    pindexLast.nTime = 1262152739;  // Block #32255
    pindexLast.nBits = 0x1d00ffff;

    // Here (and below): expected_nbits is calculated in
    // CalculateNextWorkRequired(); redoing the calculation here would be just
    // reimplementing the same code that is written in pow.cpp. Rather than
    // copy that code, we just hardcode the expected result.
    unsigned int expected_nbits = 0x1d00d86aU;
    BOOST_CHECK_EQUAL(CalculateNextWorkRequired(&pindexLast, nLastRetargetTime, consensus), expected_nbits);
    BOOST_CHECK(PermittedDifficultyTransition(consensus, pindexLast.nHeight+1, pindexLast.nBits, expected_nbits));
}

/* Test the constraint on the upper bound for next work */
BOOST_AUTO_TEST_CASE(get_next_work_pow_limit)
{
    const auto consensus = BitcoinMainnetPowParams();
    int64_t nLastRetargetTime = 1231006505; // Block #0
    CBlockIndex pindexLast;
    pindexLast.nHeight = 2015;
    pindexLast.nTime = 1233061996;  // Block #2015
    pindexLast.nBits = 0x1d00ffff;
    unsigned int expected_nbits = 0x1d00ffffU;
    BOOST_CHECK_EQUAL(CalculateNextWorkRequired(&pindexLast, nLastRetargetTime, consensus), expected_nbits);
    BOOST_CHECK(PermittedDifficultyTransition(consensus, pindexLast.nHeight+1, pindexLast.nBits, expected_nbits));
}

/* Test the constraint on the lower bound for actual time taken */
BOOST_AUTO_TEST_CASE(get_next_work_lower_limit_actual)
{
    const auto consensus = BitcoinMainnetPowParams();
    int64_t nLastRetargetTime = 1279008237; // Block #66528
    CBlockIndex pindexLast;
    pindexLast.nHeight = 68543;
    pindexLast.nTime = 1279297671;  // Block #68543
    pindexLast.nBits = 0x1c05a3f4;
    unsigned int expected_nbits = 0x1c0168fdU;
    BOOST_CHECK_EQUAL(CalculateNextWorkRequired(&pindexLast, nLastRetargetTime, consensus), expected_nbits);
    BOOST_CHECK(PermittedDifficultyTransition(consensus, pindexLast.nHeight+1, pindexLast.nBits, expected_nbits));
    // Test that reducing nbits further would not be a PermittedDifficultyTransition.
    unsigned int invalid_nbits = expected_nbits-1;
    BOOST_CHECK(!PermittedDifficultyTransition(consensus, pindexLast.nHeight+1, pindexLast.nBits, invalid_nbits));
}

/* Test the constraint on the upper bound for actual time taken */
BOOST_AUTO_TEST_CASE(get_next_work_upper_limit_actual)
{
    const auto consensus = BitcoinMainnetPowParams();
    int64_t nLastRetargetTime = 1263163443; // NOTE: Not an actual block time
    CBlockIndex pindexLast;
    pindexLast.nHeight = 46367;
    pindexLast.nTime = 1269211443;  // Block #46367
    pindexLast.nBits = 0x1c387f6f;
    unsigned int expected_nbits = 0x1d00e1fdU;
    BOOST_CHECK_EQUAL(CalculateNextWorkRequired(&pindexLast, nLastRetargetTime, consensus), expected_nbits);
    BOOST_CHECK(PermittedDifficultyTransition(consensus, pindexLast.nHeight+1, pindexLast.nBits, expected_nbits));
    // Test that increasing nbits further would not be a PermittedDifficultyTransition.
    unsigned int invalid_nbits = expected_nbits+1;
    BOOST_CHECK(!PermittedDifficultyTransition(consensus, pindexLast.nHeight+1, pindexLast.nBits, invalid_nbits));
}

BOOST_AUTO_TEST_CASE(CheckProofOfWork_test_negative_target)
{
    const auto consensus = CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus();
    uint256 hash;
    unsigned int nBits;
    nBits = UintToArith256(consensus.powLimit).GetCompact(true);
    hash = uint256{1};
    BOOST_CHECK(!CheckProofOfWork(hash, nBits, consensus));
}

BOOST_AUTO_TEST_CASE(CheckProofOfWork_test_overflow_target)
{
    const auto consensus = CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus();
    uint256 hash;
    unsigned int nBits{~0x00800000U};
    hash = uint256{1};
    BOOST_CHECK(!CheckProofOfWork(hash, nBits, consensus));
}

BOOST_AUTO_TEST_CASE(CheckProofOfWork_test_too_easy_target)
{
    const auto consensus = CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus();
    uint256 hash;
    unsigned int nBits;
    arith_uint256 nBits_arith = UintToArith256(consensus.powLimit);
    nBits_arith *= 2;
    nBits = nBits_arith.GetCompact();
    hash = uint256{1};
    BOOST_CHECK(!CheckProofOfWork(hash, nBits, consensus));
}

BOOST_AUTO_TEST_CASE(CheckProofOfWork_test_biger_hash_than_target)
{
    const auto consensus = CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus();
    uint256 hash;
    unsigned int nBits;
    arith_uint256 hash_arith = UintToArith256(consensus.powLimit);
    nBits = hash_arith.GetCompact();
    hash_arith *= 2; // hash > nBits
    hash = ArithToUint256(hash_arith);
    BOOST_CHECK(!CheckProofOfWork(hash, nBits, consensus));
}

BOOST_AUTO_TEST_CASE(CheckProofOfWork_test_zero_target)
{
    const auto consensus = CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus();
    uint256 hash;
    unsigned int nBits;
    arith_uint256 hash_arith{0};
    nBits = hash_arith.GetCompact();
    hash = ArithToUint256(hash_arith);
    BOOST_CHECK(!CheckProofOfWork(hash, nBits, consensus));
}

BOOST_AUTO_TEST_CASE(GetBlockProofEquivalentTime_test)
{
    const auto chainParams = CreateChainParams(*m_node.args, ChainType::MAIN);
    std::vector<CBlockIndex> blocks(10000);
    for (int i = 0; i < 10000; i++) {
        blocks[i].pprev = i ? &blocks[i - 1] : nullptr;
        blocks[i].nHeight = i;
        blocks[i].nTime = 1269211443 + i * chainParams->GetConsensus().nPowTargetSpacing;
        blocks[i].nBits = 0x207fffff; /* target 0x7fffff000... */
        blocks[i].nChainWork = i ? blocks[i - 1].nChainWork + GetBlockProof(blocks[i - 1]) : arith_uint256(0);
    }

    for (int j = 0; j < 1000; j++) {
        CBlockIndex *p1 = &blocks[m_rng.randrange(10000)];
        CBlockIndex *p2 = &blocks[m_rng.randrange(10000)];
        CBlockIndex *p3 = &blocks[m_rng.randrange(10000)];

        int64_t tdiff = GetBlockProofEquivalentTime(*p1, *p2, *p3, chainParams->GetConsensus());
        BOOST_CHECK_EQUAL(tdiff, p1->GetBlockTime() - p2->GetBlockTime());
    }
}

void sanity_check_chainparams(const ArgsManager& args, ChainType chain_type)
{
    const auto chainParams = CreateChainParams(args, chain_type);
    const auto consensus = chainParams->GetConsensus();

    // hash genesis is correct
    BOOST_CHECK_EQUAL(consensus.hashGenesisBlock, chainParams->GenesisBlock().GetHash());

    // target timespan is an even multiple of spacing
    BOOST_CHECK_EQUAL(consensus.nPowTargetTimespan % consensus.nPowTargetSpacing, 0);

    // genesis nBits is positive, doesn't overflow and is lower than powLimit
    arith_uint256 pow_compact;
    bool neg, over;
    pow_compact.SetCompact(chainParams->GenesisBlock().nBits, &neg, &over);
    BOOST_CHECK(!neg && pow_compact != 0);
    BOOST_CHECK(!over);
    BOOST_CHECK(UintToArith256(consensus.powLimit) >= pow_compact);

    if (consensus.nPowAveragingWindow > 0) {
        // SugarShield sums targets before averaging, then divides before
        // multiplying by the damped timespan. Check both actual intermediates.
        const arith_uint256 max{UintToArith256(uint256{"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"})};
        const auto limit{UintToArith256(consensus.powLimit)};
        BOOST_REQUIRE_GT(consensus.AveragingWindowTimespan(), 0);
        BOOST_REQUIRE_GT(consensus.MaxActualTimespan(), 0);
        BOOST_CHECK(limit <= max / consensus.nPowAveragingWindow);
        BOOST_CHECK(limit / consensus.AveragingWindowTimespan() <= max / consensus.MaxActualTimespan());
    } else if (!consensus.fPowNoRetargeting) {
        // Bitcoin multiplies the target by up to 4*nPowTargetTimespan first.
        arith_uint256 targ_max{UintToArith256(uint256{"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"})};
        targ_max /= consensus.nPowTargetTimespan*4;
        BOOST_CHECK(UintToArith256(consensus.powLimit) < targ_max);
    }
}

BOOST_AUTO_TEST_CASE(ChainParams_MAIN_sanity)
{
    sanity_check_chainparams(*m_node.args, ChainType::MAIN);
}

BOOST_AUTO_TEST_CASE(ChainParams_REGTEST_sanity)
{
    sanity_check_chainparams(*m_node.args, ChainType::REGTEST);
}

BOOST_AUTO_TEST_CASE(ChainParams_TESTNET_sanity)
{
    sanity_check_chainparams(*m_node.args, ChainType::TESTNET);
    const auto params{CreateChainParams(*m_node.args, ChainType::TESTNET)};
    const auto& genesis{params->GenesisBlock()};
    BOOST_CHECK(CheckProofOfWork(genesis.GetPoWHash(), genesis.nBits, params->GetConsensus()));
}

BOOST_AUTO_TEST_CASE(ChainParams_TESTNET4_sanity)
{
    sanity_check_chainparams(*m_node.args, ChainType::TESTNET4);
}

BOOST_AUTO_TEST_CASE(ChainParams_SIGNET_sanity)
{
    sanity_check_chainparams(*m_node.args, ChainType::SIGNET);
}

namespace {
std::vector<CBlockIndex> RollingSugarShieldChain(size_t count, const Consensus::Params& params)
{
    std::vector<CBlockIndex> chain(count);
    for (size_t i{0}; i < count; ++i) {
        chain[i].pprev = i ? &chain[i - 1] : nullptr;
        chain[i].nHeight = static_cast<int>(i);
        chain[i].nTime = 1'600'000'000 + static_cast<uint32_t>(i * 5 + (i % 23 == 0 ? 40 : 0));
        chain[i].nBits = arith_uint256{UintToArith256(params.powLimit) / arith_uint256{i % 97 + 2}}.GetCompact();
    }
    return chain;
}

void CheckRollingSugarShield(SugarShieldTargetWindow& window, const CBlockIndex& last,
                            const Consensus::Params& params)
{
    CBlockHeader next;
    next.nTime = last.nTime + 5;
    BOOST_CHECK_EQUAL(window.GetNextWorkRequired(&last, &next, params),
                      GetNextWorkRequired(&last, &next, params));
}
} // namespace

BOOST_AUTO_TEST_CASE(sugarshield_rolling_sequence_and_repeated_index)
{
    const auto params{CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus()};
    const auto chain{RollingSugarShieldChain(1800, params)};
    SugarShieldTargetWindow window;
    for (const auto& index : chain) {
        CheckRollingSugarShield(window, index, params);
        if (index.nHeight % 37 == 0) CheckRollingSugarShield(window, index, params);
    }
    window.Reset();
    CBlockHeader next;
    BOOST_CHECK_EQUAL(window.GetNextWorkRequired(&chain[509], &next, params),
                      UintToArith256(params.powLimit).GetCompact());
    CheckRollingSugarShield(window, chain[510], params);
}

BOOST_AUTO_TEST_CASE(sugarshield_rolling_mtp_excludes_oldest_target)
{
    auto params{CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus()};
    params.nPowAveragingWindow = 2;
    params.nPowTargetSpacing = 100;
    auto chain{RollingSugarShieldChain(4, params)};
    chain[0].nTime = 0;
    chain[1].nTime = 100;
    chain[2].nTime = 1000;
    chain[3].nTime = 2000;
    const unsigned int bits{arith_uint256{UintToArith256(params.powLimit) / arith_uint256{4}}.GetCompact()};
    for (auto& index : chain) index.nBits = bits;
    arith_uint256 target;
    target.SetCompact(bits);
    const arith_uint256 sum{target + target};
    const auto expected{CalculateSugarShieldWorkRequired(sum, 100, params)};
    const auto wrong_endpoint{CalculateSugarShieldWorkRequired(sum, 0, params)};
    BOOST_REQUIRE_NE(expected, wrong_endpoint);
    SugarShieldTargetWindow window;
    CBlockHeader next;
    BOOST_CHECK_EQUAL(window.GetNextWorkRequired(&chain[1], &next, params),
                      UintToArith256(params.powLimit).GetCompact());
    BOOST_CHECK_EQUAL(window.GetNextWorkRequired(&chain[2], &next, params), expected);
    CheckRollingSugarShield(window, chain[3], params);
}

BOOST_AUTO_TEST_CASE(sugarshield_rolling_modular_sum_overflow)
{
    auto params{CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus()};
    params.nPowAveragingWindow = 3;
    params.powLimit = ArithToUint256(~arith_uint256{0});
    auto chain{RollingSugarShieldChain(80, params)};
    for (size_t i{0}; i < chain.size(); ++i) {
        chain[i].nBits = i % 2 ? 0x2100ffff : 0x207fffff;
    }
    SugarShieldTargetWindow window;
    for (const auto& index : chain) CheckRollingSugarShield(window, index, params);
}

BOOST_AUTO_TEST_CASE(sugarshield_rolling_forks_discontinuities_and_parameters)
{
    auto params{CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus()};
    auto chain{RollingSugarShieldChain(1000, params)};
    auto fork{RollingSugarShieldChain(30, params)};
    fork[0].pprev = &chain[650];
    for (size_t i{0}; i < fork.size(); ++i) {
        fork[i].nHeight = static_cast<int>(651 + i);
        fork[i].nTime = chain[650].nTime + static_cast<uint32_t>(7 * (i + 1));
    }
    SugarShieldTargetWindow window;
    for (const int height : {600, 601, 800, 700, 651}) CheckRollingSugarShield(window, chain[height], params);
    for (const auto& index : fork) CheckRollingSugarShield(window, index, params);
    CheckRollingSugarShield(window, chain[680], params);
    params.nPowAveragingWindow = 3;
    CheckRollingSugarShield(window, chain[680], params);
    params.nPowTargetSpacing = 11;
    CheckRollingSugarShield(window, chain[681], params);
    params.nPowMaxAdjustUp = 7;
    params.nPowMaxAdjustDown = 50;
    CheckRollingSugarShield(window, chain[682], params);
    params.powLimit = ArithToUint256(UintToArith256(params.powLimit) / arith_uint256{2});
    CheckRollingSugarShield(window, chain[683], params);
    params.hashGenesisBlock = uint256{1};
    CheckRollingSugarShield(window, chain[684], params);
    const auto replacement{params};
    CheckRollingSugarShield(window, chain[685], replacement);
}

BOOST_AUTO_TEST_CASE(sugarshield_rolling_fallback_and_explicit_lifetime_reset)
{
    auto params{CreateChainParams(*m_node.args, ChainType::MAIN)->GetConsensus()};
    auto chain{RollingSugarShieldChain(1000, params)};
    SugarShieldTargetWindow window;
    CheckRollingSugarShield(window, chain[700], params);
    params.nPowAveragingWindow = SugarShieldTargetWindow::MAX_WINDOW + 1;
    CheckRollingSugarShield(window, chain[701], params);
    const auto baseline{BitcoinMainnetPowParams()};
    CheckRollingSugarShield(window, chain[702], baseline);
    window.Reset();
    std::vector<CBlockIndex>().swap(chain);
    params.nPowAveragingWindow = 510;
    chain = RollingSugarShieldChain(800, params);
    for (size_t i{600}; i < chain.size(); ++i) CheckRollingSugarShield(window, chain[i], params);
}

BOOST_AUTO_TEST_SUITE_END()
