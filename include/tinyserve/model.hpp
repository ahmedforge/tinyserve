#pragma once

#include "tinyserve/types.hpp"

#include <chrono>

namespace tinyserve {
class Model {
public:
    virtual ~Model() = default;
    // Process prompt tokens, then rebuild context from previously emitted tokens.
    virtual void prefill(Sequence& sequence, std::size_t count) = 0;
    // Append exactly one token to each fully prefilled sequence.
    virtual void decode_step(const std::vector<Sequence*>& batch) = 0;
};

enum class ClockMode { virtual_time, real_time };

struct ModelConfig {
    ClockMode clock = ClockMode::virtual_time;
    std::chrono::microseconds prefill_per_token{100};
    std::chrono::microseconds decode_per_sequence{1000};
};

class SimulatedModel final : public Model {
public:
    explicit SimulatedModel(ModelConfig config = {});
    void prefill(Sequence& sequence, std::size_t count) override;
    void decode_step(const std::vector<Sequence*>& batch) override;
    std::chrono::microseconds elapsed() const { return elapsed_; }

private:
    void charge(std::chrono::microseconds unit, std::size_t count);
    ModelConfig config_;
    std::chrono::microseconds elapsed_{0};
};
}  // namespace tinyserve
