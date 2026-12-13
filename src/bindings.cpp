#include "tinyserve/engine.hpp"

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <memory>
#include <utility>

namespace py = pybind11;
using namespace pybind11::literals;
using namespace tinyserve;

namespace {
py::dict event_dict(const Event& e) {
    return py::dict("type"_a=e.type, "id"_a=e.id, "step"_a=e.step, "token"_a=e.token);
}

py::dict stats_dict(const Stats& s) {
    return py::dict("step"_a=s.step, "running"_a=s.running, "waiting"_a=s.waiting,
                    "total_blocks"_a=s.total_blocks, "free_blocks"_a=s.free_blocks,
                    "used_blocks"_a=s.total_blocks - s.free_blocks,
                    "preemptions"_a=s.preemptions, "evictions"_a=s.cache.evictions,
                    "prefix_hit_blocks"_a=s.cache.prefix_hit_blocks,
                    "prefix_miss_blocks"_a=s.cache.prefix_miss_blocks);
}

py::list slots(const std::vector<Slot>& rows) {
    py::list result;
    for (const auto& row : rows)
        result.append(py::dict("id"_a=row.id, "tenant"_a=row.tenant, "priority"_a=row.priority,
                               "phase"_a=row.phase, "generated"_a=row.generated,
                               "target"_a=row.target, "prefilled"_a=row.prefilled,
                               "prompt_size"_a=row.prompt_size));
    return result;
}

py::dict snapshot_dict(const Engine& engine, std::size_t limit) {
    const auto view = [&] {
        py::gil_scoped_release release;
        return engine.snapshot(limit);
    }();
    py::list blocks, events;
    for (const auto& b : view.blocks) {
        const char* state = b.refs == 0 ? "free" : b.refs == 1 ? "owned" : "shared";
        // Serialize 64-bit hashes as strings so JavaScript retains every bit.
        std::optional<std::string> hash;
        if (b.hash) hash = std::to_string(*b.hash);
        blocks.append(py::dict("id"_a=blocks.size(), "state"_a=state, "owner"_a=b.owner,
                               "priority"_a=b.priority, "ref_count"_a=b.refs,
                               "prefix_hash"_a=hash));
    }
    for (const auto& e : view.events) events.append(event_dict(e));
    return py::dict("step"_a=view.stats.step, "stats"_a=stats_dict(view.stats),
                    "mode"_a=(view.config.mode == BatchMode::continuous ? "continuous" : "static"),
                    "max_batch_size"_a=view.config.max_batch_size,
                    "tenant_fairness"_a=view.config.tenant_fairness,
                    "blocks"_a=blocks, "running"_a=slots(view.running),
                    "waiting"_a=py::dict("length"_a=view.stats.waiting,
                                         "items"_a=slots(view.waiting)), "events"_a=events);
}
}  // namespace

PYBIND11_MODULE(tinyserve_core, m) {
    py::class_<Engine>(m, "Engine")
        .def(py::init([](std::size_t blocks, std::size_t block_size, std::size_t batch,
                         std::size_t tokens, const std::string& mode, bool cache, bool real,
                         bool fair) {
            if (mode != "continuous" && mode != "static")
                throw py::value_error("mode must be continuous or static");
            const auto policy = mode == "static" ? BatchMode::static_batch : BatchMode::continuous;
            return std::make_unique<Engine>(blocks, block_size,
                                            SchedulerConfig{batch, tokens, policy, cache, fair}, real);
        }), "total_blocks"_a=256, "block_size"_a=16, "max_batch_size"_a=8,
             "max_batched_tokens"_a=512, "mode"_a="continuous",
             "prefix_cache"_a=true, "real_time"_a=true, "tenant_fairness"_a=false)
        .def("submit", [](Engine& engine, std::vector<Token> prompt, std::size_t target,
                          std::string tenant, int priority, std::uint64_t seed) {
            py::gil_scoped_release release;
            return engine.submit({0, std::move(tenant), priority, std::move(prompt), {seed, target}});
        }, "prompt"_a, "max_new_tokens"_a=16, "tenant"_a="default", "priority"_a=0, "seed"_a=0)
        .def("cancel", &Engine::cancel, "id"_a, py::call_guard<py::gil_scoped_release>())
        .def("set_mode", [](Engine& engine, const std::string& mode) {
            if (mode != "continuous" && mode != "static")
                throw py::value_error("mode must be continuous or static");
            engine.set_mode(mode == "static" ? BatchMode::static_batch : BatchMode::continuous);
        })
        .def("poll", [](Engine& engine, int timeout) -> py::object {
            std::optional<Event> event;
            {
                py::gil_scoped_release release;
                event = engine.poll(std::chrono::milliseconds(timeout));
            }
            if (event) return event_dict(*event);
            return py::none();
        }, "timeout_ms"_a=0)
        .def("stats", [](const Engine& engine) { return stats_dict(engine.stats()); })
        .def("snapshot", &snapshot_dict, "max_waiting"_a=16)
        .def("shutdown", &Engine::shutdown, py::call_guard<py::gil_scoped_release>());
}
