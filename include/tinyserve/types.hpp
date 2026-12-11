#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace tinyserve {
using SequenceId = std::uint64_t;
using Token = std::uint32_t;

struct SamplingParams {
    std::uint64_t seed = 0;
    std::size_t max_new_tokens = 16;
};

struct Request {
    SequenceId id;
    std::string tenant;
    int priority = 0;
    std::vector<Token> prompt;
    SamplingParams sampling;
};

struct Sequence {
    Request request;
    std::vector<Token> generated;
    std::size_t prefilled = 0;
    std::uint64_t prompt_hash = 0;
    std::size_t replay_remaining = 0;
};
}  // namespace tinyserve
