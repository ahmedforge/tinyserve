#include "tinyserve/scheduler.hpp"

#include <algorithm>
#include <iterator>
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

Scheduler::Queue::iterator Scheduler::next_waiter() {
    auto first = waiting_.begin();
    if (!config_.tenant_fairness) return first;
    const auto cursor = last_tenant_.find(first->first);
    if (cursor == last_tenant_.end()) return first;

    // Round-robin over tenant names in the highest priority class. Strict
    // comparisons keep the oldest queued request for each name. Wrap once.
    auto smallest = first;
    auto successor = waiting_.end();
    for (auto it = first; it != waiting_.end() && it->first == first->first; ++it) {
        const auto& name = it->second.request.tenant;
        if (name < smallest->second.request.tenant) smallest = it;
        if (name > cursor->second &&
            (successor == waiting_.end() || name < successor->second.request.tenant))
            successor = it;
    }
    return successor == waiting_.end() ? smallest : successor;
}

void Scheduler::admit() {
    if (config_.mode == BatchMode::static_batch && !running_.empty()) return;
    const auto limit = std::min(config_.max_batch_size, config_.max_batched_tokens);
    while (running_.size() < limit && !waiting_.empty()) {
        auto next = next_waiter();
        const auto& request = next->second.request;
        if (pool_.allocate(request.id, 0) != Result::ok) break;
        const int priority = next->first;
        running_.insert(waiting_.extract(next));
        if (config_.tenant_fairness) {
            if (waiting_.find(priority) == waiting_.end()) last_tenant_.erase(priority);
            else last_tenant_[priority] = request.tenant;
        }
    }
}

bool Scheduler::cancel(SequenceId id) {
    if (!active_.erase(id)) return false;
    for (auto* queue : {&running_, &waiting_}) {
        for (auto it = queue->begin(); it != queue->end(); ++it) {
            if (it->second.request.id != id) continue;
            if (queue == &running_) (void)pool_.free(id);
            const int priority = it->first;
            queue->erase(it);
            if (queue == &waiting_ && waiting_.find(priority) == waiting_.end())
                last_tenant_.erase(priority);
            return true;
        }
    }
    return false;
}

bool Scheduler::grow(SequenceId id, std::size_t count, StepResult& result) {
    while (pool_.append(id, count) == Result::out_of_memory) {
        if (pool_.evict_lru()) continue;
        // The last entry is the youngest in the lowest priority class.
        auto victim = running_.extract(std::prev(running_.end()));
        auto& seq = victim.mapped();
        const auto victim_id = seq.request.id;
        (void)pool_.free(victim_id);
        seq.prefilled = 0;
        seq.prompt_hash = 0;
        seq.replay_remaining = seq.generated.size();
        auto front = waiting_.lower_bound(victim.key());
        waiting_.insert(front, std::move(victim));
        result.preempted.push_back(victim_id);
        ++preemptions_;
        if (victim_id == id) return false;
    }
    return true;
}

bool Scheduler::advance(Sequence& seq, std::size_t allowance, StepResult& result,
                        std::vector<Sequence*>& decode) {
    const auto id = seq.request.id;
    const auto size = pool_.block_size();
    const auto prompt = seq.request.prompt.size();
    std::size_t processed = 0;
    while (processed < allowance && seq.prefilled < prompt) {
        if (config_.prefix_cache && seq.prefilled % size == 0 &&
            prompt - seq.prefilled >= size && pool_.reuse_prefix(seq)) {
            result.cache_hits.push_back(id);
            continue;
        }
        const auto count = std::min({prompt - seq.prefilled, allowance - processed,
                                     size - seq.prefilled % size});
        if (!grow(id, count, result)) return false;
        model_.prefill(seq, count);
        processed += count;
        result.prefill_tokens += count;
        if (config_.prefix_cache && seq.prefilled % size == 0) pool_.cache_prefix(seq);
    }
    if (processed < allowance && seq.replay_remaining) {
        const auto count = std::min(allowance - processed, seq.replay_remaining);
        if (!grow(id, count, result)) return false;
        model_.prefill(seq, count);
        result.prefill_tokens += count;
        processed += count;
    }
    if (!processed) {
        if (!grow(id, 1, result)) return false;
        decode.push_back(&seq);
    }
    return true;
}

StepResult Scheduler::step() {
    admit();
    StepResult result;
    result.batch_size = running_.size();
    std::vector<Sequence*> decode;
    std::size_t visited = 0;
    for (auto it = running_.begin(); it != running_.end(); ++it) {
        // Victims are always at or after this iterator. Earlier decode pointers
        // remain valid, and a self-preemption ends the pass immediately.
        const auto remaining = running_.size() - ++visited;
        const auto budget = config_.max_batched_tokens - result.prefill_tokens - decode.size();
        if (!advance(it->second, budget - remaining, result, decode)) break;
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
