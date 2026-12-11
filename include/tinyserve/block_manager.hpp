#pragma once

#include "tinyserve/types.hpp"

#include <unordered_map>

namespace tinyserve {
using BlockId = std::size_t;
enum class Result { ok, already_exists, not_found, out_of_memory };

struct BlockTable {
    std::size_t tokens = 0;
    std::vector<BlockId> blocks;
};

// Single-writer metadata for the simulated KV cache. A fork shares all blocks
// until either sequence writes into a partially filled shared tail.
class BlockManager {
public:
    BlockManager(std::size_t total_blocks, std::size_t block_size);

    [[nodiscard]] Result allocate(SequenceId id, std::size_t tokens);
    [[nodiscard]] Result append(SequenceId id, std::size_t tokens = 1);
    [[nodiscard]] Result fork(SequenceId parent, SequenceId child);
    [[nodiscard]] Result free(SequenceId id);

    const BlockTable* table(SequenceId id) const;
    std::size_t total_blocks() const { return refs_.size(); }
    std::size_t free_blocks() const { return free_.size(); }
    std::size_t used_blocks() const { return total_blocks() - free_blocks(); }
    bool fits(std::size_t tokens) const { return blocks_for(tokens) <= total_blocks(); }
    const std::vector<std::size_t>& ref_counts() const { return refs_; }
    const std::vector<BlockId>& free_list() const { return free_; }

private:
    std::size_t blocks_for(std::size_t tokens) const;
    BlockId acquire();
    void release(BlockId block);

    std::size_t block_size_;
    std::vector<std::size_t> refs_;
    std::vector<BlockId> free_;
    std::unordered_map<SequenceId, BlockTable> tables_;
};
}  // namespace tinyserve
