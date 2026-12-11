#include "tinyserve/scheduler.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <utility>

namespace tinyserve {
Scheduler::Scheduler(Model& model, BlockManager& pool, SchedulerConfig config)
    : model_(model), pool_(pool), config_(config) {
    if (!config.max_batch_size || !config.max_batched_tokens)
        throw std::invalid_argument("batch limits must be positive");
}

Scheduler::~Scheduler() {
    for (const auto& item : running_) (void)pool_.free(item.second.request.id);
}

Submission Scheduler::submit(Request request) {
    if (active_.count(request.id)) return Submission::duplicate_id;
    const auto target = request.sampling.max_new_tokens;
    if (!target) return Submission::invalid_length;
    if (target > std::numeric_limits<std::size_t>::max() - request.prompt.size() ||
        !pool_.fits(request.prompt.size() + target))
        return Submission::too_large;

    active_.insert(request.id);
    const int priority = request.priority;
    waiting_.emplace(priority, Sequence{std::move(request), {}});
    return Submission::accepted;
}

void Scheduler::admit() {
    if (config_.mode == BatchMode::static_batch && !running_.empty()) return;
    const auto limit = std::min(config_.max_batch_size, config_.max_batched_tokens);
    while (running_.size() < limit && !waiting_.empty()) {
        auto next = waiting_.begin();
        const auto& request = next->second.request;
        // Reserve the entire sequence so every admitted request can finish.
        const auto tokens = request.prompt.size() + request.sampling.max_new_tokens;
        if (pool_.allocate(request.id, tokens) != Result::ok) break;
        running_.insert(waiting_.extract(next));
    }
}

StepResult Scheduler::step() {
    admit();
    StepResult result;
    result.batch_size = running_.size();
    std::vector<Sequence*> decode;
    auto budget = config_.max_batched_tokens;
    auto remaining = running_.size();
    for (auto& item : running_) {
        auto& seq = item.second;
        --remaining;
        const auto pending = seq.request.prompt.size() - seq.prefilled;
        if (pending) {
            // Leave at least one token for each later member of the batch.
            const auto count = std::min(pending, budget - remaining);
            model_.prefill(seq, count);
            result.prefill_tokens += count;
            budget -= count;
        } else {
            decode.push_back(&seq);
            --budget;
        }
    }
    if (decode.empty()) return result;
    model_.decode_step(decode);
    for (const auto* seq : decode) {
        const bool done = seq->generated.size() == seq->request.sampling.max_new_tokens;
        result.emissions.push_back({seq->request.id, seq->generated.back(), done});
    }
    for (auto it = running_.begin(); it != running_.end();) {
        const auto& seq = it->second;
        if (seq.generated.size() == seq.request.sampling.max_new_tokens) {
            (void)pool_.free(seq.request.id);
            active_.erase(seq.request.id);
            it = running_.erase(it);
        } else {
            ++it;
        }
    }
    return result;
}
}  // namespace tinyserve
