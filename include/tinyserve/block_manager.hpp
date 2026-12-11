#pragma once

#include "tinyserve/types.hpp"

#include <list>
#include <optional>
#include <unordered_map>

namespace tinyserve {
using BlockId = std::size_t;
enum class Result { ok, already_exists, not_found, out_of_memory };

struct BlockTable {
    std::size_t tokens = 0;
    std::vector<BlockId> blocks;
};

struct CacheStats {
    std::uint64_t prefix_hit_blocks = 0;
    std::uint64_t prefix_miss_blocks = 0;
    std::uint64_t evictions = 0;
};

// Single-writer metadata for the simulated KV cache. A fork shares all blocks
// until either sequence writes into a partially filled shared tail.
class BlockManager {
public:
    BlockManager(std::size_t total_blocks, std::size_t block_size);
    BlockManager(const BlockManager&) = delete;
    BlockManager& operator=(const BlockManager&) = delete;

    [[nodiscard]] Result allocate(SequenceId id, std::size_t tokens);
    [[nodiscard]] Result append(SequenceId id, std::size_t tokens = 1);
    [[nodiscard]] Result fork(SequenceId parent, SequenceId child);
    [[nodiscard]] Result free(SequenceId id);

    // Probe only at a prompt block boundary. Publish after computing a full block.
    bool reuse_prefix(Sequence& seq);
    void cache_prefix(const Sequence& seq);
    bool evict_lru();
    std::size_t block_size() const { return block_size_; }
    const CacheStats& cache_stats() const { return stats_; }
    const std::vector<std::optional<std::uint64_t>>& cached_hashes() const { return hashes_; }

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
    struct Prefix {
        BlockId block;
        BlockId parent;
        std::vector<Token> tokens;
        std::uint64_t model_hash;
        std::list<BlockId>::iterator order;
    };
    std::optional<std::uint64_t> prefix_key(const BlockTable& table,
                                            const Sequence& seq, std::size_t start) const;
    BlockId parent_of(const BlockTable& table, std::size_t start) const;
    void touch(BlockId block);
    std::vector<std::optional<std::uint64_t>> hashes_;
    std::list<BlockId> lru_;
    std::unordered_map<std::uint64_t, Prefix> cache_;
    CacheStats stats_;
};
}  // namespace tinyserve
