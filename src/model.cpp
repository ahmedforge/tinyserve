#include "tinyserve/model.hpp"

#include <algorithm>
#include <stdexcept>
#include <thread>

namespace tinyserve {
namespace {
// SplitMix64 finalizer with fixed-width arithmetic across platforms.
std::uint64_t mix(std::uint64_t value) {
    value += 0x9e3779b97f4a7c15ULL;
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}
}  // namespace

SimulatedModel::SimulatedModel(ModelConfig config) : config_(config) {
    if (config.prefill_per_token.count() < 0 || config.decode_per_sequence.count() < 0)
        throw std::invalid_argument("model costs must be nonnegative");
}

void SimulatedModel::charge(std::chrono::microseconds unit, std::size_t count) {
    using Duration = std::chrono::microseconds;
    if (unit.count() == 0 || count == 0) return;
    const auto room = Duration::max() - elapsed_;
    const auto cost = count > static_cast<std::uint64_t>(room / unit)
                          ? room : unit * static_cast<Duration::rep>(count);
    elapsed_ += cost;
    if (config_.clock == ClockMode::real_time) std::this_thread::sleep_for(cost);
}

void SimulatedModel::prefill(Sequence& sequence, std::size_t count) {
    const auto prompt_count = std::min(count, sequence.request.prompt.size() - sequence.prefilled);
    const auto end = sequence.prefilled + prompt_count;
    while (sequence.prefilled < end) {
        const auto token = sequence.request.prompt[sequence.prefilled++];
        sequence.prompt_hash = mix(sequence.prompt_hash ^ token);
    }
    // The simulator's decode key uses only the prompt and output position.
    // Replaying output rebuilds KV occupancy and costs time without resampling.
    sequence.replay_remaining -= count - prompt_count;
    charge(config_.prefill_per_token, count);
}

void SimulatedModel::decode_step(const std::vector<Sequence*>& batch) {
    for (auto* sequence : batch) {
        const auto key = mix(mix(sequence->request.sampling.seed) + sequence->prompt_hash);
        const auto position = sequence->generated.size();
        sequence->generated.push_back(static_cast<Token>(mix(key + position)));
    }
    charge(config_.decode_per_sequence, batch.size());
}
}  // namespace tinyserve
