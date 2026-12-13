#include "tinyserve/scheduler.hpp"

#include <gtest/gtest.h>

#include <array>
#include <chrono>
#include <limits>
#include <set>
#include <stdexcept>

namespace tinyserve {
namespace {
using namespace std::chrono_literals;

Request request(SequenceId id, std::size_t target, int priority = 0,
                std::size_t prompt_size = 1) {
    return {id, "tenant", priority, std::vector<Token>(prompt_size, 42), {123, target}};
}

TEST(SimulatedModel, TokensDependOnSeedPromptAndPositionOnly) {
    SimulatedModel model;
    Sequence a{request(1, 4, 0, 3), {}};
    Sequence b{request(2, 4, 5, 3), {}};
    auto different_seed = a;
    auto different_prompt = a;
    ++different_seed.request.sampling.seed;
    ++different_prompt.request.prompt[1];
    model.prefill(a, 3);
    model.prefill(b, 1);
    model.prefill(b, 2);
    model.prefill(different_seed, 3);
    model.prefill(different_prompt, 3);
    for (int i = 0; i < 4; ++i) {
        model.decode_step({&a});
        model.decode_step({&different_seed, &b, &different_prompt});
    }
    ASSERT_EQ(a.generated.size(), 4u);
    EXPECT_EQ(a.generated, b.generated);
    EXPECT_NE(a.generated[0], a.generated[1]);
    EXPECT_NE(a.generated, different_seed.generated);
    EXPECT_NE(a.generated, different_prompt.generated);
}

TEST(SimulatedModel, ChargesOnlyProcessedPromptTokensAndDecodedSequences) {
    SimulatedModel model({ClockMode::virtual_time, 7us, 11us});
    Sequence a{request(1, 2, 0, 5), {}};
    Sequence b{request(2, 1, 0, 0), {}};
    model.prefill(a, 2);
    EXPECT_EQ(model.elapsed(), 14us);
    model.prefill(a, 3);
    EXPECT_EQ(model.elapsed(), 35us);
    model.decode_step({&a, &b});
    EXPECT_EQ(model.elapsed(), 57us);
    model.decode_step({&a});
    EXPECT_EQ(model.elapsed(), 68us);
    SimulatedModel real({ClockMode::real_time, 1us, 1us});
    Sequence c{request(3, 1), {}};
    real.prefill(c, 1);
    real.decode_step({&c});
    EXPECT_EQ(real.elapsed(), 2us);
}

TEST(Scheduler, HigherPriorityWinsContentionAndTiesAreFirstComeFirstServed) {
    SimulatedModel model;
    BlockManager pool(16, 4);
    Scheduler scheduler(model, pool, {1, 8});
    ASSERT_EQ(scheduler.submit(request(1, 1, 0, 0)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(request(5, 1, 7, 0)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(request(3, 1, 7, 0)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(request(2, 1, -1, 0)), Submission::accepted);
    for (auto id : {5u, 3u, 1u, 2u}) {
        const auto step = scheduler.step();
        ASSERT_EQ(step.emissions.size(), 1u);
        EXPECT_EQ(step.emissions.front().id, id);
        EXPECT_TRUE(step.emissions.front().finished);
    }
    EXPECT_TRUE(scheduler.empty());
}

TEST(Scheduler, TenantRotationWrapsAndPreservesPriorityAndTenantOrder) {
    for (bool fair : {false, true}) {
        SimulatedModel model;
        BlockManager pool(16, 4);
        Scheduler scheduler(model, pool, {1, 8, BatchMode::continuous, true, fair});
        const std::array<const char*, 7> tenants{"b", "b", "b", "a", "c", "a", "a"};
        for (std::size_t i = 0; i < tenants.size(); ++i) {
            auto r = request(i + 1, 1, i == 6 ? 1 : 0, 0);
            r.tenant = tenants[i];
            ASSERT_EQ(scheduler.submit(r), Submission::accepted);
        }
        const std::vector<SequenceId> rotated{7, 1, 5, 4, 2, 6, 3};
        const std::vector<SequenceId> fifo{7, 1, 2, 3, 4, 5, 6};
        for (auto id : fair ? rotated : fifo) {
            const auto result = scheduler.step();
            ASSERT_EQ(result.emissions.size(), 1u);
            EXPECT_EQ(result.emissions.front().id, id);
        }
        EXPECT_TRUE(scheduler.empty());
    }
}

TEST(Scheduler, FairBatchFillsSpareSlotsAndResetsAfterCancellation) {
    SimulatedModel model;
    BlockManager pool(16, 4);
    Scheduler scheduler(model, pool, {3, 8, BatchMode::continuous, true, true});
    for (auto id : {1u, 2u, 3u, 4u, 5u}) {
        auto r = request(id, 1, 0, 0);
        r.tenant = id == 5 ? "b" : "a";
        ASSERT_EQ(scheduler.submit(r), Submission::accepted);
    }
    const auto batch = scheduler.step();
    ASSERT_EQ(batch.emissions.size(), 3u);
    EXPECT_EQ(batch.emissions[0].id, 1u);
    EXPECT_EQ(batch.emissions[1].id, 5u);
    EXPECT_EQ(batch.emissions[2].id, 2u);
    ASSERT_TRUE(scheduler.cancel(3));
    ASSERT_TRUE(scheduler.cancel(4));
    for (auto id : {6u, 7u}) {
        auto r = request(id, 1, 0, 0);
        r.tenant = id == 6 ? "z" : "b";
        ASSERT_EQ(scheduler.submit(r), Submission::accepted);
    }
    const auto fresh = scheduler.step();
    ASSERT_EQ(fresh.emissions.size(), 2u);
    EXPECT_EQ(fresh.emissions.front().id, 6u);
}

TEST(Scheduler, MixedPrefillAndDecodeRespectOneSharedBudget) {
    SimulatedModel model({ClockMode::virtual_time, 1us, 10us});
    BlockManager pool(16, 4);
    Scheduler scheduler(model, pool, {2, 4});
    ASSERT_EQ(scheduler.submit(request(1, 1, 0, 7)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(request(2, 3, 0, 0)), Submission::accepted);
    ASSERT_EQ(scheduler.submit(request(3, 1)), Submission::accepted);
    for (const auto count : {3u, 3u, 1u}) {
        const auto step = scheduler.step();
        EXPECT_EQ(step.batch_size, 2u);
        EXPECT_EQ(step.prefill_tokens, count);
        ASSERT_EQ(step.emissions.size(), 1u);
        EXPECT_EQ(step.emissions[0].id, 2u);
        EXPECT_EQ(scheduler.waiting(), 1u);
    }
    EXPECT_EQ(model.elapsed(), 37us);
    const auto fourth = scheduler.step();
    EXPECT_EQ(fourth.prefill_tokens, 1u);
    ASSERT_EQ(fourth.emissions.size(), 1u);
    EXPECT_EQ(fourth.emissions.front().id, 1u);
    EXPECT_EQ(scheduler.step().emissions.size(), 1u);
    EXPECT_TRUE(scheduler.empty());
}

TEST(Scheduler, NoLossOrDuplicateTerminalsAcrossMixedArrivals) {
    constexpr std::size_t total = 96;
    for (auto mode : {BatchMode::continuous, BatchMode::static_batch}) {
        SimulatedModel model;
        BlockManager pool(20, 4);
        Scheduler scheduler(model, pool, {6, 3, mode, false});
        std::array<std::size_t, total> received{};
        std::set<SequenceId> finished;
        for (std::size_t tick = 0; tick < 2000; ++tick) {
            if (tick < total) {
                auto req = request(tick, tick % 7 + 1, static_cast<int>(tick % 3), tick % 12);
                ASSERT_EQ(scheduler.submit(req), Submission::accepted);
                EXPECT_EQ(scheduler.submit(req), Submission::duplicate_id);
            }
            if (scheduler.empty() && tick >= total) break;
            const auto step = scheduler.step();
            EXPECT_GT(step.batch_size, 0u);
            EXPECT_LE(step.batch_size, 3u);
            EXPECT_LE(step.prefill_tokens + step.emissions.size(), 3u);
            std::set<SequenceId> seen;
            for (const auto& event : step.emissions) {
                ASSERT_LT(event.id, total);
                EXPECT_TRUE(seen.insert(event.id).second);
                EXPECT_EQ(finished.count(event.id), 0u);
                ++received[event.id];
                EXPECT_EQ(event.finished, received[event.id] == event.id % 7 + 1);
                if (event.finished) {
                    EXPECT_TRUE(finished.insert(event.id).second);
                }
            }
        }
        EXPECT_EQ(finished.size(), total);
        for (std::size_t id = 0; id < total; ++id)
            EXPECT_EQ(received[id], id % 7 + 1);
        EXPECT_TRUE(scheduler.empty());
        EXPECT_EQ(pool.used_blocks(), 0u);
        EXPECT_EQ(scheduler.step().batch_size, 0u);
    }
}

TEST(Scheduler, ContinuousRefillsVacanciesWhileStaticWaitsForEntireCohort) {
    struct Trace {
        std::array<std::vector<Token>, 4> output;
        std::array<int, 4> finish_step{};
    };
    auto run = [](BatchMode mode) {
        SimulatedModel model;
        BlockManager pool(16, 4);
        Scheduler scheduler(model, pool, {2, 8, mode});
        Trace trace;
        for (SequenceId id = 0; id < 4; ++id)
            EXPECT_EQ(scheduler.submit(request(id, id == 1 ? 4 : 1)), Submission::accepted);
        for (int tick = 1; tick <= 10 && !scheduler.empty(); ++tick) {
            const auto step = scheduler.step();
            for (const auto& e : step.emissions) {
                trace.output.at(e.id).push_back(e.token);
                if (e.finished) trace.finish_step.at(e.id) = tick;
            }
        }
        EXPECT_TRUE(scheduler.empty());
        return trace;
    };
    const auto continuous = run(BatchMode::continuous);
    const auto fixed = run(BatchMode::static_batch);
    EXPECT_EQ(continuous.output, fixed.output);
    EXPECT_EQ(continuous.finish_step, (std::array<int, 4>{2, 5, 4, 6}));
    EXPECT_EQ(fixed.finish_step, (std::array<int, 4>{2, 5, 7, 7}));
}

TEST(Scheduler, AllocatesOnDemandAndReleasesBlocksOnDestruction) {
    SimulatedModel model;
    BlockManager pool(2, 4);
    {
        Scheduler scheduler(model, pool, {2, 8});
        ASSERT_EQ(scheduler.submit(request(1, 4)), Submission::accepted);
        ASSERT_EQ(scheduler.submit(request(2, 1)), Submission::accepted);
        EXPECT_EQ(scheduler.step().batch_size, 2u);
        EXPECT_EQ(pool.used_blocks(), 2u);
        EXPECT_EQ(scheduler.waiting(), 0u);
        EXPECT_EQ(scheduler.submit(request(1, 1)), Submission::duplicate_id);
        EXPECT_EQ(scheduler.step().emissions.size(), 2u);
        EXPECT_EQ(pool.used_blocks(), 1u);
        EXPECT_EQ(scheduler.running(), 1u);
        EXPECT_NE(pool.table(1), nullptr);
        EXPECT_EQ(pool.table(2), nullptr);
    }
    EXPECT_EQ(pool.free_blocks(), 2u);
}

TEST(Scheduler, RejectsImpossibleRequestsWithoutBlockingTheQueue) {
    SimulatedModel model;
    BlockManager pool(1, 4);
    EXPECT_THROW(Scheduler(model, pool, {0, 1}), std::invalid_argument);
    EXPECT_THROW(Scheduler(model, pool, {1, 0}), std::invalid_argument);
    Scheduler scheduler(model, pool);
    EXPECT_EQ(scheduler.submit(request(1, 0)), Submission::invalid_length);
    EXPECT_EQ(scheduler.submit(request(2, 4)), Submission::too_large);
    EXPECT_EQ(scheduler.submit(request(3, std::numeric_limits<std::size_t>::max())),
              Submission::too_large);
    EXPECT_TRUE(scheduler.empty());
    EXPECT_EQ(scheduler.submit(request(4, 1, 0, 0)), Submission::accepted);
    EXPECT_EQ(scheduler.step().emissions.size(), 1u);
    EXPECT_TRUE(scheduler.empty());
}
}  // namespace
}  // namespace tinyserve
