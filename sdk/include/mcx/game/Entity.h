// Entity classes: the base classes the rewritten entity code is written against. Names,
// offsets and addresses only; the code itself is in the game or in a mod.
#pragma once
#include <mcx/sdk.h>
#include <mcx/game/String.h>
#include <mcx/gen/registries.h>

namespace mcx::game {

struct ResourceLocation;
struct AttributeInstance;
struct Attribute;

// Virtual calls (slot numbers from symbols/tu75_vslots.tsv)
struct AttributeInstance {
    void setBaseValue(double value) { vcall<void>(this, 3, value); }
};

struct Entity {
    // playSound(sound, volume, pitch)
    void playSound(SoundEvent* sound, float volume, float pitch) { vcall<void>(this, 39, sound, volume, pitch); }
};

struct LivingEntity : Entity {
    AttributeInstance* getAttribute(Attribute* attribute) { return vcall<AttributeInstance*>(this, 323, attribute); }
};

struct Mob : LivingEntity {
    static inline constexpr Function<0x824551D0, void(Mob*)> registerAttributes{};
};

struct AgableMob : Mob {};
struct Animal : AgableMob {};

// The attributes every mob has (globals holding Attribute objects)
inline constexpr Global<Attribute, 0x82C7D4B8> MAX_HEALTH{};
inline constexpr Global<Attribute, 0x82C7D4C4> MOVEMENT_SPEED{};

} // namespace mcx::game
