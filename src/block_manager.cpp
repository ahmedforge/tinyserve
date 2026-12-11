#include "tinyserve/block_manager.hpp"

#include <limits>
#include <stdexcept>
#include <utility>

namespace tinyserve {
BlockManager::BlockManager(std::size_t total_blocks, std::size_t block_size)
    : block_size_(block_size), refs_(total_blocks, 0), hashes_(total_blocks) {
    if (block_size == 0) throw std::invalid_argument("block_size must be positive");
    free_.reserve(total_blocks);
    for (auto n = total_blocks; n > 0; --n) free_.push_back(n - 1);
}

std::size_t BlockManager::blocks_for(std::size_t tokens) const {
    return tokens / block_size_ + (tokens % block_size_ != 0);
}

BlockId BlockManager::acquire() {
    const auto block = free_.back();
    free_.pop_back();
    refs_[block] = 1;
    return block;
}

void BlockManager::release(BlockId block) {
    if (--refs_[block] == 0) free_.push_back(block);
}

const BlockTable* BlockManager::table(SequenceId id) const {
    const auto it = tables_.find(id);
    return it == tables_.end() ? nullptr : &it->second;
}

Result BlockManager::allocate(SequenceId id, std::size_t tokens) {
    if (table(id)) return Result::already_exists;
    const auto count = blocks_for(tokens);
    if (count > free_blocks()) return Result::out_of_memory;
    BlockTable entry;
    entry.tokens = tokens;
    entry.blocks.reserve(count);
    auto& blocks = tables_.emplace(id, std::move(entry)).first->second.blocks;
    while (blocks.size() < count) blocks.push_back(acquire());
    return Result::ok;
}

Result BlockManager::append(SequenceId id, std::size_t tokens) {
    const auto it = tables_.find(id);
    if (it == tables_.end()) return Result::not_found;
    auto& entry = it->second;
    if (tokens == 0) return Result::ok;
    if (tokens > std::numeric_limits<std::size_t>::max() - entry.tokens)
        return Result::out_of_memory;

    auto& blocks = entry.blocks;
    const auto target = blocks_for(entry.tokens + tokens);
    const bool split = entry.tokens % block_size_ != 0 && refs_[blocks.back()] > 1;
    // Reserve capacity for the entire append before changing any ownership.
    if (target - blocks.size() + split > free_blocks()) return Result::out_of_memory;
    blocks.reserve(target);
    if (split) {
        release(blocks.back());
        blocks.back() = acquire();
    }
    while (blocks.size() < target) blocks.push_back(acquire());
    entry.tokens += tokens;
    return Result::ok;
}

Result BlockManager::fork(SequenceId parent, SequenceId child) {
    const auto* source = table(parent);
    if (!source) return Result::not_found;
    const auto [it, inserted] = tables_.try_emplace(child, *source);
    if (!inserted) return Result::already_exists;
    for (auto block : it->second.blocks) ++refs_[block];
    return Result::ok;
}

Result BlockManager::free(SequenceId id) {
    const auto it = tables_.find(id);
    if (it == tables_.end()) return Result::not_found;
    // Last use is simultaneous. Prefer evicting longer prefixes before parents.
    const auto& blocks = it->second.blocks;
    for (auto b = blocks.rbegin(); b != blocks.rend(); ++b) {
        if (hashes_[*b]) touch(*b);
        release(*b);
    }
    tables_.erase(it);
    return Result::ok;
}
}  // namespace tinyserve
