"""What the parameters of the game's best-known virtual methods are: names and types the code itself does not tell.

One line for each method: the class that adds it, its name, and its parameters in order. `_` keeps what the code shows,
a name without a type keeps the type; a list may be shorter than the method's. `>` before the parameters: the first
one is the place for the result, passed before the object."""

TEXT = '''
Item useOn SharedPtr* player, Level* level, BlockPos* pos, hand, _, x, y, z
Item testUse Level* level, SharedPtr* player, hand
Item use > made, Level* level, SharedPtr* player, hand
Item finishUsingItem > made, SharedPtr* item, Level* level, SharedPtr* mob
Item getDestroySpeed SharedPtr* item, BlockState* state
Item hurtEnemy SharedPtr* item, SharedPtr* target, SharedPtr* attacker
Item mineBlock SharedPtr* item, Level* level, BlockState* state, BlockPos* pos, SharedPtr* mob
Item canDestroySpecial BlockState* state
Item interactEnemy SharedPtr* item, SharedPtr* player, SharedPtr* target
Item releaseUsing SharedPtr* item, Level* level, SharedPtr* mob, timeLeft
Item appendHoverText SharedPtr* item, _, lines, advanced
Item registerIcons IconRegister* icons
Item getName > made, SharedPtr* item
Item getDescriptionId SharedPtr* item
Item getUseDescriptionId SharedPtr* item
Item getColor SharedPtr* item, layer
Item getUseAnimation SharedPtr* item
Item getUseDuration SharedPtr* item
Item isFoil SharedPtr* item
Item getRarity SharedPtr* item
Item isEnchantable SharedPtr* item
Item isValidRepairItem SharedPtr* item, SharedPtr* material
Item getDefaultAttributeModifiers equipmentSlot
Item getLayerIcon auxValue, layer, SharedPtr* item
Item getIcon auxValue
FoodItem addEatEffect SharedPtr* item, Level* level, SharedPtr* player
Biome decorate Level* level, Random* randomSource, BlockPos* pos
Biome getTreeFeature Random* randomSource
Biome getGrassFeature Random* randomSource
Biome pickRandomFlower Random* randomSource, BlockPos* pos
Biome getSkyColor temperature
Biome getGrassColor BlockPos* pos
Biome buildSurfaceAt Level* level, Random* randomSource, ChunkPrimer* primer, x, z, noise
BiomeDecorator decorate Level* level, Random* randomSource, Biome* biome, BlockPos* pos
ChunkGenerator generateChunk x, z
ChunkGenerator populate x, z
ChunkGenerator getMobsAt category, BlockPos* pos
ChunkGenerator recreateStructures LevelChunk* chunk, x, z
ChunkGenerator findNearestMapFeature Level* level, name, BlockPos* pos
ChunkGenerator isInsideStructure Level* level, name, BlockPos* pos
ChunkSource hasChunk x, z
ChunkSource getChunk x, z
ChunkSource create x, z
Dimension isValidSpawn x, z
Dimension getTimeOfDay time, partialTick
Feature place Level* level, Random* randomSource, BlockPos* pos
LargeFeature apply Level* level, x, z, ChunkPrimer* primer
StructureFeature getNearestGeneratedFeature Level* level, BlockPos* pos
StructureFeature createStructureStart x, z
StructurePiece addAdditionalSaveData CompoundTag* tag
StructurePiece readAdditionalSaveData CompoundTag* tag
StructurePiece addChildren StructurePiece* start, pieces, Random* randomSource
StructurePiece postProcess Level* level, Random* randomSource, BoundingBox* box
StructurePiece move x, y, z
StructureStart postProcess Level* level, Random* randomSource, BoundingBox* box
StructureStart addAdditionalSaveData CompoundTag* tag
StructureStart readAdditionalSaveData CompoundTag* tag
Layer init seed
Packet read DataInputStream* input
Packet write DataOutputStream* output
Packet handle PacketListener* listener
Packet isInvalidatedBy SharedPtr* other
Tag write DataOutput* output
Tag load DataInput* input, depth
Tag equals Tag* other
InputStream readRange buffer, offset, length
InputStream readBuffer buffer
InputStream skip count
NumericTag write DataOutput* output
NumericTag load DataInput* input, depth
NumericTag equals Tag* other
RenderLayer render SharedPtr* wearer, limbSwing, limbSwingAmount, partialTick, age, headYaw, headPitch, scale
Container canPlaceItem slotIndex, SharedPtr* item
Command execute SharedPtr* source, arguments
GameCondition evaluate player
BaseMobSpawner broadcastEvent event
Renderer MatrixMode kind
Renderer MatrixMult Matrix* matrix
Renderer MatrixGet kind
Renderer Clear what, area
Renderer SetClearColour colour
Renderer DrawVertices primitive, count, data, format, shader
Renderer DrawVertexBuffer primitive, count, buffer, format, shader
Renderer CBuffCreate count
Renderer CBuffDelete first, count
Renderer CBuffStart list
Renderer CBuffClear list
Renderer CBuffSize list
Renderer CBuffCall list
Renderer TextureFree texture
Renderer TextureBindSampler sampler, texture
Renderer TextureBind texture
Renderer TextureBindVertex texture
Renderer TextureData width, height, data, level, format
Renderer TextureDataUpdate x, y, width, height, data, level
Renderer TextureSetParam parameter, value
Renderer TextureGetTexture texture
Renderer StateSetColour red, green, blue, alpha
Renderer StateSetDepthMask on
Renderer StateSetBlendEnable on
Renderer StateSetBlendFunc source, destination
Renderer StateSetBlendFactor colour
Renderer StateSetAlphaFunc comparison, reference
Renderer StateSetDepthFunc comparison
Renderer StateSetFaceCull on
Renderer StateSetFaceCullCW on
Renderer StateSetLineWidth width
Renderer StateSetWriteEnable red, green, blue, alpha
Renderer StateSetDepthTestEnable on
Renderer StateSetAlphaTestEnable on
Renderer StateSetDepthSlopeAndBias slope, bias
Renderer StateSetFogEnable on
Renderer StateSetFogMode mode
Renderer StateSetFogNearDistance distance
Renderer StateSetFogFarDistance distance
Renderer StateSetFogDensity density
Renderer StateSetFogColour red, green, blue
Renderer StateSetLightDirection light, x, y, z
Renderer StateSetLightAmbientColour red, green, blue
Renderer StateSetLightEnable light, on
Renderer StateSetLightColour light, red, green, blue
OutputStream writeRange buffer, offset, length
OutputStream writeBuffer buffer
OutputStream write byte
Container getItem > made, slotIndex
Container removeItem > made, slotIndex, count
Container removeItemNoUpdate > made, slotIndex
Container setItem slotIndex, SharedPtr* item
Container stillValid SharedPtr* player
Container startOpen SharedPtr* player
Container stopOpen SharedPtr* player
Container canPlaceItem slotIndex, SharedPtr* item
Container getData id
Container setData id, value
AbstractContainerMenu quickMoveStack > made, SharedPtr* player, slotIndex
AbstractContainerMenu removed SharedPtr* player
AbstractContainerMenu stillValid SharedPtr* player
AbstractContainerMenu setData id, value
Slot mayPlace SharedPtr* item
Screen render mouseX, mouseY, partialTick
Screen keyPressed character, key
Screen buttonClicked button
EntityRenderer render SharedPtr* entity, x, y, z, yaw, partialTick
EntityRenderer getTextureLocation SharedPtr* entity
LivingEntityRenderer renderModel SharedPtr* mob, limbSwing, limbSwingAmount, bob, headYaw, headPitch, scale
LivingEntityRenderer setupRotations SharedPtr* mob, bob, bodyYaw, partialTick
LivingEntityRenderer getBob SharedPtr* mob, partialTick
LivingEntityRenderer getModelForEntity SharedPtr* mob
Model render SharedPtr* entity, limbSwing, limbSwingAmount, bob, headYaw, headPitch, scale
Model setupAnim limbSwing, limbSwingAmount, bob, headYaw, headPitch, scale, SharedPtr* entity
Model prepareMobModel SharedPtr* mob, limbSwing, limbSwingAmount, partialTick
Particle move x, y, z
Particle getLightColor partialTick
Particle getBrightness partialTick
Recipe matches SharedPtr* container, Level* level
Recipe assemble > made, SharedPtr* container
Enchantment getMinCost level
Enchantment getMaxCost level
Enchantment canEnchant SharedPtr* item
Predicate<std::tr1::shared_ptr<Entity>> test SharedPtr* entity
Boxed equals other
'''


# methods that only go on to the same question of an object whose class the code does not tell, and whose answer is a floating point number
NUMBERS = {('FlippedIcon', 'getU0'), ('FlippedIcon', 'getU1'), ('FlippedIcon', 'getV0'), ('FlippedIcon', 'getV1'), ('LivingEntityRenderer', 'getAttackAnim')}


def hints():
    """(class, method) -> (is the result's place first, [(type or None, name) or None])"""
    out = {}
    for line in TEXT.strip().split('\n'):
        cls, name, rest = (line.split(' ', 2) + [''])[:3] if '<' not in line else line.replace('>> ', '>>\t', 1).replace('\t', ' ').split(' ', 2)
        first = rest.startswith('>')
        parameters = [p.strip() for p in rest.lstrip('> ').split(',') if p.strip()]
        out[cls, name] = first, [None if p == '_' else tuple(p.rsplit(' ', 1)) if ' ' in p else (None, p) for p in parameters]
    return out
