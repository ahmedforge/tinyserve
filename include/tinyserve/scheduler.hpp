#pragma once

#include "tinyserve/block_manager.hpp"
#include "tinyserve/model.hpp"

#include <functional>
#include <map>
#include <unordered_set>

namespace tinyserve {
enum class BatchMode { continuous, static_batch };
enum class Submission { accepted, duplicate_id, invalid_length, too_large };

struct SchedulerConfig {
    std::size_t max_batch_size = 8;
    std::size_t max_batched_tokens = 512;
    BatchMode mode = BatchMode::continuous;
};

struct Emission {
    SequenceId id;
    Token token;
    bool finished;
};

struct StepResult {
    std::size_t batch_size = 0;
    std::size_t prefill_tokens = 0;
    std::vector<Emission> emissions;
};

// Single-threaded. The scheduler exclusively manages the pool's sequence tables.
class Scheduler {
public:
    Scheduler(Model& model, BlockManager& pool, SchedulerConfig config = {});
    ~Scheduler();
    Scheduler(const Scheduler&) = delete;
    Scheduler& operator=(const Scheduler&) = delete;

    [[nodiscard]] Submission submit(Request request);
    [[nodiscard]] StepResult step();
    std::size_t waiting() const { return waiting_.size(); }
    std::size_t running() const { return running_.size(); }
    bool empty() const { return active_.empty(); }

private:
    void admit();
    // Equivalent keys retain insertion order, giving FCFS within a priority.
    using Queue = std::multimap<int, Sequence, std::greater<int>>;
    Model& model_;
    BlockManager& pool_;
    SchedulerConfig config_;
    Queue waiting_;
    Queue running_;
    std::unordered_set<SequenceId> active_;
};
}  // namespace tinyserve
