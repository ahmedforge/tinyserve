#include "tinyserve/block_manager.hpp"

#include <algorithm>
#include <iterator>

namespace tinyserve {
BlockId BlockManager::parent_of(const BlockTable& table, std::size_t start) const {
    return start ? table.blocks[start / block_size_ - 1] : total_blocks();
}

std::optional<std::uint64_t> BlockManager::prefix_key(
    const BlockTable& table, const Sequence& seq, std::size_t start) const {
    // Continue FNV-1a from the previous full block, independent of sampling seed.
    auto hash = start ? hashes_[parent_of(table, start)]
                      : std::optional<std::uint64_t>{14695981039346656037ULL};
    if (!hash) return std::nullopt;
    for (auto i = start; i < start + block_size_; ++i) {
        const auto token = seq.request.prompt[i];
        for (unsigned shift = 0; shift < 32; shift += 8) {
            *hash ^= (token >> shift) & 0xffu;
            *hash *= 1099511628211ULL;
        }
    }
    return hash;
}

void BlockManager::touch(BlockId block) {
    const auto& entry = cache_.at(*hashes_[block]);
    lru_.splice(lru_.end(), lru_, entry.order);
}

bool BlockManager::reuse_prefix(Sequence& seq) {
    const auto found = tables_.find(seq.request.id);
    if (found == tables_.end()) return false;
    auto& table = found->second;
    const auto start = seq.prefilled;
    if (start != table.tokens || start % block_size_ || start > seq.request.prompt.size() ||
        seq.request.prompt.size() - start < block_size_) return false;
    const auto key = prefix_key(table, seq, start);
    const auto it = key ? cache_.find(*key) : cache_.end();
    // Verify the parent and exact tokens too, so collisions cannot change output.
    if (it == cache_.end() || it->second.parent != parent_of(table, start) ||
        !std::equal(it->second.tokens.begin(), it->second.tokens.end(),
                    seq.request.prompt.begin() + start)) {
        ++stats_.prefix_miss_blocks;
        return false;
    }
    const auto& entry = it->second;
    table.blocks.push_back(entry.block);
    ++refs_[entry.block];
    table.tokens += block_size_;
    seq.prefilled += block_size_;
    seq.prompt_hash = entry.model_hash;
    touch(entry.block);
    ++stats_.prefix_hit_blocks;
    return true;
}

void BlockManager::cache_prefix(const Sequence& seq) {
    const auto found = tables_.find(seq.request.id);
    if (found == tables_.end()) return;
    auto& table = found->second;
    if (!seq.prefilled || seq.prefilled != table.tokens || seq.prefilled % block_size_ ||
        seq.prefilled > seq.request.prompt.size()) return;
    const auto start = seq.prefilled - block_size_;
    const auto key = prefix_key(table, seq, start);
    if (!key) return;
    auto& block = table.blocks.back();
    const auto parent = parent_of(table, start);
    const auto begin = seq.request.prompt.begin() + start;
    const auto existing = cache_.find(*key);
    if (existing != cache_.end()) {
        // Two chunked prefills can miss before either publishes the block.
        const auto& entry = existing->second;
        if (entry.parent == parent && std::equal(entry.tokens.begin(), entry.tokens.end(), begin)
            && block != entry.block) {
            release(block);
            block = entry.block;
            ++refs_[block];
            touch(block);
        }
        return;
    }
    lru_.push_back(block);
    cache_.emplace(*key, Prefix{block, parent, {begin, begin + block_size_},
                                seq.prompt_hash, std::prev(lru_.end())});
    hashes_[block] = key;
    ++refs_[block];  // One cache reference, separate from sequence ownership.
}

bool BlockManager::evict_lru() {
    for (auto block : lru_) {
        if (refs_[block] != 1) continue;  // The cache must be the only owner.
        const auto it = cache_.find(*hashes_[block]);
        lru_.erase(it->second.order);
        cache_.erase(it);
        hashes_[block].reset();
        release(block);
        ++stats_.evictions;
        return true;
    }
    return false;
}
}  // namespace tinyserve
