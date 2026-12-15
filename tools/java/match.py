#!/usr/bin/env python3
"""Match unnamed functions of a class family to Java Edition methods.

A unit is a virtual slot (with every class that overrides it) or one non-virtual function. Each
unit is scored against candidate Java methods by what both refer to (strings, registry entries,
named calls, constants) and, for slots, by which classes override them. Accepted names become
anchors for the next round.

    match.py FAMILY [--evaluate]     writes work/match_<family>.tsv; --evaluate hides the names
                                     already known and reports how many are recovered"""
import collections, math, os, re, struct, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis'))
import facts
from decomp import ROOT, WORK, functions, family, signature, string_at

AUTO = re.compile(r'^(vfunc_(off[0-9a-f]+_)?\d+|Function_[0-9A-Fa-f]+(_\d+)?|FUN_[0-9a-f]+|thunk_\w+)$')
# console class -> Java 1.14 class, where the name differs
ALIAS = {'EnderCrystal': 'EndCrystal', 'ThrownExpBottle': 'ThrownExperienceBottle', 'SnowMan': 'SnowGolem',
         'VillagerGolem': 'IronGolem', 'MultiEntityMobPart': 'EnderDragonPart', 'Golem': 'AbstractGolem',
         'AgableMob': 'AgableMob', 'EvocationIllager': 'Evoker', 'IllusionIllager': 'Illusioner',
         'EvocationFangs': 'EvokerFangs', 'EyeOfEnderSignal': 'EyeOfEnder', 'FireworksRocketEntity': 'FireworkRocketEntity',
         'MinecartContainer': 'AbstractMinecartContainer', 'MinecartRideable': 'Minecart', 'Fish': 'AbstractFish',
         'TippableArrow': 'Arrow', 'VindicationIllager': 'Vindicator', 'MultiplayerLocalPlayer': 'LocalPlayer',
         'HalfSlabBlock': 'SlabBlock', 'LeafBlock': 'LeavesBlock', 'Bush': 'BushBlock', 'ThinFenceBlock': 'IronBarsBlock',
         'PortalBlock': 'NetherPortalBlock', 'JukeboxBlock::Entity': 'JukeboxBlockEntity',
         'RandomizableLockableContainerBlockEntity': 'RandomizableContainerBlockEntity',
         'LockableContainerBlockEntity': 'BaseContainerBlockEntity', 'LargeFeature': 'StructureFeature',
         'MapGenerator': 'WorldCarver', 'LevelSource': 'LevelReader'}

# systems that are not one class tree: a name for several roots
GROUPS = {
    'WorldGen': ['StructurePiece', 'StructureStart', 'LargeFeature', 'Feature', 'Biome', 'BiomeSource', 'BiomeDecorator',
                 'ChunkGenerator', 'ChunkSource', 'Layer', 'MapGenerator', 'Dimension', 'StructurePiece::BlockSelector',
                 'OceanMonumentPieces::MonumentRoomFitter', 'WoodlandMansionPieces::FloorRoomCollection',
                 'EndCityPieces::SectionGenerator'],
    'Storage': ['LevelData', 'LevelStorage', 'LevelStorageSource', 'ChunkStorage', 'SavedDataStorage', 'ConsoleSaveFile',
                'Tag', 'InputStream', 'OutputStream', 'C4JStorage'],
    'World': ['LevelSource', 'LevelChunk'],
    'Menus': ['UIScene', 'UIControl', 'GuiComponent', 'IUIController', 'AbstractContainerMenu', 'Slot', 'fuiFontSet',
              'FJ_FuiNode', 'fuiRenderNode', 'Tutorial', 'TutorialTask', 'TutorialHint', 'TutorialConstraint',
              'IUIScene_DLCUpsell', 'IUIScene_PlayerList', 'IUIScene_AbstractContainerMenu'],
    'Network': ['CPlatformNetworkManager', 'INetworkPlayer', 'Connection', 'Packet', 'PacketListener',
                'ClientGamePacketListener', 'ServerGamePacketListener', 'GameModePacket::Data',
                'ScoreboardPacket::Data', 'Socket::SocketOutputStream'],
    'Rendering': ['EntityRenderer', 'Model', 'Particle', 'TexturePack', 'TextureAtlasSprite'],
    'Ai': ['Goal', 'PathNavigation', 'NodeEvaluator'],
    'Rules': ['Recipe', 'Enchantment', 'GameRuleDefinition', 'GameMode', 'IScoreboardLayout', 'GameMedal',
              'StringRepresentable', 'Boxed', 'Predicate<std::tr1::shared_ptr<Entity>>', 'LevelListener'],
    'More': ['Nameable', 'GenericStats', 'C_4JProfile', 'ParticleProvider', 'C4JRender', 'GameCondition', 'NumericTag',
             'CTelemetryManager', 'C_4JInput', 'CommonMasterGameMode', 'std::tr1::enable_shared_from_this<Entity>',
             'std::tr1::enable_shared_from_this<BlockEntity>'],
    'States': ['Property', 'AbstractBlockState', 'BlockState', 'StateHolder', 'BlockStateDefinition'],
}


