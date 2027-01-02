#!/usr/bin/env python3
"""Writes the classes of one system of the game as C++ (block entities, items, world generation, ...).

    write_family.py SYSTEM --report                       how many functions it can write, and why not the others
    write_family.py SYSTEM --show ADDRESS|Class...        prints what it would write
    write_family.py SYSTEM --write [Class...]             adds them to work/game

SYSTEM is a name of tools/site/rewrite_stats.py's list (`BlockEntity`, `Item`, `WorldGen`, ...) or of REST below. write_blocks.py knows a block's
methods from a table made by hand; here the signatures come from the code itself: which registers any version of a virtual method
reads, what each parameter is used for, and whether a value is left behind for the caller. Where Java Edition's descriptors or the
decompiler name a parameter's type, that gives its name."""
import collections, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
sys.path.insert(0, os.path.join(HERE, '..', 'site'))
import layout, results, write_blocks
from cpp import every, expressions, deep, KEYWORDS
from family_methods import NUMBERS, hints
from decomp import ROOT, WORK, functions, library, signature
from machine import save_helper, CONDITIONS
from match import Hierarchy, Java
from rewrite_stats import SYSTEMS, outside_families, scopes
from translate import Assign, C, Eval, If, Let, Return, Store, Translator, Unsupported, boolean, walk, wide
from write_blocks import FIELDS, PURE_CALL, Family, Files, Known, hand_on, report, write

FOLDERS = {'BlockEntity': 'blockentity', 'Item': 'item', 'WorldGen': 'worldgen', 'World': 'world', 'Storage': 'storage', 'Network': 'network',
           'Menus': 'menu', 'Rendering': 'rendering', 'Rules': 'rules'}
# the classes of no family (tools/site/categories.py sorts them into the page's systems): the groups `RestItem`, `RestAudio`, ... and their folders
REST = {'RestEntity': ('Entities and mobs', 'entity'), 'RestAi': ('AI goals', 'ai'), 'RestBlock': ('Blocks', 'block'), 'RestBlockEntity': ('Block entities', 'blockentity'),
        'RestItem': ('Items', 'item'), 'RestWorldGen': ('World generation', 'worldgen'), 'RestWorld': ('World', 'world'), 'RestStorage': ('Storage', 'storage'),
        'RestNetwork': ('Network', 'network'), 'RestMenus': ('Menus', 'menu'), 'RestRendering': ('Rendering', 'rendering'), 'RestRules': ('Rules', 'rules'),
        'RestStats': ('Stats and achievements', 'stats'), 'RestAudio': ('Audio', 'audio'), 'RestCommands': ('Commands', 'command'),
        'RestPlatform': ('Platform (Xbox and 4J)', 'platform'), 'RestHelpers': ('Shared helpers', 'util')}
FOLDERS.update({group: folder for group, (_, folder) in REST.items()})
LOOSE = 'Loose'                                            # everything that is left, each with the class homes.py gives it
LONGEST, LONGEST_LINE = 120_000, 120   # characters of a function, and for each instruction it was made from, from which on it is written as steps
FOLDERS[LOOSE] = 'common'
# what a parameter of a class is called
NAMES = {'BlockPos': 'pos', 'BlockState': 'state', 'CompoundTag': 'tag', 'LivingEntity': 'mob', 'ItemInstance': 'item', 'ItemStack': 'item', 'AABB': 'box', 'Vec3': 'position',
         'LevelChunk': 'chunk', 'ChunkPrimer': 'primer', 'BoundingBox': 'box', 'WideString': 'text', 'ConsoleSaveFile': 'save', 'DamageSource': 'source'}
STANDARD = {'std::wstring': 'WideString', 'wstring': 'WideString'}
FIELDS[('BlockEntity', 0x10)] = 'Level'
FIELDS[('FJ_FuiNode', 0x4)] = 'fuiRenderNode'              # what a control of the interface is drawn with, and back
FIELDS[('fuiRenderNode', 0xDC)] = 'fuiRenderNodeTimeline'
FIELDS[('fuiRenderNode', 0xE0)] = 'FJ_FuiNode'


# classes whose names this source uses for the SDK's lists of registered things
RENAMED = {name: 'Registered' + name for name in ('Blocks', 'Items', 'SoundEvents', 'MobEffects', 'Potions')}
TEXT_TYPE = 'std::basic_string<wchar_t,std::char_traits<wchar_t>,std::allocator<wchar_t>>'
# functions that belong to a class but have no object, where Java Edition does not say so ...
STATIC = {'AABB': 'newPermanent newTemp newTempFromBlockPos newTempFromBlockPositions', 'Vec3': 'newPermanent newTemp', 'Blocks': 'getRegisteredBlock init',
          'Items': 'getRegisteredItem init', 'Potions': 'getRegistered init', 'Potion': 'registerPotions', 'Enchantments': 'init', 'MobEffects': 'init', 'SoundEvents': 'init register',
          'IntCache': 'releaseAll', 'System': 'currentTimeMillis', 'NbtIo': 'readFromByteArray writeToByteArray', 'BiomeColors': 'getAverageSkyColor', 'IronBarsBlock': 'isExceptionForConnection',
          'VillagePieces': 'findAndCreatePieceFactory generateAndAddPiece generateAndAddRoadPiece', 'SpellcasterIllager::SpellType': 'byId', 'StringTable': 'getString',
          'Direction': 'getRandomHorizontal',
          'Mth': 'wrapDegreesDouble clampInt clampDouble floorDiv wrapDegreesFmod absDifference'}
# ... and those that have one here though Java's namesake has none
WITH_OBJECT = {'BlockPos', 'RandomizableContainerBlockEntity', 'SynchedEntityData'}


# methods whose parameters are known in full, by name: a version that leaves out a whole number would otherwise seem to begin with a floating point one
LAYOUTS = {'createParticle': [('uint32_t', 'id'), ('Level*', 'level')] + [('double', n) for n in ('x', 'y', 'z', 'xSpeed', 'ySpeed', 'zSpeed')] + [('uint64_t', 'arguments')]}


