#include "tinyserve/scheduler.hpp"

#include <gtest/gtest.h>

#include <map>
#include <set>
#include <utility>

namespace tinyserve {
namespace {
Request job(SequenceId id, std::vector<Token> prompt, std::size_t count, int priority = 0) {
    return {id, "test", priority, std::move(prompt), {id + 123, count}};
}

void check_ownership(const BlockManager& pool, const std::vector<SequenceId>& ids) {
    std::vector<std::size_t> refs(pool.total_blocks());
    for (auto id : ids) {
        const auto* table = pool.table(id);
        if (!table) continue;
        EXPECT_EQ(table->blocks.size(), (table->tokens + pool.block_size() - 1) /
                                         pool.block_size());
        for (auto block : table->blocks) ++refs.at(block);
    }
    std::set<BlockId> free(pool.free_list().begin(), pool.free_list().end());
    EXPECT_EQ(free.size(), pool.free_blocks());
    for (BlockId i = 0; i < refs.size(); ++i) {
        if (pool.cached_hashes()[i]) ++refs[i];
        EXPECT_EQ(free.count(i) != 0, refs[i] == 0);
    }
    EXPECT_EQ(refs, pool.ref_counts());
    EXPECT_EQ(pool.free_blocks() + pool.used_blocks(), pool.total_blocks());
}

TEST(PrefixCache, FullPrefixesShareBlocksButPartialTailsRemainPrivate) {
    for (bool enabled : {false, true}) {
        SimulatedModel model;
        BlockManager pool(8, 2);
        Scheduler scheduler(model, pool, {2, 16, BatchMode::continuous, enabled});
        ASSERT_EQ(scheduler.submit(job(1, {1, 2, 3, 4, 5}, 2)), Submission::accepted);
        ASSERT_EQ(scheduler.submit(job(2, {1, 2, 3, 4, 6}, 2)), Submission::accepted);
        const auto step = scheduler.step();
        EXPECT_EQ(step.prefill_tokens, enabled ? 6u : 10u);
        EXPECT_EQ(pool.used_blocks(), enabled ? 4u : 6u);
        ASSERT_NE(pool.table(1), nullptr);
        ASSERT_NE(pool.table(2), nullptr);
        const auto& a = pool.table(1)->blocks;
        const auto& b = pool.table(2)->blocks;
        ASSERT_EQ(a.size(), 3u);
        ASSERT_EQ(b.size(), 3u);
        EXPECT_EQ(a[0] == b[0], enabled);
        EXPECT_EQ(a[1] == b[1], enabled);
        EXPECT_NE(a[2], b[2]);
        EXPECT_EQ(pool.ref_counts()[a[0]], enabled ? 3u : 1u);
        EXPECT_EQ(scheduler.cache_stats().prefix_hit_blocks, enabled ? 2u : 0u);
        EXPECT_EQ(scheduler.cache_stats().prefix_miss_blocks, enabled ? 2u : 0u);
        EXPECT_EQ(scheduler.cache_stats().evictions, 0u);
        EXPECT_EQ(scheduler.preemptions(), 0u);
        check_ownership(pool, {1, 2});
        EXPECT_FALSE(pool.evict_lru());
        for (int i = 0; i < 2; ++i) (void)scheduler.step();
        EXPECT_TRUE(scheduler.empty());
        EXPECT_EQ(pool.used_blocks(), enabled ? 2u : 0u);
        check_ownership(pool, {1, 2});
    }
}

TEST(PrefixCache, IdenticalSuffixWithDifferentParentsIsNotAHit) {
    SimulatedModel model;
    BlockManager pool(8, 2);
    Scheduler scheduler(model, pool);
    ASSERT_EQ(scheduler.submit(job(1, {1, 2, 3, 4}, 1)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(job(2, {2, 1, 3, 4}, 1)), Submission::accepted);
    EXPECT_EQ(scheduler.step().prefill_tokens, 8u);
    EXPECT_EQ(scheduler.cache_stats().prefix_hit_blocks, 0u);
    EXPECT_EQ(scheduler.cache_stats().prefix_miss_blocks, 4u);
    EXPECT_EQ(pool.used_blocks(), 4u);
    check_ownership(pool, {1, 2});
}

TEST(PrefixCache, ConcurrentPartialMissesCoalesceOnPublication) {
    SimulatedModel model;
    BlockManager pool(5, 2);
    Scheduler scheduler(model, pool, {2, 2});
    for (auto id : {1u, 2u})
        ASSERT_EQ(scheduler.submit(job(id, {7, 8}, 1)), Submission::accepted);
    EXPECT_EQ(scheduler.step().prefill_tokens, 2u);
    EXPECT_EQ(pool.used_blocks(), 2u);
    EXPECT_EQ(scheduler.step().prefill_tokens, 2u);
    EXPECT_EQ(pool.used_blocks(), 1u);
    EXPECT_EQ(scheduler.cache_stats().prefix_miss_blocks, 2u);
    EXPECT_EQ(scheduler.cache_stats().prefix_hit_blocks, 0u);
    check_ownership(pool, {1, 2});
}

TEST(PrefixCache, EvictionSkipsPinnedEntriesAndHonorsLastUse) {
    SimulatedModel model;
    BlockManager pool(4, 2);
    Scheduler scheduler(model, pool, {1, 8});
    auto complete = [&](SequenceId id, Token value) {
        ASSERT_EQ(scheduler.submit(job(id, {value, value}, 1)), Submission::accepted);
        for (int i = 0; i < 2 && !scheduler.empty(); ++i) (void)scheduler.step();
        ASSERT_TRUE(scheduler.empty());
    };
    complete(1, 10);
    complete(2, 20);
    complete(3, 30);
    complete(4, 10);  // Refresh the oldest block. 20 is now the LRU.
    ASSERT_TRUE(pool.evict_lru());
    EXPECT_EQ(scheduler.cache_stats().evictions, 1u);
    complete(5, 10);
    complete(6, 30);
    EXPECT_EQ(scheduler.cache_stats().prefix_hit_blocks, 3u);
    EXPECT_EQ(scheduler.cache_stats().prefix_miss_blocks, 3u);
    ASSERT_EQ(scheduler.submit(job(7, {20, 20}, 2)), Submission::accepted);
    EXPECT_EQ(scheduler.step().prefill_tokens, 2u);
    EXPECT_EQ(scheduler.cache_stats().prefix_miss_blocks, 4u);
    const auto pinned = pool.table(7)->blocks.front();
    ASSERT_TRUE(pool.evict_lru());
    ASSERT_TRUE(pool.evict_lru());
    EXPECT_FALSE(pool.evict_lru());
    EXPECT_TRUE(pool.cached_hashes()[pinned].has_value());
    EXPECT_EQ(pool.ref_counts()[pinned], 2u);
    EXPECT_EQ(scheduler.cache_stats().evictions, 3u);
    check_ownership(pool, {7});
}

TEST(Preemption, EvictsIdleCacheBeforeInterruptingRunningSequences) {
    SimulatedModel model;
    BlockManager pool(2, 2);
    Scheduler scheduler(model, pool);
    ASSERT_EQ(scheduler.submit(job(1, {1, 1}, 1)), Submission::accepted);
    (void)scheduler.step();
    (void)scheduler.step();
    ASSERT_EQ(scheduler.submit(job(2, {2, 2, 3}, 1)), Submission::accepted);
    EXPECT_EQ(scheduler.step().prefill_tokens, 3u);
    EXPECT_EQ(scheduler.cache_stats().evictions, 1u);
    EXPECT_EQ(scheduler.preemptions(), 0u);
    check_ownership(pool, {2});
}

TEST(PrefixCache, SkipsAnOlderPinnedBlockWhenANewerBlockIsIdle) {
    SimulatedModel model;
    BlockManager pool(5, 2);
    Scheduler scheduler(model, pool);
    ASSERT_EQ(scheduler.submit(job(1, {1, 2}, 4)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(job(2, {3, 4}, 1)), Submission::accepted);
    (void)scheduler.step();
    const auto pinned = pool.table(1)->blocks.front();
    const auto idle = pool.table(2)->blocks.front();
    (void)scheduler.step();
    ASSERT_TRUE(pool.evict_lru());
    EXPECT_EQ(pool.ref_counts()[pinned], 2u);
    EXPECT_EQ(pool.ref_counts()[idle], 0u);
    EXPECT_FALSE(pool.evict_lru());
    check_ownership(pool, {1, 2});
}

TEST(Preemption, YoungestLowestPriorityVictimReturnsAheadOfPeers) {
    SimulatedModel model;
    BlockManager pool(4, 2);
    Scheduler scheduler(model, pool, {3, 12, BatchMode::continuous, false});
    ASSERT_EQ(scheduler.submit(job(8, {8}, 3)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(job(2, {2}, 3)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(job(3, {3, 3, 3, 3}, 1, 5)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(job(4, {4}, 1)), Submission::accepted);
    EXPECT_EQ(scheduler.step().prefill_tokens, 6u);
    const auto second = scheduler.step();
    EXPECT_EQ(second.preempted, (std::vector<SequenceId>{2}));
    EXPECT_EQ(scheduler.preemptions(), 1u);
    EXPECT_EQ(pool.table(2), nullptr);
    EXPECT_NE(pool.table(8), nullptr);
    EXPECT_EQ(scheduler.waiting(), 2u);
    ASSERT_EQ(scheduler.submit(job(5, {5}, 1, 1)), Submission::accepted);
    (void)scheduler.step();
    EXPECT_NE(pool.table(2), nullptr);
    EXPECT_EQ(pool.table(4), nullptr);
    check_ownership(pool, {8, 2, 3, 4, 5});
}

TEST(Preemption, RecomputePreservesEveryEmittedTokenUnderPressure) {
    using Outputs = std::map<SequenceId, std::vector<Token>>;
    auto run = [](std::size_t blocks, bool cache, BatchMode mode) {
        SimulatedModel model;
        BlockManager pool(blocks, 2);
        Scheduler scheduler(model, pool, {3, 4, mode, cache});
        Outputs outputs;
        std::set<SequenceId> terminal;
        std::size_t events = 0;
        bool interrupted_after_output = false;
        for (SequenceId id : {1u, 2u, 3u}) {
            EXPECT_EQ(scheduler.submit(job(id, {7, 8, static_cast<Token>(id)}, 6)),
                      Submission::accepted);
        }
        for (int i = 0; i < 150 && !scheduler.empty(); ++i) {
            const auto step = scheduler.step();
            EXPECT_LE(step.prefill_tokens + step.emissions.size(), 4u);
            for (auto id : step.preempted) {
                ++events;
                EXPECT_EQ(pool.table(id), nullptr);
                if (!outputs[id].empty()) interrupted_after_output = true;
            }
            for (const auto& event : step.emissions) {
                EXPECT_EQ(terminal.count(event.id), 0u);
                outputs[event.id].push_back(event.token);
                if (event.finished) {
                    EXPECT_TRUE(terminal.insert(event.id).second);
                }
            }
            check_ownership(pool, {1, 2, 3});
        }
        EXPECT_TRUE(scheduler.empty());
        EXPECT_EQ(terminal.size(), 3u);
        for (auto id : {1u, 2u, 3u}) EXPECT_EQ(outputs[id].size(), 6u);
        EXPECT_EQ(scheduler.preemptions(), events);
        if (blocks == 7) {
            EXPECT_GT(events, 0u);
            EXPECT_TRUE(interrupted_after_output);
        } else {
            EXPECT_EQ(events, 0u);
        }
        return outputs;
    };
    const auto baseline = run(20, false, BatchMode::continuous);
    for (auto mode : {BatchMode::continuous, BatchMode::static_batch}) {
        EXPECT_EQ(run(7, false, mode), baseline);
        EXPECT_EQ(run(7, true, mode), baseline);
    }
}
}  // namespace
}  // namespace tinyserve