def java_name(console):
    """the Java class that a console class corresponds to"""
    return ALIAS.get(console, console.split('::')[-1])
NOISE = {'entity', 'mob', 'mobs', 'block', 'item', 'random', 'generic', 'tile', 'game'}
_IMAGE = None


def float_at(address):
    global _IMAGE
    if _IMAGE is None:
        _IMAGE = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
    o = address - 0x82000000
    if not 0 <= o < len(_IMAGE) - 4:
        return None
    v = struct.unpack_from('>f', _IMAGE, o)[0]
    return v if 1e-3 <= abs(v) <= 1e5 and round(v, 4) == round(v, 6) else None


def number(v):
    return None if v in (0.0, 1.0, -1.0, 2.0) else round(v, 4)


def registry(owner, member):
    owner = owner.lower().rstrip('s')
    if owner not in ('soundevent', 'item', 'block', 'mobeffect', 'enchantment', 'potion'):
        return None
    words = frozenset(w for w in re.split(r'[^a-z0-9]+', member.lower()) if w and w not in NOISE)
    return words and ('ref', owner, words)


def console_features(text):
    out = set()
    for a in re.findall(r'0xffffffff(82[0-9a-f]{6})', text):
        s = string_at(int(a, 16))
        if s:
            out.add(('str', s))
    for owner, member in re.findall(r'\b(SoundEvents|Items|Blocks|MobEffects|Enchantments|Potions)::(\w+)', text):
        r = registry(owner, member)
        if r:
            out.add(r)
    body = text.split('{', 1)[-1]
    calls = re.findall(r'\b(?:\w+::)+(~?\w+)\(', body) + re.findall(r'vtbl->(\w+)\)', body)
    for c in calls:
        if not AUTO.match(c) and c not in ('__thiscall',):
            out.add(('call', c))
    for h in re.findall(r'\b0x([34cb][0-9a-f]{15})\b', body):
        v = number(struct.unpack('>d', bytes.fromhex(h))[0])
        if v is not None and 1e-3 <= abs(v) <= 1e6:
            out.add(('num', v))
    for a in re.findall(r'\bDAT_(8[2-4][0-9a-f]{6})\b', body):
        v = float_at(int(a, 16))
        if v is not None and number(v) is not None:
            out.add(('num', number(v)))
    # integer constants, not the offsets of field accesses (those follow a + or -)
    for h in re.findall(r'(?<![\w+\-] )(?<![\w+\-])(0x[0-9a-f]{1,4}|\d{1,5})(?![\w\]])', body):
        v = int(h, 16) if h.startswith('0x') else int(h)
        if (10 if h.startswith('0x') else 3) <= v <= 6000:
            out.add(('num', float(v)))
    return out


def java_features(method):
    out = {('str', s) for s in method['strings']}
    for ref in method['refs']:
        r = registry(*ref.split('.', 1))
        if r:
            out.add(r)
    out |= {('call', c) for c in method['calls']}
    out |= {('num', number(v)) for v in method['numbers'] if number(v) is not None}
    return out


class Hierarchy:
    def __init__(self):
        self.base, self.size = {}, {}
        for line in open(os.path.join(WORK, 'rtti_classes.tsv')):
            p = line.rstrip('\n').split('\t')
            if p[0] == 'class' or p[3] != '0':
                continue
            bases = [b.strip() for b in p[1].split(', ') if b.strip()]
            self.base[p[0]] = bases[0] if bases else None
            self.size[p[0]] = int(p[4])

    def chain(self, c):
        out = []
        while c and c not in out:
            out.append(c)
            c = self.base.get(c)
        return out

    def members(self, spec):
        """the classes of a group, or of the tree under one root"""
        if spec == '*':          # every class
            return set(self.base)
        roots = GROUPS.get(spec, [spec])
        return {c for root in roots for c in family(root) | {root} if root in self.chain(c)}

    def introducer(self, c, slot):
        """The furthest ancestor of c whose vtable already has this slot."""
        best = c
        for a in self.chain(c):
            if self.size.get(a, 0) > slot:
                best = a
        return best