def identifier(name):
    """a class of the game as the name of a class of this source: Outer::Inner is OuterInner"""
    name = RENAMED.get(name, name).replace('DataItem_Impl<BlockPos*>', 'DataItem_ImplBlockPosPointer').replace(TEXT_TYPE, 'WideString').removeprefix('local_classes::')
    return re.sub(r'\W+', '', re.sub(r'<(\w)', lambda m: m[1].upper(), name))


def is_auto(name): return bool(re.match(r'(FUN_|Function_|thunk_|vfunc|slot\d|sub_)', name)) or not re.fullmatch(r'\w+', name)


class SystemKnown(Known):
    """the classes of a system, and the signatures worked out for their virtual methods"""
    def __init__(self, machine):
        super().__init__(machine)
        self.doubted = collections.defaultdict(set)              # function -> parameters whose class turned out wrong
        self.primary, self.inferred, self.pointees, self.real = {}, {}, {}, {}
        self.in_tables = {self.word(int(r[2], 16) + 4 * i) for r in self.rows for i in range(int(r[4]))}
        for r in self.rows:
            if r[3] == '0': self.primary[r[0]] = next((b.strip() for b in r[1].split(', ') if b.strip()), None)
        for line in open(os.path.join(WORK, 'field_types.tsv')):
            cls, offset, kind = line.rstrip('\n').split('\t')
            if kind.endswith(' *'): FIELDS.setdefault((cls, int(offset)), kind[:-2])

    def chain(self, cls):
        out = []
        while cls and cls not in out: out.append(cls); cls = self.primary.get(cls)
        return out

    def object(self, e):
        if e[0] == 'arg' and e[1] in self.parameters and self.parameters[e[1]][1] == 'this': return self.real.get(self.owner, self.owner)
        found = super().object(e)
        if found is None and e[0] == 'ld' and e[1] == 'u32' and e[2][0] == 'add' and e[2][2][0] == 'c':
            cls = self.object(e[2][1])
            for c in self.chain(cls) if cls else ():
                if (c, e[2][2][1]) in FIELDS: return FIELDS[c, e[2][2][1]]
        if found is None and e[0] == 'ld' and e[1] == 'u32' and e[2][0] == 'arg': return self.pointees.get(e[2][1])
        if found is None and e[0] == 'add' and e[2][0] == 'c':          # an interface of the object, which has its table further on
            cls = self.object(e[1])
            for c in self.chain(cls) if cls else ():
                for r in self.second.get((c, e[2][1]), ()):
                    base = self.system.second_base(r)
                    if base: return base
        return None if found == 'void' else self.real.get(found, found)

    def doubt(self, function, expression):
        base = expression
        while base[0] in ('ld', 'add'): base = base[2] if base[0] == 'ld' else base[1]
        if base == expression and base[0] == 'arg' and self.parameters.get(base[1], ('', 'this'))[1] == 'this':
            return function not in self.in_tables                  # a method that is in no table may have been put with the wrong class: only its name says where it belongs
        if base[0] != 'arg' or self.parameters.get(base[1], ('', 'this'))[1] == 'this': return True
        self.doubted[function].add(base[1])
        return True

    def introducer(self, cls, slot):
        """the topmost class whose table has the slot"""
        return next((c for c in reversed(self.chain(cls)) if self.count.get(c, 0) > slot), cls)

    def virtual(self, owner, slot, written):
        if owner in self.vtable and not self.is_block(owner):
            top = self.introducer(owner, slot)
            if (top, slot) in self.inferred: return set(self.inferred[top, slot])
        return super().virtual(owner, slot, written)

    def slot_name(self, call):
        owner, slot = call.owner, call.slot
        if owner in self.vtable and not self.is_block(owner):
            for c in self.chain(owner):
                if slot in self.slots.get(c, {}) and self.count.get(c, 0) > slot: return identifier(c), self.slots[c][slot]
            return identifier(self.introducer(owner, slot)), f'slot{slot}'
        group, name = super().slot_name(call)
        return identifier(group), name


