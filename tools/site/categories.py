"""Sorts the classes that belong to no family of a system (rewrite_stats.SYSTEMS) into a system by what they are.

The families are inheritance trees (every Item, every Packet, ...). What is left are small families of their own and
single classes: they are placed by name here, first the exceptions (PLACED), then the first rule of RULES that
matches the class or one of its base classes. A class no rule knows stays in "Everything else"."""
import re

RENDERING, STORAGE, AUDIO, STATS, COMMANDS = 'Rendering', 'Storage', 'Audio', 'Stats and achievements', 'Commands'
PLATFORM, ITEMS, RULES_, ENTITIES, AI = 'Platform (Xbox and 4J)', 'Items', 'Rules', 'Entities and mobs', 'AI goals'
WORLDGEN, WORLD, MENUS, NETWORK, BLOCKS = 'World generation', 'World', 'Menus', 'Network', 'Blocks'
BLOCK_ENTITIES, HELPERS = 'Block entities', 'Shared helpers'

# the systems that no family has, in the order the page lists them after the others
EXTRA = [STATS, AUDIO, COMMANDS, PLATFORM, HELPERS]

# classes whose names mislead the rules below, or that no rule describes
PLACED = {cls: system for system, classes in {
    AI: 'GoalSelector DolphinJumpGoal NearestAttackableTargetGoal::DisguisedRangeModifier',
    ENTITIES: 'AbstractArrow Projectile AbstractFish FoodData GlideMoveControl SpiderEffectsGroupData '
              'SpellcasterIllager::SpellType Phantom::PlayerSelector',
    ITEMS: 'Enchantments',
    RENDERING: 'GrassColor FoliageColor',
    STORAGE: 'BedItemColorFix',
    WORLD: 'MinigamePlayerChunkMap MinecraftServer Village Villages',
    WORLDGEN: 'MineShaftCorridor MineShaftCrossing IntCache StructureFeatureSavedData Biome::MobSpawnerData',
    MENUS: 'SliderLogic MultiListSliderLogic',
    PLATFORM: 'Input',
    HELPERS: 'InteractionResultHolder BlockPosIterator MutableBlockPosIterator',
}.items() for cls in classes.split()}

# the first rule that matches wins
RULES = [(system, re.compile(pattern)) for system, pattern in (
    (MENUS, r'^(UI|IUI|fui|FJ_|SuperflatMenu)|^MethodAction<UI|SelectionList'),
    (HELPERS, r'^(Defaulted|Simple)?(Mapped)?Registry<|^IdMap|^BlockPos$'),
    (WORLDGEN, r'^Synth$|Noise$'),
    (RENDERING, r'RenderLayer|Renderer$|Culler|TextureObject|StateMapper|C4JRender|^Uniform$|ModelPart|Tesselator|TextureAtlas'
                r'|BiomeColors|^Camera|BlockColor|ItemColor|ItemPropertyFunction|ParticleProvider|Texture(?!Theme|File)'),
    (STORAGE, r'DataFix|DataWalker|NumericTag|^Reader$|^Buffer$|^NbtIo|SavedData|^File$|RegionFile'),
    (AUDIO, r'SoundInstance|SoundEngine|^SoundEvents'),
    (STATS, r'^GenericStats|^Stat$|StatTracker|Leaderboard|^Stat::'),
    (COMMANDS, r'Command$|CommandSender|CommandDispatcher|BaseCommandBlock'),
    (PLATFORM, r'^(C4J|C_4J|CProfile|CInput|CTelemetry|CConsole|CMinecraftApp|cDLC|cCommerce|DLC|cMicrosoft|ATG::|XmlConstruct)'
               r'|^(Options|StringTable|Xml\w+|xml\w+)$'),
    (ITEMS, r'^Container$|^Nameable|LootItem|LootTable|^Item|DispenseItemBehavior|DispenseBehavior|EnchantmentCategory'
            r'|WeighedRandom|^Potion|Merchant|EnchantmentHelper|InteractionObject|ArmorMaterial'),
    (RULES_, r'RuleDefinition|GameRule|Condition|Scoreboard|^Team|BlockRemover|GenerateStructureAction|LayerTheme|LayerShape'
             r'|LayerFill|LayerSize|ElementStorage|MasterGameMode|GameMedal'),
    (ENTITIES, r'^MobEffect|Spawner|DamageSource|Attribute(Map|Instance|s)?$|DragonRespawnAnimation|DataItem|EntityDataSerializer'
               r'|SynchedEntityData|^Entity|^Abilities|EndDragonFight|GlobalEntity|EndCrystal|BossEvent|^Control$|MoveControl'
               r'|LookControl|JumpControl|BodyControl|^Node$|^Player(?!Chunk)|^Villager::'),
    (WORLDGEN, r'Piece|Structure|Biome|Feature|Carver|BlockRotProcessor|FjNetherrackBlockPred'),
    (NETWORK, r'Packet|Connection'),
    (BLOCK_ENTITIES, r'BlockEntity'),
    (WORLD, r'Chunk|Level|WorldBorder|BlockSource|^Position|Difficulty'),
    (BLOCKS, r'Block|^Material$|RailShape'),
    (HELPERS, r'^(Mth|AABB|BoundingBox|Random|System|ResourceLocation|ModelResourceLocation|NbtUtils|IdsStringBuilder)$'
              r'|^(Vec|Direction|Predicate)'),
)]


def category(cls, chain):
    """the system of a class that is in no family, or None; chain: the class and its base classes"""
    if cls in PLACED: return PLACED[cls]
    names = [cls] + [c for c in chain if c != cls]
    return next((system for system, rule in RULES if any(rule.search(n) for n in names)), None)