class Java:
    def __init__(self):
        self.classes = facts.load()

    def chain(self, c):
        out = []
        while c in self.classes and c not in out:
            out.append(c)
            c = self.classes[c]['super']
        return out

    @staticmethod
    def virtual(m):
        return not m['static'] and not m['private'] and not m['name'].startswith(('<', 'lambda$', 'access$'))


def load(root, evaluate):
    """-> (units, java, hierarchy, truth). A unit: {'key', 'kind', 'class', 'impls': {class: features},
    'argc': {class: n}, 'address': {class: a}, 'name'}"""
    h = Hierarchy()
    fam = h.members(root)
    slot_names, guessed = {}, set()     # (class, name) -> slot, for the slots already named
    for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
        p = line.rstrip('\n').split('\t')
        if not line.startswith('#') and len(p) >= 3 and p[1].isdigit() and p[0] != 'class':
            slot_names[p[0], p[2]] = int(p[1])
            # names that rest only on the declaration order are claims to check, not knowledge
            if len(p) > 3 and re.search(r'alignment|declaration order', p[3]):
                guessed.add((p[0], p[2]))
    named_slot = {}            # (function's class, name) -> slot
    for c in fam:
        for a in h.chain(c):
            for (owner, name), slot in slot_names.items():
                if owner == a:
                    named_slot.setdefault((c, name), slot)
    unsure = {n for (_, n) in guessed}

    units, truth, claims = {}, {}, {}
    hidden = {n for (_, n) in named_slot}
    for name, address, text in functions():
        if '::' not in name:
            continue
        c, short = name.rsplit('::', 1)
        if c not in fam:
            continue
        features = {f for f in console_features(text) if not (f[0] == 'call' and f[1] in unsure)}
        slot, known = None, None
        m = re.match(r'vfunc_(\d+)$', short)
        if m:
            slot = int(m.group(1))
        elif (c, short) in named_slot:
            slot = named_slot[c, short]
            known = None if short in unsure else short
        elif not AUTO.match(short) and short.lstrip('~') != c.split('::')[-1]:
            known = short
        elif not short.startswith(('Function_', 'FUN_')):
            continue
        if evaluate:
            features = {f for f in features if not (f[0] == 'call' and f[1] in hidden)}
        if slot is not None:
            intro = h.introducer(c, slot)
            key, kind = ('slot', intro, slot), 'slot'
        else:
            intro, key, kind = c, ('function', c, address), 'function'
        unit = units.setdefault(key, {'key': key, 'kind': kind, 'class': intro, 'impls': {}, 'argc': {},
                                      'address': {}, 'name': None})
        unit['impls'][c] = features
        unit['address'][c] = address
        _, args = signature(text)
        unit['argc'][c] = None if args is None else len(args)
        if not known and short in unsure:
            claims[key] = short
        if known:
            truth[key] = known
            if not evaluate:
                unit['name'] = known
    return units, Java(), h, truth, claims


def candidates(java, units):
    """{console class: (virtual candidates, other candidates)}: a candidate is
    {'name', 'args', 'impls': {java class: features}, 'argc'}"""
    declared = collections.defaultdict(dict)       # (name, args) -> {java class: method}
    for c, info in java.classes.items():
        for m in info['methods']:
            declared[m['name'], tuple(m['args'])][c] = m
    out = {}
    for unit in units.values():
        intro = unit['class']
        key = (intro, unit['kind'])
        if key in out:
            continue
        jc = java_name(intro)
        found = []
        if jc in java.classes:
            inherited = {(m['name'], tuple(m['args'])) for a in java.chain(jc)[1:] for m in java.classes[a]['methods']}
            for m in java.classes[jc]['methods']:
                sig = (m['name'], tuple(m['args']))
                if m['name'].startswith(('<', 'lambda$', 'access$')):
                    continue
                if unit['kind'] == 'slot' and (not java.virtual(m) or sig in inherited):
                    continue
                impls = {k: java_features(v) for k, v in declared[sig].items() if jc in java.chain(k)}
                found.append({'name': m['name'], 'args': sig[1], 'impls': impls, 'argc': m['argc'], 'static': m['static']})
        out[key] = found
    return out