class System(Family):
    def __init__(self, group):
        from machine import Machine
        self.group, self.folder = group, FOLDERS[group]
        self.machine = Machine()
        self.known = k = SystemKnown(self.machine)
        import glob
        self.done = {int(x, 16) for f in glob.glob(os.path.join(os.environ.get('MCX_GLUE_DIR') or os.path.join(WORK, 'recomp', 'gen', 'game', 'glue'), '*.cpp')) for x in re.findall(r'MCX_OVERRIDE(?:_BEHIND)?\(\w+, ([0-9A-F]{8})', open(f).read())}
        hierarchy = Hierarchy()
        earlier = set()
        for _, g in SYSTEMS:
            if g == group: break
            earlier |= set(hierarchy.members(g))
        self.loose = set()                                       # functions that only live in a class's file: they have no object
        if group == LOOSE:
            import homes
            self.homes = homes.read()
            self.members = sorted({c for _, c, _, _ in self.homes})
        elif group in REST: self.members = sorted(c for c, system in outside_families(hierarchy).items() if system == REST[group][0])
        else: self.members = [c for c in hierarchy.members(group) if c not in earlier]
        self.classes = {identifier(c) for c in self.members}
        k.system, k.second = self, collections.defaultdict(list)
        for r in k.rows:
            if r[3] != '0': k.second[r[0], int(r[3], 16)].append(r)
        k.real = {identifier(c): c for c in list(k.vtable) + self.members}
        self.text = {}
        self.own, self.extra, self.compiler_made, self.names, self.facts = collections.OrderedDict(), {}, set(), {}, {}
        self.forced = collections.defaultdict(set)               # address -> parameters found while writing
        self.taken = collections.defaultdict(set)                # class -> the names of its methods so far
        self.collect()
        self.infer()

    # ---- which functions there are
    def collect(self):
        k, order = self.known, sorted(self.members, key=lambda c: (len(self.known.chain(c)), c))
        rows, wanted = [], set(self.members)
        if self.group == LOOSE:
            texts = {int(address, 16): text for _, address, text in functions()}
            for a, c, name, member in self.homes:
                if not member: self.loose.add(a)
                rows.append((a, c, name or f'FUN_{a:08x}', texts.get(a, '')))
        for name, address, text in functions() if self.group != LOOSE else ():
            if library(address): continue
            parts = scopes(name)
            if len(parts) > 1 and '::'.join(parts[:-1]) in wanted: rows.append((int(address, 16), '::'.join(parts[:-1]), parts[-1], text))
        given = {a: (c, n) for a, c, n, _ in rows}
        self.text = {a: t for a, _, _, t in rows}
        self.where = {}                                          # address -> (class, slot, offset of a second base, name)
        self.versions = collections.defaultdict(list)            # (class that adds a slot, slot, offset) -> addresses
        self.key = {}
        for c in order:
            if c not in k.vtable: continue
            for i in range(k.count[c]):
                a = k.word(k.vtable[c] + 4 * i)
                if a == PURE_CALL or a not in self.machine.lines: continue
                key = (k.introducer(c, i), i, 0)
                if a not in self.versions[key]: self.versions[key].append(a)
                if a in self.done or a in self.where: continue
                name = next((k.slots[x][i] for x in k.chain(c) if i in k.slots.get(x, {})), None)
                if name is None and a in given and not is_auto(given[a][1]): name = given[a][1]
                self.where[a] = c, i, 0, name or f'vfunc_{i}'; self.key[a] = key
        for r in sorted((r for r in k.rows if r[0] in wanted and r[3] != '0'), key=lambda r: (len(k.chain(r[0])), r[0], int(r[3], 16))):
            offset, base = int(r[3], 16), self.second_base(r)
            for i in range(int(r[4])):
                a = k.word(int(r[2], 16) + 4 * i)
                if a == PURE_CALL or a not in self.machine.lines: continue
                key = (base or r[0], i, 0 if base else offset)
                if a not in self.versions[key]: self.versions[key].append(a)
                if a in self.done or a in self.where: continue
                name = k.slots.get(base, {}).get(i) if base else None
                self.where[a] = r[0], i, offset, name or f'{identifier(base or "base")}_{i}'; self.key[a] = key
        places = {c: i for i, c in enumerate(order)}
        for a, c, name, _ in sorted(rows, key=lambda r: (places[r[1]], r[0])):
            if a in self.where or a in self.done or a not in self.machine.lines: continue
            short = re.sub(r'<.*', '', c.split('::')[-1])
            if name == short: name = 'construct'
            elif name.startswith('~') or name == 'destructor': name = 'destroy'
            elif name.endswith('_deleting'): name = 'destroyAndFree'
            name = re.sub(r'\W+', '_', name).strip('_')
            self.where[a] = c, None, 0, f'{"unnamed" if a in self.loose else "function"}_{a:08X}' if is_auto(name) else name          # (a constant for a call is named function_...)

    def second_base(self, row):
        """which class a second table of an object belongs to: one above it with as many methods that is not on the main line"""
        found = self.candidates(row)
        if len(found) < 2: return found[0] if found else None
        k = self.known
        if not hasattr(self, 'tables'):                         # what the tables that can only be one class's hold
            self.tables = collections.defaultdict(set)
            for r in k.rows:
                if r[3] != '0':
                    only = self.candidates(r)
                    if len(only) == 1: self.tables[only[0]] |= self.behind(r)
        rows = [r for r in k.rows if r[0] == row[0] and r[3] != '0' and r[4] == row[4]]
        taken = {}
        direct = k.bases.get(row[0], set())                    # a class's own interfaces come before those they all share
        for score, r, b in sorted(((len(self.behind(r) & self.tables[b]), r, b) for r in rows for b in found), key=lambda x: (-x[0], x[2] not in direct, int(x[1][3], 16), x[2])):
            if tuple(r) not in taken and b not in taken.values(): taken[tuple(r)] = b
        return taken.get(tuple(row))

    def behind(self, row):
        """the functions of a second table, where one only moves the object's address the one it goes on to"""
        out = set()
        for i in range(int(row[4])):
            a = self.known.word(int(row[2], 16) + 4 * i)
            way = self.passes_on(a)
            out.add(way[1] if way else a)
        return out - {PURE_CALL}

    def passes_on(self, a):
        """(register of the object, function) when a function only moves the object's address to where another function wants it"""
        lines = self.machine.lines.get(a, ())
        m = re.match(r'b 0x(\w+)$', lines[-1]) if 1 < len(lines) <= 4 else None
        moved = {l.split(' ')[1].split(',')[0] for l in lines[:-1] if l.startswith(('addi r3,r3', 'addi r4,r4', 'subf r'))}
        return (moved.pop(), int(m[1], 16)) if m and len(moved) == 1 and all(l.startswith(('addi', 'subf', 'lwz r11,-4(')) for l in lines[:-1]) else None

    def candidates(self, row):
        k = self.known
        seen, todo = set(), [row[0]]
        while todo:
            c = todo.pop()
            for b in k.bases.get(c, ()):
                if b not in seen: seen.add(b); todo.append(b)
        return sorted(b for b in seen - set(k.chain(row[0])) if k.count.get(b) == int(row[4]))

    # ---- what the code says of a function's parameters and its result
    def ends(self, a):
        """what r3 and f1 hold where the function returns: 'arg' (as the caller left it), 'new' (written, and read by nothing here), 'old' (written and read since) or the function called last"""
        if a in self.facts: return self.facts[a]
        self.facts[a] = {'r3': set(), 'f1': set()}
        f, out = self.machine.function(a), {'r3': set(), 'f1': set()}
        for reg in ('r3', 'f1'):
            seen, todo = set(), [(f.address, 'arg')]
            while todo:
                label, held = todo.pop()
                if (label, held) in seen: continue
                seen.add((label, held))
                b, ended = f.blocks[label], False
                for i in b.code:
                    if i.op == 'bl' and not save_helper(i.target or 0):
                        if reg in self.machine.changed(i.target): held = i.target
                    elif i.op == 'bctrl': held = 'virtual'
                    elif i.op == 'b' and i.target not in f.blocks:
                        if self.machine.lines.get(i.target) == ['blr']: held = 'arg'          # does nothing: what is left there was meant for it
                        elif not save_helper(i.target): held = i.target if reg in self.machine.changed(i.target) else held
                        out[reg].add(held); ended = True; break
                    elif i.op == 'bctr': out[reg].add('virtual'); ended = True; break
                    elif i.op == 'blr': out[reg].add(held); ended = True; break
                    else:
                        if i.op.endswith('lr') and i.op[:-2] in CONDITIONS: out[reg].add(held)
                        if reg in i.reads and held == 'new': held = 'old'
                        if reg in i.writes: held = 'new'
                if not ended: todo += [(n, held) for n in b.next if n in f.blocks]
                for n in b.next:
                    if isinstance(n, tuple) and n[0] == 'tail': out[reg].add(n[1])
        self.facts[a] = out
        return out

    def gives(self, a, depth=0):
        """does the function leave a value on purpose? (True, False, or None when only its caller could tell)"""
        ends = self.ends(a)['r3']
        if 'r3' in self.machine.gives.get(a, ()) or 'new' in ends: return True
        if 'arg' in ends or not ends: return False
        if ends <= {'old'}: return None
        for e in ends:
            if isinstance(e, int) and depth < 6 and e in self.machine.lines:
                if self.gives(e, depth + 1) is False: return False
            if e in (0x82B8E638, 0x82223410): return False       # operator delete, and letting go of a shared pointer
        return False if a in self.callers else None

    def is_number(self, a):
        """does a function give a floating point number, going by its own code and by its callers?"""
        read, gives, ends = self.read.get(a, {}), self.machine.gives.get(a, frozenset()), self.ends(a)
        return set(read) == {'f1'} or not read and ('f1' in gives and 'r3' not in gives or 'new' in ends['f1'] and 'new' not in ends['r3'])

    def hands_on_a_number(self, a):
        """is all a function does to go on to another one that gives a floating point number?"""
        lines = self.machine.lines.get(a, ())
        onward = [l for l in lines if l == 'bctr' or re.match(r'b 0x', l) and int(l[4:], 16) in self.machine.lines]
        if not onward or 'blr' in lines: return False
        if 'bctr' not in onward: return all(self.is_number(int(l[4:], 16)) for l in onward)
        if len(onward) != lines.count('bctr'): return False
        code = Translator(self.machine, self.known).translate(a, 'f1')
        calls = [s.value[1] for s in every(code) if isinstance(s, Return) and s.value is not None and s.value[0] == 'call']
        found = [v for c in calls if c.kind == 'virtual' for v in self.known.implementations(c.owner, c.slot) if v != a]
        return bool(found) and all(self.is_number(v) for v in found if v != PURE_CALL and len(self.machine.lines.get(v, ())) and not any(l == 'bctr' for l in self.machine.lines[v]))

    def result(self, a, versions):
        """the C++ type of what a method returns"""
        if not hasattr(self, 'read'): self.read = results.survey(self.machine)
        read = set().union(*(self.read.get(v, {}) for v in [a] + versions))
        if (self.where[a][0], self.where[a][3]) in NUMBERS: return 'double'
        if read == {'f1'} or not read and any(self.hands_on_a_number(v) for v in [a] + versions): return 'double'
        gives = self.machine.gives.get(a, frozenset())
        if 'f1' in gives and 'r3' not in gives: return 'double'
        ends = self.ends(a)
        if 'new' in ends['f1'] and 'new' not in ends['r3'] and 'r3' not in gives: return 'double'
        if 'r3' in gives: return 'uint32_t'
        verdicts = [self.gives(v) for v in versions or [a]]
        if self.gives(a) is False and 'r3' not in read: return 'void'
        if True in verdicts: return 'uint32_t'
        return 'void' if False in verdicts else 'uint32_t'

    def infer(self):
        machine = self.machine
        self.callers = {i.target for a, l in machine.lines.items() if l for i in self.calls(a)}          # called in the middle of something: whether the result is read shows
        self.usage, self.returned, self.stacked = {}, {}, {}
        for a in self.where: self.look(a)
        for a, versions in ((a, self.versions.get(self.key.get(a), [])) for a in self.where):
            for v in versions:
                if v not in self.usage and v in machine.lines: self.look(v)
        self.first = {a: self.result_first(a) for a in self.where}
        for key, versions in self.versions.items():             # one version may not show it: most of those that do anything decide
            votes = [self.first.get(v, False) for v in versions if v in self.where and self.machine.takes.get(v)]
            clear = [self.first[v] for v in versions if v in self.where and self.passes_on(v)]
            if clear: votes = clear
            if votes:
                for v in versions:
                    if v in self.where: self.first[v] = sum(votes) * 2 > len(votes)
        for key, versions in self.versions.items():
            takes = set().union(*(machine.takes.get(v, ()) for v in versions))
            self.known.inferred[key[:2]] = takes | {'r3'} if not key[2] else takes
        for a, (cls, slot, offset, name) in self.where.items():      # one that only goes on to another method of its object is given all that one takes
            lines = machine.lines.get(a, ())
            if lines.count('bctr') != 1 or lines[-1] != 'bctr' or lines[0] != 'lwz r11,0(r3)' or any(re.match(r'bl? |bctrl|L ', l) for l in lines): continue
            onward = [re.fullmatch(r'lwz r\d+,(\d+)\(r11\)', l) for l in lines]
            onward = [int(m[1]) // 4 for m in onward if m]
            if len(onward) != 1 or offset: continue
            written = {l.split(' ')[1].split(',')[0] for l in lines if ' ' in l and not l.startswith(('st', 'mt', 'c'))}
            more = {r for r in self.known.virtual(cls, onward[0], set()) or () if re.fullmatch(r'r([3-9]|10)|f\d+', r)} - written - machine.takes[a]
            if more:
                machine.takes[a] = frozenset(machine.takes[a] | more)
                key = self.key.get(a)
                if key and key[:2] in self.known.inferred: self.known.inferred[key[:2]] |= more
        for a in sorted(self.where, key=lambda a: list(self.where).index(a) if len(self.where) < 1 else 0): self.describe(a)

    def calls(self, a):
        for line in self.machine.lines[a]:
            if line.startswith('bl '):
                m = re.search(r'0x([0-9a-f]{8})$', line)
                if m: yield Target(int(m[1], 16))

    def look(self, a):
        """how the function uses what it is given"""
        k, usage = self.known, collections.defaultdict(set)
        k.parameters, k.owner = {}, 'Block'
        self.usage[a], self.returned[a] = usage, []
        returns = 'f1' if 'new' in self.ends(a)['f1'] and 'new' not in self.ends(a)['r3'] else 'r3'
        code = None
        for want in (returns, None):
            try: code = Translator(self.machine, k).translate(a, want); break
            except Exception: continue
        if code is None: return
        def root(e): return e[1] if e[0] == 'arg' else e[1][1] if e[0] == 'add' and e[1][0] == 'arg' and e[2][0] == 'c' else None
        def call(c):
            if c.kind == 'virtual':
                r = root(c.args[1 if c.first else 0])
                if r: usage[r].add('object')
            for i, x in enumerate(c.args):
                r = root(x)
                if r and c.kind == 'direct' and x[0] == 'arg': usage[r].add(('passed', c.target, i))
        for s in every(code):
            if isinstance(s, Store):
                r = root(s.address)
                if r: usage[r].add(('stored', s.address[2][1] if s.address[0] == 'add' else 0, s.size))
                if r and s.value[0] == 'c' and s.address[0] == 'arg' and 0x82000000 <= s.value[1] < 0x82200000: usage[r].add(('stored', 0, 'table'))
                if s.value[0] == 'arg': usage[s.value[1]].add(('kept', s.size))
            if isinstance(s, Eval): call(s.call)
            if isinstance(s, Return) and s.value is not None: self.returned[a].append(s.value)
            for e in expressions(s):
                for x in deep(e):
                    if x[0] == 'ld':
                        r = root(x[2])
                        if r: usage[r].add(('loaded', x[2][2][1] if x[2][0] == 'add' else 0, x[1]))
                    if x[0] == 'arg': usage[x[1]].add('seen')
                    if x[0] in ('sum64', 'sub64', 'shl64', 'shr64', 'seeds', 'op64') and any(y[0] == 'arg' for y in x[1:] if isinstance(y, tuple)):
                        for y in x[1:]:
                            if isinstance(y, tuple) and y[0] == 'arg': usage[y[1]].add('wide')
                    if x[0] == 'and' and x[1][0] == 'arg' and x[2] == C(1): usage[x[1][1]].add('flag')
                    if x[0] in ('s64', 'mul', 'sdiv') and x[1][0] == 'arg': usage[x[1][1]].add('number')
                    if x[0] == 'call': call(x[1])

    @staticmethod
    def pointed(usage): return 'object' in usage or any(isinstance(u, tuple) and u[0] in ('loaded', 'stored') for u in usage)

    def keeps_whole(self, a, register):
        """does the function put all 64 bits of an argument into its frame, before anything else is in that register?"""
        for line in self.machine.lines[a]:
            if re.match(rf'std {register},\d+\(r1\)', line): return True
            if re.match(rf'(?!st|cmp|b)\S+ {register},', line) or line.startswith('bctrl') or re.match('bl 0x(?!82b8e6)', line): return False
        return False

    def result_first(self, a):
        """is r3 the place for a structure the method returns, and the object in r4?"""
        cls, slot, offset, name = self.where[a]
        if a in self.loose: return False
        if re.search('construct|estr[ou]|operator|Destructor', name): return False
        hint = self.hint(a)
        if hint and self.machine.takes.get(a): return hint[0]
        if any(isinstance(u, tuple) and u[0] == 'stored' and u[1] == 0 and u[2] == 'table' for u in self.usage[a]['r3']): return False          # makes the object, or ends it
        if (a, 4) in self.known.doublewords()[0] or self.keeps_whole(a, 'r4'): return False          # r4 takes 64 bits, so it is no object
        way = self.passes_on(a)
        if way: return way[0] == 'r4'
        usage, returned = self.usage[a], self.returned[a]
        if not returned or any(r != ('arg', 'r3') for r in returned) or 'new' not in self.ends(a)['r3'] and not isinstance(next(iter(self.ends(a)['r3']), 0), int): return False
        if any(isinstance(u, tuple) and u[0] == 'loaded' for u in usage['r3']) and not any(isinstance(u, tuple) and u[0] == 'stored' for u in usage['r3']): return False
        if 'object' in usage['r3']: return False
        if any(u in usage['r4'] for u in ('flag', 'number')): return False
        return 'r4' in self.machine.takes.get(a, ()) or slot is not None

    def hint(self, a):
        """(result first, [(type, name)]) for a method family_methods.py knows"""
        if not hasattr(self, 'hints'): self.hints = hints()
        cls, slot, offset, name = self.where[a]
        for c in ([self.key[a][0]] if a in self.key else []) + self.known.chain(cls):
            if slot is not None and (c, name) in self.hints: return self.hints[c, name]
        return None

    def static(self, a):
        """does the function belong to its class without having an object?"""
        cls, slot, _, name = self.where[a]
        if a in self.loose: return True
        if self.group not in REST and self.group != LOOSE or slot is not None or re.match('construct|destroy|function_', name): return False
        name = name.rstrip('_')
        if name in STATIC.get(cls, '').split(): return True
        if cls in WITH_OBJECT: return False
        if not hasattr(self, 'java_classes'): self.java_classes = Java().classes
        found = [m['static'] for m in self.java_classes.get(cls.split('::')[-1], {'methods': ()})['methods'] if m['name'] == name]
        return bool(found) and all(found)

    # ---- the signature
    def write(self, address, file):
        """as Family's; a register that turns out to be used after all becomes a parameter"""
        for _ in range(16):
            try: return self.shortest(address, file, super().write(address, file))
            except Unsupported as e:
                m = re.match(r'uses ([rfs]\d+|fs\d+), which is not a parameter', str(e))
                result, name, parameters, first = self.extra[address][3]
                if str(e) == 'returns a value it did not work out' and result == 'uint32_t' and not first:          # what is left in r3 comes with a floating point number: nobody is given it
                    self.extra[address] = *self.extra[address][:3], ('void', name, parameters, first), self.extra[address][4]; continue
                if result == 'double' and str(e).endswith('r3 holds nothing known'):          # the number is only what its last call left there
                    self.extra[address] = *self.extra[address][:3], ('void', name, parameters, first), self.extra[address][4]; continue
                if not m or m[1] in self.forced[address]:
                    if self.group != LOOSE or address in write_blocks.IN_STEPS: raise
                    if address in write_blocks.RAW_FRAMES: write_blocks.IN_STEPS.add(address)
                    write_blocks.RAW_FRAMES.add(address); continue
                self.forced[address].add(m[1])
                self.describe(address)
        raise Unsupported('parameters that do not settle')

    def shortest(self, address, file, made):
        """a function whose ways part and meet so often that most of it would be repeated is written as numbered steps"""
        long = len(made[2]) > LONGEST and len(made[2]) > LONGEST_LINE * len(self.machine.lines[address])
        if self.group != LOOSE or address in write_blocks.IN_STEPS or not long: return made
        framed = address in write_blocks.RAW_FRAMES
        write_blocks.RAW_FRAMES.add(address); write_blocks.IN_STEPS.add(address)
        try:
            steps = super().write(address, file)
            if len(steps[2]) * 2 < len(made[2]): return steps
        except Unsupported: pass
        write_blocks.IN_STEPS.discard(address)
        if not framed: write_blocks.RAW_FRAMES.discard(address)
        return made

    def java(self):
        if not hasattr(self, 'types'):
            self.types = {}
            for line in open(os.path.join(WORK, 'prototypes.tsv')):
                p = line.rstrip('\n').split('\t')
                self.types.setdefault((p[0], p[1]), p[3].split(',') if p[3] else [])
        return self.types

    def kinds_named(self, a, count):
        """[class or None] for every parameter, from Java's descriptors or the decompiler"""
        cls, slot, _, name = self.where[a]
        for c in self.known.chain(cls):
            found = self.java().get((c, name))
            if found and len(found) == count and any('void' not in f for f in found): return found
        best = [None] * count
        for v in [a] + self.versions.get(self.key.get(a), []):          # one version's types may be known better than another's
            for i, f in enumerate(self.declared(v, count, self.static(a))):
                if best[i] is None: best[i] = f
        return best

    def declared(self, a, count, static=False):
        """the types the decompiler gave a function's parameters"""
        if not hasattr(self, 'declarations'): self.declarations = {int(x, 16): t for _, x, t in functions()}
        head = ' '.join(re.sub(r'/\*.*?\*/', '', self.declarations.get(a, ''), flags=re.S).split('{', 1)[0].split())
        m = re.search(r'\((.*)\)\s*$', head)
        found = [re.sub(r'\s*\b(param_\d+|this)$', '', f.strip()).strip() for f in m[1].split(',')] if m else []
        found = [re.sub(r'(\w)\*', r'\1 *', f) if f and not re.match(r'undefined|void|u?int\b', f) else None for f in found[0 if static else 1:]]
        return found if len(found) == count else [None] * count

    def describe(self, a):
        machine, k = self.machine, self.known
        cls, slot, offset, name = self.where[a]
        versions = self.versions.get(self.key.get(a), [])
        takes = set(machine.takes.get(a, ())).union(*(machine.takes.get(v, ()) for v in versions if self.first.get(v, self.first[a]) == self.first[a]))
        first, static = self.first[a], self.static(a)
        if self.usage.get(a): takes |= {r for r in self.usage[a] if r[0] == 's' or re.fullmatch('r([4-9]|10)|f([1-9]|1[0-3])', r) and 'seen' in self.usage[a][r] | ({'seen'} if self.usage[a][r] else set())}
        if static and not self.usage[a]['r3']: takes -= {'r3'}          # what is left there is nobody's
        takes |= self.forced[a]
        if self.group in REST and first and name == 'toString': takes &= {'r3', 'r4'}          # what its text's format seems to be handed is left over
        whole = max((int(r[1:]) for r in takes if r[0] == 'r'), default=2 if static else 3)
        floats = max((int(r[1:]) for r in takes if r[0] == 'f' and r[1] != 's'), default=0)
        floating_places = {int(r[2:]) for r in takes if r[:2] == 'fs'}
        for v in [a] + versions: self.stack_arguments(v)
        merged = collections.defaultdict(set)
        for v in [a] + versions:
            for r, u in self.usage.get(v, {}).items(): merged[r] |= u
        # whole numbers and floating point ones each have their own registers, but a floating point one uses up the place of a whole one
        parameters, places, left = [], [], list(range(1, floats + 1))
        count = self.stack_arguments(a)
        given = {int(r[1:]) - 3 for r in takes if r[0] == 'r'} | {int(re.sub(r'\D', '', r)) for r in takes if re.match('f?s', r)}
        last = max([whole - 3, count - 1] + list(given))
        n = (2 if first else 1) - static
        while n <= last or left:
            if n not in given and left: places.append(f'f{left.pop(0)}')
            else: places.append(f'r{n + 3}' if n < 8 else f'fs{n}' if n in floating_places else f's{n}')
            n += 1
        layout_ = LAYOUTS.get(name) if self.group in REST and not first else None
        if layout_: places, number = [], 0
        for i, (kind, _) in enumerate(layout_ or ()):
            if kind == 'double': number += 1; places.append(f'f{number}')
            else: places.append(f'r{i + 4}' if i < 7 else f's{i + 1}')
        if layout_ and not any(r in takes | set(merged) for r in places[-1:]): places.pop()
        named = self.kinds_named(a, len(places) + bool(first))
        if first: named = named[1:]
        used = {'this'}
        hint = (self.hint(a) or (False, []))[1]
        if first: hint = hint[1:]
        for i, r in enumerate(places):
            kind, label = self.parameter(r, merged[r], named[i], i, r in self.known.doubted[a])
            if i < len(hint) and hint[i] and (hint[i][0] is None or r[0] != 'f') and r not in self.known.doubted[a]: kind, label = hint[i][0] or kind, hint[i][1]
            if r[0] == 'r' and kind != 'uint64_t' and any((v, int(r[1:])) in k.doublewords()[0] for v in [a] + versions): kind, label = 'uint64_t', label if kind == 'uint32_t' else 'value' if i == 0 else f'value{i + 1}'
            if r[0] != 'f' and name.startswith('set') and len(places) == 1 and len(name) > 3 and label.startswith(('value', 'object')): label = name[3].lower() + name[4:]
            if layout_: kind, label = layout_[i]
            base, n = label, 2
            while label in used or label in KEYWORDS: label = f'{base}{n}'; n += 1
            used.add(label); parameters.append((kind, label))
        if self.counter.poses() and a in self.counter.poses(): parameters = [(k, l) for k, l in parameters[:7]] + [('AnimationParameters', 'pose')]
        result = self.result(a, versions)
        if result == 'uint32_t' and self.returned.get(a):
            values = [strip(v) for v in self.returned[a]]
            others = [strip(v) for x in versions if self.returned.get(x) and self.gives(x) is not False for v in self.returned[x]]
            if all(boolean(v) for v in values + others): result = 'bool'
            elif any(wide(v) for v in values + others) or any(k.long_function(v) for v in [a] + versions): result = 'uint64_t'
        if first:
            shapes = {u[1:] for u in self.usage[a]['r3'] if isinstance(u, tuple) and u[0] == 'stored'}
            out = 'SharedPtr*' if shapes and {(0, 'u32'), (4, 'u32')} == shapes else 'BlockPos*' if shapes == {(0, 'u32'), (4, 'u32'), (8, 'u32')} else 'void*'
            parameters.insert(0, (out, 'made')); result = 'uint32_t'
        if re.match(r'vfunc_\d+$', name) and self.deletes(a): name = 'destructor'; parameters = [('uint32_t', 'flags')]
        if a in self.extra: self.taken[cls].discard(self.extra[a][3][1])
        name = self.name(cls, name, offset, a)
        note = f'base 0x{offset:X}, slot {slot}' if offset else f'slot {slot}' if slot is not None else f'address {a:08X}'
        ident = identifier(cls)
        self.own[a] = ident, slot if not offset else None, k.functions.get(a, '')
        self.extra[a] = ident, static, offset, (result, name, parameters, first), note + (', result first' if first else '')

    def deletes(self, a):
        """the destructor that also gives the memory back when its flag says so"""
        return 'flag' in self.usage[a]['r4'] and set(self.machine.takes.get(a, ())) <= {'r3', 'r4'} and any(l == 'bl 0x82b8e638' for l in self.machine.lines[a])

    def stack_arguments(self, a):
        if not hasattr(self, 'counter'): self.counter = Translator(self.machine, self.known)
        count = self.counter.stack_count(a)
        for i in self.counter.long_on_stack.get(a, ()): self.usage[a][f's{i}'].add('wide')
        return count

    def parameter(self, register, usage, named, i, doubted=False):
        """(type, name)"""
        if register[:2] == 'fs': return 'float', f'amount{i + 1}'
        if register[0] == 'f': return 'double', 'amount' if i == 0 else f'amount{i + 1}'
        text = '' if doubted else named or next((f for u in sorted((u for u in usage if isinstance(u, tuple) and u[0] == 'passed'), key=str) for f in [self.handed(u[1], u[2])] if f), '')
        shared = re.search(r'shared_ptr<(\w+)>', text)
        pointer = re.fullmatch(r'([\w:]+) \*', text)
        cls = (shared or pointer) and (shared or pointer)[1]
        cls = STANDARD.get(cls, cls)
        if cls in (None, 'void') or cls.startswith('undefined') or cls in ('int', 'uint', 'char', 'byte', 'short', 'ushort', 'longlong', 'ulonglong', 'float', 'double', 'code', 'bool'): cls = None
        if cls and not self.pointed(usage) and not shared and not any(isinstance(u, tuple) and u[0] == 'passed' for u in usage): cls = None
        if shared and cls:
            name = NAMES.get(cls, cls[0].lower() + cls[1:])
            write_blocks.POINTED.setdefault(name, cls)
            return 'SharedPtr*', name
        if cls in ('BlockPos', 'AABB', 'WideString', 'CompoundTag', 'Level', 'Random', 'BlockState', 'Entity', 'Player', 'LivingEntity') or cls and cls in self.known.vtable and re.fullmatch(r'\w+', cls):
            name = NAMES.get(cls, cls[0].lower() + cls[1:])
            return cls + '*', 'node' if name == cls else name
        if 'wide' in usage or any(u == ('kept', 'u64') for u in usage): return 'uint64_t', 'value'
        if self.pointed(usage):
            loads = {u[1:] for u in usage if isinstance(u, tuple) and u[0] in ('loaded', 'stored')}
            if loads == {(0, 'u32'), (4, 'u32')} and 'object' not in usage: return 'SharedPtr*', 'shared'
            return 'void*', 'object' if i == 0 else f'object{i + 1}'
        return 'uint32_t', 'value' if i == 0 else f'value{i + 1}'

    def handed(self, target, i):
        """the type of what a function of the game is given as its argument number i"""
        if i == 0:
            cls = self.known.functions.get(target, '').rpartition('::')[0]
            return cls + ' *' if cls in self.known.vtable else None
        head = self.known.functions.get(target, '')
        whole = [r for r in self.machine.takes.get(target, ()) if r[0] == 'r']
        count = max((int(r[1:]) - 3 for r in whole), default=0)
        if any(r[0] == 'f' for r in self.machine.takes.get(target, ())): return None
        found = self.declared(target, count)
        return found[i - 1] if i <= len(found) else None

    def name(self, cls, name, offset, a):
        if name in KEYWORDS: name += '_'
        taken = self.taken[cls]
        if not taken:
            path = layout.locate_header(identifier(cls))
            if path: taken |= set(re.findall(r'(\w+)\([^)]*\);', open(path).read()))
            source = layout.locate_source(identifier(cls))          # and what the class's own code calls: a method of that name would hide it
            if source: taken |= set(re.findall(r'(?<![\w:.>])(\w+)(?:<[\w:*, ]+>)?\(', open(source).read()))
        if name in taken and offset: name += 'Of' + self.where_base(a)
        base, n = name, 2
        while name in taken: name = f'{base}{n}'; n += 1
        taken.add(name)
        return name

    def where_base(self, a): return identifier(self.key[a][0])

    def method(self, address): return self.extra[address][3]
    def depth(self, cls): return len(self.known.chain(self.known.real.get(cls, cls)))


class SystemNames(write_blocks.Names):
    def owner_of(self, cls, offset):
        """the class whose own fields begin before this one"""
        if self.known.is_block(cls): return super().owner_of(cls, offset)
        return identifier(super().owner_of(cls, offset))


class Target:
    __slots__ = ('target',)
    def __init__(self, target): self.target = target


def strip(e):
    while e[0] == 'u8': e = e[1]
    return e


def wide_when_handed_on(family, address, code):
    """an argument that a method only hands on to a virtual one that takes 64 bits has 64 as well: ({the method}, or nothing new)"""
    wide_arguments, found = family.known.doublewords()[0], set()
    for s in write_blocks.every(code):
        for e in write_blocks.expressions(s):
            for x in write_blocks.deep(e):
                if x[0] != 'call' or x[1].kind != 'virtual': continue
                versions = family.known.implementations(x[1].owner, x[1].slot)
                for i, value in enumerate(x[1].args[:8]):
                    if value[0] != 'arg' or value[1][0] != 'r' or (address, int(value[1][1:])) in wide_arguments: continue
                    if any((v, FIRST_ARGUMENT + i) in wide_arguments for v in versions): wide_arguments.add((address, int(value[1][1:]))); found.add(address)
    return found


FIRST_ARGUMENT = 3                           # its register


def first_pass(family):
    """goes through all of them once, for what the callers of the virtual methods give them, and again for those with a parameter whose class was wrong"""
    todo = list(family.own)
    for _ in range(4):
        before, handed = {a: set(family.known.doubted[a]) for a in todo}, set()
        for a in todo:
            try: _, _, code = family.translate(a)
            except Exception: continue
            handed.update(wide_when_handed_on(family, a, code))
        changed = {a for a in todo if family.known.doubted[a] != before[a]} | handed
        if not changed: break
        for a in list(changed):                                 # what is wrong for one version of a method is wrong for all
            for v in family.versions.get(family.key.get(a), []): family.known.doubted[v] |= family.known.doubted[a]; changed.add(v)
        todo = [a for a in family.own if a in changed]
        for a in todo: family.describe(a)


class SystemFiles(Files):
    def __init__(self, family): super().__init__(family.known); self.family = family

    def header(self, cls):
        if cls in self.index: return self.index[cls]
        k = self.known
        base = k.primary.get(k.real.get(cls, cls))
        base = identifier(base) if base and '<' not in base and not base.startswith('std::') else None
        if base and base not in self.index and base not in self.family.classes: base = None
        folder = os.path.join(layout.HEADERS, self.family.folder); os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, cls + '.h')
        include = f'#include "{os.path.relpath(self.header(base), layout.HEADERS)}"' if base else '#include "common/GameTypes.h"'
        open(path, 'w').write(f'#pragma once\n{include}\n\nclass {cls}{f" : public {base}" if base else ""} {{\npublic:\n    // test fixture: none\n}};\n')
        self.index[cls] = path
        return path

    def add(self, cls, methods, file=None):
        if not methods: return
        path = self.header(cls)
        text = open(path).read()
        used = {t[:-1] for d, _, _ in methods for t in re.findall(r'\b([A-Z]\w*\*|fui\w+\*)', d)}
        known = set(re.findall(r'^class (\w+);', text, re.M)) | {cls}
        new = sorted(used - known - {'SharedPtr'})
        if new: text = re.sub(r'((?:#include [^\n]*\n)+)', lambda m: m[1] + '\n' + ''.join(f'class {n};\n' for n in new), text, count=1)
        open(path, 'w').write(text)
        source = layout.locate_source(cls)
        if source is None:
            folder = os.path.join(layout.SRC, self.family.folder); os.makedirs(folder, exist_ok=True)
            open(os.path.join(folder, cls + '.cpp'), 'w').write(write_blocks.HEAD + f'#include "{os.path.relpath(path, layout.HEADERS)}"\n')
        super().add(cls, methods, file)


