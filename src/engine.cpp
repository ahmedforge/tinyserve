#include "tinyserve/engine.hpp"

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace tinyserve {
Engine::Engine(std::size_t blocks, std::size_t block_size, SchedulerConfig config,
               bool real_time)
    : pool_(blocks, block_size), scheduler_(model_, pool_, config),
      real_time_(real_time), worker_(&Engine::run, this) {}

Engine::~Engine() { shutdown(); }

SequenceId Engine::submit(Request request) {
    std::lock_guard lock(mutex_);
    if (stopping_) throw std::runtime_error("engine is shut down");
    const auto id = next_id_++;
    request.id = id;
    pending_.push_back(std::move(request));
    work_.notify_one();
    return id;
}

void Engine::record(const char* type, SequenceId id, bool terminal) {
    recent_.push_back({type, id, step_, std::nullopt});
    if (recent_.size() > 64) recent_.pop_front();
    if (terminal) {
        output_.push_back(recent_.back());
        ready_.notify_all();
    }
}

bool Engine::cancel(SequenceId id) {
    std::lock_guard lock(mutex_);
    auto it = std::find_if(pending_.begin(), pending_.end(),
                           [id](const Request& r) { return r.id == id; });
    if (it != pending_.end()) pending_.erase(it);
    else if (!scheduler_.cancel(id)) return false;
    record("cancelled", id, true);
    return true;
}

std::optional<Event> Engine::poll(std::chrono::milliseconds timeout) {
    std::unique_lock lock(mutex_);
    ready_.wait_for(lock, timeout, [&] { return stopping_ || !output_.empty(); });
    if (output_.empty()) return std::nullopt;
    const auto event = output_.front();
    output_.pop_front();
    return event;
}

void Engine::run() {
    for (;;) {
        std::unique_lock lock(mutex_);
        work_.wait(lock, [&] { return stopping_ || !pending_.empty() || !scheduler_.empty(); });
        if (stopping_) return;
        ++step_;
        while (!pending_.empty()) {
            const auto id = pending_.front().id;
            if (scheduler_.submit(std::move(pending_.front())) != Submission::accepted)
                record("rejected", id, true);
            pending_.pop_front();
        }
        const auto before = model_.elapsed();
        const auto batch = scheduler_.step();
        for (auto id : batch.cache_hits) record("cache_hit", id);
        for (auto id : batch.preempted) record("preempted", id);
        for (const auto& e : batch.emissions) {
            output_.push_back({"token", e.id, step_, e.token});
            if (e.finished) record("finished", e.id, true);
        }
        if (!batch.emissions.empty()) ready_.notify_all();
        // Pace the virtual model outside the critical section. Shutdown can
        // interrupt even a long simulated prefill without waiting for a sleep.
        if (real_time_)
            work_.wait_for(lock, model_.elapsed() - before, [&] { return stopping_; });
    }
}

void Engine::shutdown() {
    std::call_once(shutdown_once_, [this] {
        {
            std::lock_guard lock(mutex_);
            stopping_ = true;
            for (const auto& r : pending_) record("cancelled", r.id, true);
            pending_.clear();
            for (const auto* q : {&scheduler_.running_sequences(), &scheduler_.waiting_sequences()}) {
                while (!q->empty()) {
                    const auto id = q->begin()->second.request.id;
                    scheduler_.cancel(id);
                    record("cancelled", id, true);
                }
            }
        }
        work_.notify_all();
        ready_.notify_all();
        worker_.join();
    });
}

void Engine::set_mode(BatchMode mode) {
    std::lock_guard lock(mutex_);
    scheduler_.set_mode(mode);
}

Stats Engine::read_stats() const {
    return {step_, scheduler_.preemptions(), scheduler_.cache_stats(), scheduler_.running(),
            scheduler_.waiting() + pending_.size(), pool_.total_blocks(), pool_.free_blocks()};
}

Stats Engine::stats() const {
    std::lock_guard lock(mutex_);
    return read_stats();
}

Snapshot Engine::snapshot(std::size_t limit) const {
    std::lock_guard lock(mutex_);
    Snapshot view{read_stats(), scheduler_.config(), {}, {}, {}, recent_};
    view.blocks.reserve(pool_.total_blocks());
    for (BlockId i = 0; i < pool_.total_blocks(); ++i)
        view.blocks.push_back({pool_.ref_counts()[i], pool_.cached_hashes()[i], {}, {}});
    for (const auto& item : scheduler_.running_sequences()) {
        const auto& seq = item.second;
        const auto& r = seq.request;
        const bool prefill = seq.prefilled < r.prompt.size() || seq.replay_remaining;
        view.running.push_back({r.id, r.tenant, r.priority, prefill ? "prefill" : "decode",
                                seq.generated.size(), r.sampling.max_new_tokens,
                                seq.prefilled, r.prompt.size()});
        for (auto id : pool_.table(r.id)->blocks) {
            auto& block = view.blocks[id];
            if (!block.owner) {
                block.owner = r.id;
                block.priority = r.priority;
            }
        }
    }
    for (const auto& item : scheduler_.waiting_sequences()) {
        if (view.waiting.size() == limit) break;
        const auto& r = item.second.request;
        view.waiting.push_back({r.id, r.tenant, r.priority, "waiting",
                                item.second.generated.size(), r.sampling.max_new_tokens});
    }
    for (const auto& r : pending_) {
        if (view.waiting.size() == limit) break;
        view.waiting.push_back({r.id, r.tenant, r.priority, "waiting", 0, r.sampling.max_new_tokens});
    }
    return view;
}
}  // namespace tinyserve