def score(unit, cand, weight, universe):
    total, shared = 0.0, 0
    pairs = [(c, java_name(c)) for c in unit['impls']]
    for c, jc in pairs:
        if jc in cand['impls']:
            ours, theirs = unit['impls'][c], cand['impls'][jc]
            common = ours & theirs
            w = sum(weight.get(f, 1.0) for f in common)
            if common:          # shared evidence counts for less between two large functions
                total += w * (len(common) / math.sqrt(len(ours) * len(theirs))) ** 0.5 * 2
            shared += len(common)
    matched = sum(1 for _, jc in pairs if jc in cand['impls'])
    total /= max(1, matched) ** 0.5
    if unit['kind'] == 'slot':
        ours = {jc for _, jc in pairs if jc in universe}
        theirs = set(cand['impls']) & universe
        union = ours | theirs
        overlap = len(ours & theirs) / len(union) if union else 0
        total += 8.0 * overlap ** 2 * min(1.0, len(ours & theirs) / 3)
    argc = [n for n in unit['argc'].values() if n is not None]
    if argc:
        total *= 1.0 if max(argc) == cand['argc'] else 0.8 if abs(max(argc) - cand['argc']) == 1 else 0.55
    return total, shared


def match(units, java, evaluate_keys, threshold=3.0, margin=1.5):
    pool = candidates(java, units)
    frequency = collections.Counter(f for methods in java.classes.values() for m in methods['methods'] for f in java_features(m))
    weight = {f: max(0.0, math.log(400 / n)) / 2 for f, n in frequency.items()}
    universe = {java_name(c) for u in units.values() for c in u['impls']} & set(java.classes)
    accepted = {}
    taken = collections.defaultdict(set)      # introducing class -> java signatures used
    for u in units.values():
        if u['name']:
            taken[u['class'], u['kind']].add(u['name'])
    for round_ in range(8):
        proposals = []
        for key, u in units.items():
            if u['name'] or key in accepted or (evaluate_keys is not None and False):
                continue
            ranked = []
            for cand in pool[u['class'], u['kind']]:
                if cand['name'] in taken[u['class'], u['kind']]:
                    continue
                s, shared = score(u, cand, weight, universe)
                ranked.append((s, shared, cand['name'], cand['args']))
            ranked.sort(reverse=True)
            if ranked and ranked[0][0] >= threshold:
                second = next((r[0] for r in ranked[1:] if r[2] != ranked[0][2]), 0.0)
                if ranked[0][0] >= margin * second:
                    proposals.append((ranked[0][0] / (second + 1.0), ranked[0][0], second, ranked[0][1], key, ranked[0][2]))
        new = 0
        for _, best, second, shared, key, name in sorted(proposals, reverse=True, key=lambda p: (p[0], p[1])):
            u = units[key]
            if name in taken[u['class'], u['kind']]:
                continue
            accepted[key] = (name, round(best, 1), round(second, 1), shared, round_)
            taken[u['class'], u['kind']].add(name)
            new += 1
        if not new:
            break
        # accepted names are now things other functions can be seen to call
        renamed = {f"vfunc_{k[2]}": v[0] for k, v in accepted.items() if k[0] == 'slot'}
        del renamed
    return accepted


def main():
    root, evaluate = sys.argv[1], '--evaluate' in sys.argv
    units, java, h, truth, claims = load(root, evaluate)
    accepted = match(units, java, set(truth) if evaluate else None)
    if evaluate:
        known = {k: v for k, v in truth.items() if any(v == m['name'] for methods in java.classes.values() for m in methods['methods'])}
        for kind in ('slot', 'function'):
            keys = [k for k in known if k[0] == kind]
            answered = [k for k in keys if k in accepted]
            right = [k for k in answered if accepted[k][0] == known[k]]
            print(f'{kind}: {len(keys)} known names, {len(answered)} answered, {len(right)} correct')
            for k in [k for k in answered if accepted[k][0] != known[k]][:8]:
                print('    wrong:', k[1], k[2], 'is', known[k], 'got', accepted[k])
        return
    out = os.path.join(WORK, f'match_{root}.tsv')
    with open(out, 'w') as f:
        for key, (name, best, second, shared, round_) in sorted(accepted.items(), key=str):
            f.write(f'{key[0]}\t{key[1]}\t{key[2]}\t{name}\t{best}\t{second}\t{shared}\n')
    todo = [u for k, u in units.items() if not u['name'] and k not in accepted]
    agree = sum(1 for k, v in accepted.items() if claims.get(k) == v[0])
    differ = [(k, claims[k], v[0]) for k, v in accepted.items() if k in claims and claims[k] != v[0]]
    print(f'alignment claims: {len(claims)}; matcher agrees with {agree}, contradicts {len(differ)}')
    print(f'{len(units)} units, {sum(1 for u in units.values() if u["name"])} already named, '
          f'{len(accepted)} matched ({sum(k[0] == "slot" for k in accepted)} slots), {len(todo)} left -> {out}')


if __name__ == '__main__':
    main()
