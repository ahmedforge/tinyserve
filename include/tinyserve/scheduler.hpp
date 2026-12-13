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
    bool prefix_cache = true;
    bool tenant_fairness = false;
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
    std::vector<SequenceId> preempted;
    std::vector<SequenceId> cache_hits;
};

// Single-threaded. The scheduler exclusively manages the pool's sequence tables.
class Scheduler {
public:
    Scheduler(Model& model, BlockManager& pool, SchedulerConfig config = {});
    ~Scheduler();
    Scheduler(const Scheduler&) = delete;
    Scheduler& operator=(const Scheduler&) = delete;

    [[nodiscard]] Submission submit(Request request);
    bool cancel(SequenceId id);
    void set_mode(BatchMode mode) { config_.mode = mode; }
    const SchedulerConfig& config() const { return config_; }
    const auto& running_sequences() const { return running_; }
    const auto& waiting_sequences() const { return waiting_; }
    [[nodiscard]] StepResult step();
    std::size_t waiting() const { return waiting_.size(); }
    std::size_t running() const { return running_.size(); }
    bool empty() const { return active_.empty(); }
    std::uint64_t preemptions() const { return preemptions_; }
    const CacheStats& cache_stats() const { return pool_.cache_stats(); }

private:
    void admit();
    bool grow(SequenceId id, std::size_t count, StepResult& result);
    bool advance(Sequence& seq, std::size_t allowance, StepResult& result,
                 std::vector<Sequence*>& decode);
    // Equivalent keys retain insertion order, including within each tenant.
    using Queue = std::multimap<int, Sequence, std::greater<int>>;
    Queue::iterator next_waiter();
    std::map<int, std::string> last_tenant_;
    Model& model_;
    BlockManager& pool_;
    SchedulerConfig config_;
    Queue waiting_;
    Queue running_;
    std::unordered_set<SequenceId> active_;
    std::uint64_t preemptions_ = 0;
};
}  // namespace tinyserve
