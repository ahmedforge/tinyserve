#include "tinyserve/block_manager.hpp"

#include <gtest/gtest.h>

#include <algorithm>
#include <array>
#include <limits>
#include <optional>
#include <random>
#include <stdexcept>

namespace tinyserve {
namespace {
TEST(BlockManager, ForkSharesFullBlocksAndSplitsOnlyTheWrittenTail) {
    BlockManager pool(4, 4);
    ASSERT_EQ(pool.allocate(1, 6), Result::ok);
    ASSERT_EQ(pool.fork(1, 2), Result::ok);
    const auto original = pool.table(1)->blocks;
    ASSERT_EQ(original.size(), 2u);
    EXPECT_EQ(pool.table(2)->blocks, original);
    EXPECT_EQ(pool.ref_counts()[original[0]], 2u);
    EXPECT_EQ(pool.ref_counts()[original[1]], 2u);
    ASSERT_EQ(pool.append(2, 3), Result::ok);
    EXPECT_EQ(pool.table(1)->blocks, original);
    EXPECT_EQ(pool.table(1)->tokens, 6u);
    ASSERT_EQ(pool.table(2)->blocks.size(), 3u);
    EXPECT_EQ(pool.table(2)->blocks[0], original[0]);
    EXPECT_NE(pool.table(2)->blocks[1], original[1]);
    EXPECT_EQ(pool.ref_counts()[original[1]], 1u);
    EXPECT_EQ(pool.free_blocks(), 0u);
    EXPECT_EQ(pool.append(1, 2), Result::ok);
    EXPECT_EQ(pool.free(1), Result::ok);
    EXPECT_EQ(pool.free_blocks(), 1u);
    EXPECT_EQ(pool.free(2), Result::ok);
    EXPECT_EQ(pool.free_blocks(), 4u);
}

TEST(BlockManager, ExhaustionDoesNotPartiallyModifyTablesOrOwnership) {
    BlockManager pool(2, 4);
    ASSERT_EQ(pool.allocate(1, 3), Result::ok);
    ASSERT_EQ(pool.fork(1, 2), Result::ok);
    const auto before = pool.table(1)->blocks;
    const auto refs = pool.ref_counts();
    const auto available = pool.free_list();
    EXPECT_EQ(pool.append(2, 2), Result::out_of_memory);
    EXPECT_EQ(pool.allocate(3, 5), Result::out_of_memory);
    EXPECT_EQ(pool.table(3), nullptr);
    EXPECT_EQ(pool.table(2)->tokens, 3u);
    EXPECT_EQ(pool.table(2)->blocks, before);
    EXPECT_EQ(pool.table(1)->blocks, before);
    EXPECT_EQ(pool.ref_counts(), refs);
    EXPECT_EQ(pool.free_list(), available);
    EXPECT_EQ(pool.append(2, 1), Result::ok);
    EXPECT_EQ(pool.append(2, std::numeric_limits<std::size_t>::max()),
              Result::out_of_memory);
    EXPECT_EQ(pool.table(2)->tokens, 4u);
}

TEST(BlockManager, FullTailRemainsSharedOnAppend) {
    BlockManager pool(2, 4);
    ASSERT_EQ(pool.allocate(1, 4), Result::ok);
    ASSERT_EQ(pool.fork(1, 2), Result::ok);
    ASSERT_EQ(pool.append(1), Result::ok);
    EXPECT_EQ(pool.table(1)->blocks.front(), pool.table(2)->blocks.front());
    EXPECT_EQ(pool.ref_counts()[pool.table(2)->blocks.front()], 2u);
    EXPECT_EQ(pool.free(2), Result::ok);
    EXPECT_EQ(pool.free(1), Result::ok);
    EXPECT_EQ(pool.free_blocks(), 2u);
}

TEST(BlockManager, EmptyTablesAndInvalidOperations) {
    EXPECT_THROW(BlockManager(2, 0), std::invalid_argument);
    BlockManager pool(0, 4);
    EXPECT_EQ(pool.allocate(0, 0), Result::ok);
    EXPECT_EQ(pool.allocate(0, 1), Result::already_exists);
    EXPECT_EQ(pool.fork(0, 0), Result::already_exists);
    EXPECT_EQ(pool.fork(1, 2), Result::not_found);
    EXPECT_EQ(pool.append(0, 0), Result::ok);
    EXPECT_EQ(pool.append(0), Result::out_of_memory);
    EXPECT_EQ(pool.free(0), Result::ok);
    EXPECT_EQ(pool.free(0), Result::not_found);
    EXPECT_EQ(pool.append(0), Result::not_found);
}

using Lengths = std::array<std::optional<std::size_t>, 24>;

void check_pool(const BlockManager& pool, const Lengths& lengths) {
    std::vector<std::size_t> expected(pool.total_blocks());
    for (SequenceId id = 0; id < lengths.size(); ++id) {
        const auto* table = pool.table(id);
        ASSERT_EQ(table != nullptr, lengths[id].has_value());
        if (!table) continue;
        ASSERT_EQ(table->tokens, *lengths[id]);
        ASSERT_EQ(table->blocks.size(), (*lengths[id] + 3) / 4);
        std::vector<bool> seen(pool.total_blocks());
        for (auto block : table->blocks) {
            ASSERT_LT(block, pool.total_blocks());
            ASSERT_FALSE(seen[block]);
            seen[block] = true;
            ++expected[block];
        }
    }
    ASSERT_EQ(pool.ref_counts(), expected);
    std::vector<bool> available(pool.total_blocks());
    for (auto block : pool.free_list()) {
        ASSERT_LT(block, pool.total_blocks());
        ASSERT_FALSE(available[block]);
        available[block] = true;
    }
    for (BlockId b = 0; b < expected.size(); ++b)
        ASSERT_EQ(available[b], expected[b] == 0);
    const std::size_t used = std::count_if(expected.begin(), expected.end(),
                                           [](auto count) { return count > 0; });
    ASSERT_EQ(pool.used_blocks(), used);
    ASSERT_EQ(pool.free_blocks() + used, pool.total_blocks());
}

TEST(BlockManager, SeededRandomOperationsPreserveInvariants) {
    BlockManager pool(32, 4);
    std::mt19937 rng(0x5eed);
    Lengths lengths{};
    for (int step = 0; step < 10000; ++step) {
        SCOPED_TRACE(step);
        const SequenceId id = rng() % lengths.size();
        const SequenceId child = rng() % lengths.size();
        const std::size_t n = rng() % 17;
        switch (rng() % 4) {
        case 0: {
            const auto expected = lengths[id] ? Result::already_exists :
                (n + 3) / 4 > pool.free_blocks() ? Result::out_of_memory : Result::ok;
            ASSERT_EQ(pool.allocate(id, n), expected);
            if (expected == Result::ok) lengths[id] = n;
            break;
        }
        case 1: {
            if (!lengths[id]) {
                ASSERT_EQ(pool.append(id, n), Result::not_found);
                break;
            }
            const auto tail = *lengths[id] % 4;
            const auto room = tail ? 4 - tail : 0;
            std::size_t needed = n > room ? (n - room + 3) / 4 : 0;
            if (n && tail && pool.ref_counts()[pool.table(id)->blocks.back()] > 1)
                ++needed;
            const auto expected = needed > pool.free_blocks() ? Result::out_of_memory : Result::ok;
            ASSERT_EQ(pool.append(id, n), expected);
            if (expected == Result::ok) *lengths[id] += n;
            break;
        }
        case 2:
            ASSERT_EQ(pool.free(id), lengths[id] ? Result::ok : Result::not_found);
            lengths[id].reset();
            break;
        case 3: {
            const auto expected = !lengths[id] ? Result::not_found :
                lengths[child] ? Result::already_exists : Result::ok;
            ASSERT_EQ(pool.fork(id, child), expected);
            if (expected == Result::ok) lengths[child] = lengths[id];
            break;
        }
        }
        ASSERT_NO_FATAL_FAILURE(check_pool(pool, lengths));
    }
    for (SequenceId id = 0; id < lengths.size(); ++id) {
        if (lengths[id]) {
            ASSERT_EQ(pool.free(id), Result::ok);
            lengths[id].reset();
            ASSERT_NO_FATAL_FAILURE(check_pool(pool, lengths));
        }
    }
    EXPECT_EQ(pool.free_blocks(), pool.total_blocks());
}
}  // namespace
}  // namespace tinyserve