def main():
    group = sys.argv[1]
    write_blocks.Names = SystemNames
    family = System(group)
    write_blocks.METHOD_NAMES |= {m[3][1] for m in family.extra.values()} | declared_names()
    for cls in family.classes:                                 # a constant of the class's file keeps its name
        source = layout.locate_source(cls)
        for n in re.findall(r'^constexpr mcx::(?:GameCall|Function)<.*> (\w+)\{\};', open(source).read(), re.M) if source else (): write_blocks.FILE_FUNCTIONS.setdefault(cls, {})[n] = (None, set())
    hand_on(family)
    first_pass(family)
    if '--report' in sys.argv: report(family); return
    if '--write' in sys.argv:
        write_blocks.Files = lambda known: SystemFiles(family)
        write(family, sys.argv[sys.argv.index('--write') + 1:]); return
    wanted = sys.argv[3:]
    for a, (cls, slot, name) in family.own.items():
        if any(w == f'{a:08X}' or w == cls or w == name for w in wanted):
            try: d, note, text = family.write(a, cls); print(f'// {a:08X} {name}  {note}\n// {d}\n{text}\n')
            except Unsupported as e: print(f'// {a:08X} {name}: {e}\n')


def declared_names():
    """the methods the classes of work/game have already: a constant of such a name could be hidden by one"""
    out = set()
    for path in layout.header_index().values(): out |= set(re.findall(r'^\s+[\w:*&<> ]+?\s+(\w+)\([^)]*\);', open(path).read(), re.M))
    return out


if __name__ == '__main__': main()
