#include "tinyserve/scheduler.hpp"

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <stdexcept>
#include <tuple>
#include <utility>

namespace py = pybind11;
using namespace pybind11::literals;
using namespace tinyserve;

namespace {
using Micros = std::int64_t;
using Arrival = std::tuple<Micros, std::string, std::string, std::size_t, std::uint64_t>;

py::dict replay(const std::vector<Arrival>& trace, const std::string& mode, bool cache) {
    if (mode != "continuous" && mode != "static") throw std::invalid_argument("invalid mode");
    BlockManager pool(256, 16);
    SimulatedModel model;
    const auto policy = mode == "static" ? BatchMode::static_batch : BatchMode::continuous;
    Scheduler scheduler(model, pool, {8, 512, policy, cache});
    std::vector<Micros> first(trace.size(), -1), last(trace.size(), -1);
    std::vector<std::size_t> counts(trace.size());
    std::size_t next = 0;
    Micros now = 0;
    // Let the current step finish before admitting arrivals. Their latency
    // includes the residual step time and any time waiting for a batch slot.
    while (next < trace.size() || !scheduler.empty()) {
        if (scheduler.empty()) now = std::max(now, std::get<0>(trace[next]));
        while (next < trace.size() && std::get<0>(trace[next]) <= now) {
            const auto& [at, tenant, prompt, target, seed] = trace[next];
            if (at < 0 || (next && at < std::get<0>(trace[next - 1])))
                throw std::invalid_argument("arrival times must be nonnegative and sorted");
            Request req{next, tenant, 0, {prompt.begin(), prompt.end()}, {seed, target}};
            if (scheduler.submit(std::move(req)) != Submission::accepted)
                throw std::invalid_argument("invalid benchmark request");
            ++next;
        }
        const auto before = model.elapsed();
        const auto step = scheduler.step();
        const auto cost = (model.elapsed() - before).count();
        if (cost <= 0) throw std::logic_error("scheduler made no progress");
        now += cost;
        for (const auto& event : step.emissions) {
            const auto i = event.id;
            if (last.at(i) >= 0) throw std::logic_error("emission after finish");
            const auto latency = now - std::get<0>(trace[i]);
            if (counts[i]++ == 0) first[i] = latency;
            if (event.finished) last[i] = latency;
        }
    }
    for (std::size_t i = 0; i < trace.size(); ++i) {
        if (last[i] < 0 || counts[i] != std::get<3>(trace[i]))
            throw std::logic_error("incomplete benchmark trace");
    }
    const auto& stats = scheduler.cache_stats();
    return py::dict("ttft_us"_a=first, "e2e_us"_a=last, "end_us"_a=now,
                    "hits"_a=stats.prefix_hit_blocks, "misses"_a=stats.prefix_miss_blocks);
}
}  // namespace

PYBIND11_MODULE(tinyserve_bench, m) {
    m.def("replay", &replay, "trace"_a, "mode"_a, "cache"_a);
}
