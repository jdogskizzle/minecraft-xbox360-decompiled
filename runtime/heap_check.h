// The check of the game's heap (heap_check.cpp); does nothing unless MCX_HEAP_CHECK is set.
#pragma once
#include <cstdint>
#include <vector>

namespace mcx::heapcheck {
bool wanted();
uint32_t sizeWithGuard(uint32_t size);          // how much to take for a block of this size
void made(uint32_t at, uint32_t size);
uint32_t size(uint32_t at);
std::vector<uint32_t> release(uint32_t at);     // the blocks that may be given out again now
void describe(uint32_t address);                // which block an address is in, and who released it
}
