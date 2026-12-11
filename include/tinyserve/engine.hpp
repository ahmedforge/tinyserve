#pragma once

#include "tinyserve/scheduler.hpp"

#include <condition_variable>
#include <deque>
#include <mutex>
#include <thread>

namespace tinyserve {
struct Event {
    const char* type;
    SequenceId id;
    std::uint64_t step;
    std::optional<Token> token;
};

struct BlockView {
    std::size_t refs;
    std::optional<std::uint64_t> hash;
    std::optional<SequenceId> owner;
    std::optional<int> priority;
};

struct Slot {
    SequenceId id;
    std::string tenant;
    int priority;
    const char* phase;
    std::size_t generated;
    std::size_t target;
    std::size_t prefilled = 0, prompt_size = 0;
};

struct Stats {
    std::uint64_t step, preemptions;
    CacheStats cache;
    std::size_t running, waiting, total_blocks, free_blocks;
};

struct Snapshot {
    Stats stats;
    SchedulerConfig config;
    std::vector<BlockView> blocks;
    std::vector<Slot> running, waiting;
    std::deque<Event> events;
};

class Engine {
public:
    Engine(std::size_t blocks, std::size_t block_size, SchedulerConfig config,
           bool real_time);
    ~Engine();
    SequenceId submit(Request request);
    bool cancel(SequenceId id);
    void set_mode(BatchMode mode);
    std::optional<Event> poll(std::chrono::milliseconds timeout);
    Stats stats() const;
    Snapshot snapshot(std::size_t limit) const;
    void shutdown();

private:
    void run();
    void record(const char* type, SequenceId id, bool terminal = false);
    Stats read_stats() const;
    BlockManager pool_;
    SimulatedModel model_;
    Scheduler scheduler_;
    const bool real_time_;
    mutable std::mutex mutex_;
    std::condition_variable work_, ready_;
    std::once_flag shutdown_once_;
    bool stopping_ = false;
    SequenceId next_id_ = 1;
    std::uint64_t step_ = 0;
    std::deque<Request> pending_;
    std::deque<Event> output_, recent_;
    std::thread worker_;
};
}  // namespace tinyserve
