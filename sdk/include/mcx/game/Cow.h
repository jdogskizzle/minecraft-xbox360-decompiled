#pragma once
#include <mcx/game/Entity.h>

namespace mcx::game {

// Cow extends Animal (Java: net.minecraft.world.entity.animal.Cow)
struct Cow : Animal {
    // Methods the game's code defines, as (address, signature) for reading and overriding
    static inline constexpr Function<0x822FAA30, uint32_t(Cow*)>              getType{};
    static inline constexpr Function<0x822D03E8, SoundEvent*(Cow*)>           getAmbientSound{};
    static inline constexpr Function<0x822D03F8, SoundEvent*(Cow*)>           getHurtSound{};
    static inline constexpr Function<0x822D0408, SoundEvent*(Cow*)>           getDeathSound{};
    static inline constexpr Function<0x822D0418, float(Cow*)>                 getSoundVolume{};
    static inline constexpr Function<0x822D0428, void(Cow*)>                  playStepSound{};
    static inline constexpr Function<0x822D0450, ResourceLocation*(Cow*)>     getDefaultLootTable{};
    static inline constexpr Function<0x822D0350, void(Cow*)>                  registerAttributes{};
};

} // namespace mcx::game
