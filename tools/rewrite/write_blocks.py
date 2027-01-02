#!/usr/bin/env python3
"""Writes the game's block classes as C++: every method of Block and its subclasses that work/game does not have yet.

    write_blocks.py --show ADDRESS|Class|name...   prints what it would write
    write_blocks.py --report                       how many functions it can write, and why not the others
    write_blocks.py --write [Class...]             adds them to work/game

translate.py works out what the machine code does, cpp.py writes it down; here is what is known of blocks: the methods of
Block's table (block_methods.py), the classes of the objects they work with, and the names of fields, slots and globals."""
import collections, glob, os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
import asm, doublewords, layout
from block_methods import BONEMEAL, NEW_BLOCK_ENTITY, helpers, split, table
from block_methods import method as signature
from cpp import bodies, BYTES, KEYWORDS, WIDTH, Tidier, Writer, change, deep, every, expressions
from decomp import ROOT, WORK, functions
from machine import IMPORTS, Machine
from tidy_slots import load_table
from translate import RELEASE, Assign, C, Call, Eval, If, Let, Return, Store, Translator, Types, Unsupported, add, boolean, is_c, rebuild, signed, walk, wide
import translate

GAME = os.path.join(WORK, 'game')
BLOCK_SIZE, BLOCK_SLOTS = 0x8C, 144
METHODS = table()
STATE_CLASS = 'BlockStateImpl'
# the class of what a method gives back, by the method's name
RESULTS = {n: 'BlockState' for n in ('getBlockState', 'getBlockStateCached', 'getLiquidStateOrBlockState', 'getFluidState', 'setValue', 'cycle', 'getActualState', 'rotate', 'mirror', 'getStateFromData', 'defaultBlockState',
                                    'getStateForPlacement', 'getStrippedState', 'stateFromStoredId', 'getStateForEntityRender', 'any', 'withValue', 'copyProperties')}
RESULTS |= {n: 'Block' for n in ('getBlock', 'getTile', 'byId', 'getLiquidBlock', 'getLiquidBlockOrBlock')}
RESULTS |= {'getMaterial': 'Material', 'getValue': 'Boxed', 'getBlockEntity': 'BlockEntity', 'getStateDefinition': 'BlockStateDefinition', 'getMapColor': 'MaterialColor'}
FIELDS = {('Block', 0x64): 'Material', ('Block', 0x74): 'BlockState', ('Level', 0x11C): 'Random', ('Level', 0x124): 'Dimension', ('StairBlock', 0x8C): 'Block', ('StairBlock', 0x90): 'BlockState'}
TABLES = {'BlockState': 'BlockStateDefinition::BlockStateImpl', 'Level': 'Level', 'Block': 'Block', 'Material': 'Material', 'Dimension': 'Dimension', 'BlockEntity': 'BlockEntity', 'Property': 'Property', 'Boxed': 'Boxed',
          'Player': 'Player', 'Entity': 'Entity', 'LivingEntity': 'LivingEntity', 'Item': 'Item'}
POINTED = {'player': 'Player', 'wearer': 'LivingEntity', 'mob': 'Entity', 'entity': 'Entity', 'placer': 'LivingEntity', 'blockEntity': 'BlockEntity', 'source': 'Entity'}         # what a shared pointer of this name leads to


class Known(Types):
    """the class of every object the code of a block touches"""
    def __init__(self, machine):
        self.machine = machine
        self.rows = [l.rstrip('\n').split('\t') for l in open(os.path.join(WORK, 'rtti_classes.tsv'))][1:]
        self.vtable = {r[0]: int(r[2], 16) for r in self.rows if r[3] == '0'}
        self.count = {r[0]: int(r[4]) for r in self.rows if r[3] == '0'}
        self.bases = collections.defaultdict(set)
        for r in self.rows: self.bases[r[0]] |= {b.strip() for b in r[1].split(',') if b.strip()}
        self.kind_of, self.accessors = {}, {}
        for m in re.finditer(r'struct (\w+) \{ *// instance ([^\n]*)\n([^}]*)\};', open(os.path.join(layout.HEADERS, 'common', 'PropertyKinds.h')).read()):
            self.kind_of[int(re.search(r'valueType = 0x(\w+)', m[3])[1], 16)] = m[1]
            for which, a in re.findall(r'(getFrom|setOn) = 0x(\w+)', m[3]): self.accessors[int(a, 16)] = which, m[1]
        self.symbols, _ = asm.symbols()
        self.functions = {a: n for a, (n, _, _) in IMPORTS.items()} | {int(a, 16): n for n, a, _ in functions()} | {a: n for a, n in self.symbols.items() if 0x821E0000 <= a < 0x82C10000}
        self.properties, self.property_names = {}, set()
        group = None
        for line in open(os.path.join(layout.HEADERS, 'common', 'BlockProperties.h')):
            m = re.match(r'namespace (\w+) \{', line)
            if m: group = m[1]
            m = re.match(r'constexpr uint32_t (\w+) = 0x(\w+);', line)
            if m: self.properties[int(m[2], 16)] = f'properties::{group}::{m[1]}'; self.property_names.add(m[1])
        self.slots = load_table()
        self.declared = None
        self.memo, self.votes, self.sites = {}, collections.defaultdict(collections.Counter), collections.Counter()
        self.parameters, self.owner = {}, 'Block'
        self.image = machine_image()

    def word(self, a): return struct.unpack_from('>I', self.image, a - 0x82000000)[0]
    def kinds(self): return self.kind_of

    def arity(self, owner, slot):
        method = self.method_of(owner, slot) if owner and self.is_block(owner) else None
        if method: return len(method[2]) + 1
        return 0

    def implementations(self, owner, slot):
        """the functions that stand at a place of the tables of a class and those under it"""
        if not owner or owner not in self.vtable: return []
        if (owner, slot) not in self.made_by: self.made_by[owner, slot] = sorted({self.word(self.vtable[c] + 4 * slot) for c in self.family(owner) if slot < self.count[c]} - {PURE_CALL})
        return self.made_by[owner, slot]
    made_by = {}

    def family(self, cls):
        out, more = {cls}, True
        while more:
            new = {c for c in self.vtable if c not in out and self.bases[c] & out}
            out |= new; more = bool(new)
        return [c for c in out if c in self.vtable]

    def virtual(self, owner, slot, written):
        """the argument registers any version of a virtual method looks at, and those most callers give it"""
        if self.is_block(owner) and self.method_of(owner, slot):
            _, _, ps, first = self.method_of(owner, slot)
            out, floats = {'r3'}, 0
            for i, (kind, _) in enumerate(([ps[0], ('', 'this')] + ps[1:]) if first else [('', 'this')] + ps):
                if kind == 'double': floats += 1; out.add(f'f{floats}')
                elif i < 8: out.add(f'r{i + 3}')
            return out
        declared = self.signature(owner, slot)
        if declared and len(declared) > 1: return set(declared)          # one without parameters may be only a name someone gave the slot
        votes = self.votes[owner, slot]
        self.sites[owner, slot] += 1
        for r in written: votes[r] += 1
        known = self.versions(owner, slot)
        given = {r for r in votes if votes[r] * 2 > self.sites[owner, slot]}
        return (known or set()) | given if self.sites[owner, slot] > 2 or known is not None else written

    def signature(self, owner, slot):
        """the registers of a virtual method some header of work/game declares"""
        if self.declared is None:
            self.declared = {}
            for path in glob.glob(os.path.join(layout.HEADERS, '**', '*.h'), recursive=True):
                for m in re.finditer(r'^class\s+(\w+)\s*(?::\s*public\s+(\w+))?\s*\{(.*?)^\};', open(path).read(), re.M | re.S):
                    names = {n: i for i, n in self.slots.get(m[1], {}).items()}
                    for r in re.finditer(r'^\s*([\w:*&<> ]+?)\s+(\w+)\(([^)]*)\)\s*;(?:[ \t]*//[ \t]*(.*))?', m[3], re.M):
                        note = r[4] or ''
                        if r[1].startswith('static') or note.startswith('new') or 'base ' in note or 'address ' in note: continue
                        n = re.search(r'\bslot (\d+)', note)
                        n = int(n[1]) if n else names.get(r[2])
                        if n is None: continue
                        kinds = [p.strip().rsplit(' ', 1)[0] for p in r[3].split(',') if p.strip()]
                        kinds = ['out', 'this'] + kinds[1:] if 'result first' in note else ['this'] + kinds
                        out, floats = set(), 0
                        for i, k in enumerate(kinds):
                            if k in ('double', 'float'): floats += 1; out.add(f'f{floats}')
                            elif i < 8: out.add(f'r{i + 3}')
                        self.declared[m[1], n] = out
        groups = {'BlockState': (STATE_CLASS,), 'Level': ('Level', 'Region'), 'Player': ('Player', 'LivingEntity', 'Entity'), 'LivingEntity': ('LivingEntity', 'Entity')}.get(owner, (owner,))
        return next((self.declared[g, slot] for g in groups if (g, slot) in self.declared), None)

    def versions(self, owner, slot):
        if owner == 'BlockEntity' and slot > 29: return None
        cls = TABLES.get(owner)
        if cls is None or cls not in self.vtable: return None
        if (cls, slot) not in self.memo:
            takes = set()
            for c in self.family(cls):
                if self.count[c] > slot: takes |= self.machine.takes.get(self.word(self.vtable[c] + 4 * slot), set())
            self.memo[cls, slot] = takes
        return self.memo[cls, slot]

    def object(self, e):
        k = e[0]
        if k == 'arg':
            if e[1] in self.parameters:
                kind, name = self.parameters[e[1]]
                return kind.rstrip('*') if kind.endswith('*') else {'state': 'BlockState', 'level': 'Level'}.get(name)
            return None
        if k == 'call': return self.returned(e[1])
        if k == 'var':
            v = e[1]
            if v.init is not None: return self.object(v.init)
            if hasattr(v, 'arms'): return self.object(v.arms[0].value) or self.object(v.arms[1].value)
            return None
        if k == 'sel': return self.object(e[2]) or self.object(e[3])
        if k == 'ld' and e[1] == 'u32':
            a = e[2]
            if a[0] == 'c':
                if a[1] in self.properties: return 'Property'
                name = self.symbols.get(a[1], '')
                return 'Block' if name.startswith('Blocks::') else 'Item' if name.startswith('Items::') else 'Material' if name.startswith('Material::') else None
            if a[0] == 'add' and a[2][0] == 'c':
                cls = self.object(a[1])
                if cls and self.is_block(cls): return FIELDS.get((cls, a[2][1])) or FIELDS.get(('Block', a[2][1]))
                return FIELDS.get((cls, a[2][1]))
            if a[0] == 'arg' and a[1] in self.parameters and self.parameters[a[1]][0] == 'SharedPtr*': return POINTED.get(self.parameters[a[1]][1])
        return None

    def method_of(self, cls, slot):
        """(result, name, parameters, result first) of a block's virtual method, or None"""
        if slot in METHODS: return METHODS[slot]
        if not self.is_block(cls): return None
        return next((METHODS[c, slot] for c in self.up(cls) if (c, slot) in METHODS), None)

    def is_block(self, cls):
        return cls == 'Block' or any(self.is_block(b) for b in self.bases.get(cls, ()) if b != cls)

    def up(self, cls):
        """a block class and those above it, up to Block"""
        out = [cls]
        while out[-1] != 'Block': out.append(next(b for b in sorted(self.bases[out[-1]]) if self.is_block(b)))
        return out

    def returned(self, call):
        if call.kind == 'virtual': name = self.slot_name(call)[1]
        elif call.kind == 'direct': name = self.functions.get(call.target, '').split('::')[-1].split('<')[0]
        elif call.kind == 'set' or call.kind == 'direct' and self.accessors.get(call.target, ('',))[0] == 'setOn': return 'BlockState'
        else: return None
        return RESULTS.get(name)

    def truthful(self, address, depth=0):
        """does every way through a function give 0 or 1?"""
        if address in TRUTHFUL: return TRUTHFUL[address]
        if depth > 6 or address not in self.machine.lines: return False
        TRUTHFUL[address] = False
        known = self
        class Plain(Types):
            def certain(self, call): return call.kind == 'direct' and known.truthful(call.target, depth + 1)
        def fine(v):
            while v[0] in ('u8', 'var') and (v[0] == 'u8' or v[1].init): v = v[1] if v[0] == 'u8' else v[1].init
            if v[0] == 'sel': return fine(v[2]) and fine(v[3])
            if v[0] == 'call': return v[1].kind == 'direct' and v[1].result == 'r3' and known.truthful(v[1].target, depth + 1)
            return boolean(v)
        try:
            values = [s.value for s in every(Translator(self.machine, Plain()).translate(address, 'r3')) if isinstance(s, Return)]
            TRUTHFUL[address] = bool(values) and all(v is not None and fine(v) for v in values)
        except (Unsupported, RecursionError, KeyError, IndexError): pass
        return TRUTHFUL[address]

    def doublewords(self):
        """what the callers show of arguments and results that fill 64 bits: ({(function, register)}, {function})"""
        if not hasattr(self, 'surveyed'): self.surveyed = doublewords.survey(self.machine)
        return self.surveyed

    def long_function(self, address, depth=0):
        """does a function give a number of 64 bits?"""
        if address in LONG: return LONG[address]
        if address in self.doublewords()[1]: LONG[address] = True; return True
        LONG[address] = False
        lines = self.machine.lines.get(address, ())
        last = [l for l in lines if l.startswith('b 0x') and l[2:] != f'0x{address:08x}' and int(l[4:], 16) in self.machine.lines]
        if depth > 4 or 'r3' not in self.machine.gives.get(address, ()) and not any(l.startswith('ld r3,') and '(r1)' not in l for l in lines) or not (last or any(l.startswith(('ld r3,', 'ldx r3', 'mulld r3', 'divd r3', 'rldi', 'add r3', 'subf r3', 'sradi r3', 'or r3', 'mr r3')) for l in lines)): return False
        if not last and not any(re.match(r'(ld |ldx|mulld|divd|rldi|sradi|mulhd)', l) and not re.match(r'ld r(1[4-9]|2\d|3[01]),-?\d+\(r1\)', l) for l in lines): return False
        known = self
        class Plain(Types):
            def long(self, call): return call.kind == 'direct' and known.long_function(call.target, depth + 1)
        try:
            values = [s.value for s in every(Translator(self.machine, Plain()).translate(address, 'r3')) if isinstance(s, Return)]
            real = [v for v in values if v is not None and v[0] != 'c']
            LONG[address] = bool(real) and all(wide(v) for v in real)
        except (Unsupported, RecursionError, KeyError, IndexError): pass
        return LONG[address]

    def long(self, call):
        if call.kind == 'direct': return self.long_function(call.target)
        if not call.owner or call.owner not in self.vtable: return False
        if (call.owner, call.slot) not in ALL_LONG:
            line = self.chain if hasattr(self, 'chain') else lambda c: self.up(c) if self.is_block(c) else [c]
            versions = {self.word(self.vtable[c] + 4 * call.slot) for c in self.vtable if self.count.get(c, 0) > call.slot and call.owner in line(c)}
            ALL_LONG[call.owner, call.slot] = any(self.long_function(v) for v in versions)
        return ALL_LONG[call.owner, call.slot]

    def always_truthful(self, owner, slot):
        """the same for all versions of a virtual method"""
        if (owner, slot) not in ALL_TRUTHFUL:
            line = self.chain if hasattr(self, 'chain') else lambda c: self.up(c) if self.is_block(c) else [c]
            versions = {self.word(self.vtable[c] + 4 * slot) for c in self.vtable if self.count.get(c, 0) > slot and owner in line(c)}
            versions = {v for v in versions if v in self.machine.lines and v != PURE_CALL}          # an interface has no version of its own: nothing is known
            ALL_TRUTHFUL[owner, slot] = bool(versions) and all(self.truthful(v) for v in versions)
        return ALL_TRUTHFUL[owner, slot]

    def certain(self, call):
        if call.kind == 'get': return call.target == 'Bool'
        if call.kind == 'direct':
            if self.accessors.get(call.target) == ('getFrom', 'Bool'): return True
            name = self.functions.get(call.target, '').split('::')[-1]
            if self.truthful(call.target): return True
        elif call.kind == 'virtual':
            name = self.slot_name(call)[1]
            if call.owner and self.always_truthful(call.owner, call.slot): return True
        else: return False
        return bool(re.match(r'(is|has|can|should|may|will|equals|contains|matches)([A-Z_]|$)', name))

    def slot_name(self, call):
        """(group, name) of a virtual method"""
        owner, slot = call.owner, call.slot
        if owner and self.is_block(owner):
            if slot in METHODS: return 'Block', METHODS[slot][1]
            chain = self.up(owner)
            for c in chain:
                if (c, slot) in METHODS: return c, METHODS[c, slot][1]
            first = [c for c in chain if self.count.get(c, 0) > slot]
            for c in reversed(first):
                if slot in self.slots.get(c, {}): return c, self.slots[c][slot]
            return (first[-1] if first else owner), f'slot{slot}'
        groups = {'BlockState': (STATE_CLASS,), 'Level': ('LevelSource', 'Level') if slot < 34 else ('Level',), 'Player': ('Player', 'LivingEntity', 'Entity'), 'LivingEntity': ('LivingEntity', 'Entity')}.get(owner, (owner,))
        for g in groups:
            if slot in self.slots.get(g, {}): return g, self.slots[g][slot]
        return (groups[0], f'slot{slot}') if owner else ('unnamed', f'slot{slot}')


def machine_image(): return open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()


class Region:
    def __init__(self, start, size): self.start, self.size, self.kind, self.name = start, size, None, None


SHAPES = {'SharedPtr': (8, {0: ('object', 'u32'), 4: ('refcount', 'u32')}),
          'BlockPlace': (12, {0: ('x', 'u32'), 4: ('y', 'u32'), 8: ('z', 'u32')}),
          'WideString': (24, {0: ('inlineCharacters[0]', 'u16'), 16: ('size', 'u32'), 20: ('capacity', 'u32')}),
          'Bounds': (48, {0: ('minX', 'f64'), 8: ('minY', 'f64'), 16: ('minZ', 'f64'), 24: ('maxX', 'f64'), 32: ('maxY', 'f64'), 40: ('maxZ', 'f64')})}
STAND = {'SharedPtr*': 'SharedPtr', 'BlockPos*': 'BlockPlace', 'WideString*': 'WideString', 'AABB*': 'Bounds'}


SHARE = 0x824F2308                      # shared pointer from an object and its count
INSERT_RANGE = 0x82494E28               # into a vector: the list from one address up to another
HOME = 0x60                             # above a function's frame its caller left room for eight arguments


class Frame:
    before = None
    """the objects a function keeps in its stack frame, for others to fill in or read"""
    def __init__(self, names, writer, statements, escaped, frame, steps):
        self.declarations, self.regions, self.steps = [], [], steps
        used, sizes, hints = set(), collections.defaultdict(set), {}
        for s in every(statements):
            for e in expressions(s):
                for x in deep(e):
                    if x[0] == 'sp': used.add(x[1])
                    if x[0] == 'ld':
                        base, off = names.split(x[2])
                        if base[0] == 'sp': sizes[base[1]].add(x[1])
            if isinstance(s, Store) and s.address[0] == 'sp': sizes[s.address[1]].add(s.size)
        used = {steps.get(o, o) for o in used | set(sizes)}
        calls = [s.call for s in every(statements) if isinstance(s, Eval)] + [x[1] for s in every(statements) for e in expressions(s) for x in deep(e) if x[0] == 'call']
        ends = {c.args[3][1] for c in calls if c.kind == 'direct' and c.target == INSERT_RANGE and len(c.args) > 3 and c.args[2][0] == c.args[3][0] == 'sp'}
        escaped = {o for o in escaped if o not in ends}          # where a list ends is not something else that begins
        starts = sorted({o for o in escaped if any(o <= u for u in used)})
        starts = [o for i, o in enumerate(starts) if any(o <= u < (starts[i + 1] if i + 1 < len(starts) else 1 << 30) for u in used)]
        if used and starts and starts[0] - 8 <= min(used) < starts[0]: self.before = starts[0]          # an address just before a list, to step through it from
        elif used and (not starts or min(used) < starts[0]): raise Unsupported('a place of the frame without an address')
        if any(o >= frame + HOME or o < 0 for o in used): raise Unsupported('an address outside the frame')
        def hint(o, kind): hints.setdefault(o, kind)
        for s in every(statements):
            calls = [s.call] if isinstance(s, Eval) else []
            calls += [x[1] for e in expressions(s) for x in deep(e) if x[0] == 'call' and x[1].inline]
            for c in calls:
                if c.kind in ('text', 'free', 'empty') and c.args[0][0] == 'sp': hint(c.args[0][1], 'WideString')
                if c.kind == 'share': hint(c.args[0][1], 'SharedPtr')
                if c.kind == 'step': hint(c.args[0][1], 'BlockPlace')
                if c.kind == 'direct' and c.target == RELEASE and c.args[0][0] == 'ld' and c.args[0][2][0] == 'sp': hint(c.args[0][2][1] - 4, 'SharedPtr')
                if c.kind in ('virtual', 'direct'):
                    for i, a in enumerate(c.args):
                        if a[0] == 'sp':
                            kind = names.parameter_kind(c, i)
                            if kind in STAND: hint(a[1], STAND[kind])
        for i, o in enumerate(starts):
            end = min([starts[i + 1]] if i + 1 < len(starts) else [frame - 8]) if o < frame else o + 4
            if o >= frame:                                          # arguments put where the caller left room for them: all of them, one after the other
                own = [u + max(int(re.sub(r'\D', '', s)) // 8 for s in sizes[u]) for u in list(sizes) if u >= o and sizes[u] and (i + 1 == len(starts) or u < starts[i + 1])]
                end = max([end] + own)
            r = Region(o, max(end - o, 8))
            inside = {u - o: sizes[u] for u in used if o <= u < o + r.size}
            r.kind = hints.get(o)
            if r.kind is None and set(inside) >= {0, 4, 8} and all(inside[k] <= {'u32'} for k in (0, 4, 8)) and max(inside) == 8: r.kind = 'BlockPlace'
            if r.kind is None and any('f64' in v for v in inside.values()) and set(inside) <= set(range(0, 48, 8)) and r.size >= 48: r.kind = 'Bounds'
            if r.kind and (r.size < SHAPES[r.kind][0] or max(inside, default=0) >= SHAPES[r.kind][0]): r.kind = None
            if r.kind:
                fields = SHAPES[r.kind][1]
                if any(k not in fields or v - {fields[k][1]} for k, v in inside.items() if v): r.kind = None
            label = {'SharedPtr': 'shared', 'BlockPlace': 'place', 'WideString': 'string', 'Bounds': 'box', None: 'buffer'}[r.kind]
            r.name = writer.unique(label)
            r.size = SHAPES[r.kind][0] if r.kind else r.size
            self.declarations.append(f'OnStack<{r.kind}> {r.name};' if r.kind else f'OnStack<char[{r.size}]> {r.name};')
            self.regions.append(r)

    def find(self, o):
        if o in self.steps:
            r, inside = self.find(self.steps[o])
            return r, inside + o - self.steps[o]
        for r in reversed(self.regions):
            if r.start <= o: return r, o - r.start
        if self.before is not None: return self.regions[0], o - self.regions[0].start
        raise Unsupported('a place of the frame that belongs to nothing')

    def address(self, o, writer):
        r, inside = self.find(o)
        return f'{r.name}.address()' + (f' - {-inside}' if inside < 0 else f' + {inside}' if inside else '')

    def field(self, o, size):
        r, inside = self.find(o)
        if r.kind and inside in SHAPES[r.kind][1] and SHAPES[r.kind][1][inside][1] == size: return f'{r.name}->{SHAPES[r.kind][1][inside][0]}'
        return None


class RawFrame(Frame):
    """the whole frame as one piece of memory"""
    def __init__(self, names, writer, statements, escaped, frame, steps):
        r = Region(escaped[0], frame - escaped[0] + HOME + 8 * 24)          # with the room for the arguments the caller put on the stack
        r.name = writer.unique('frame')
        self.declarations, self.regions, self.steps = [f'OnStack<char[{r.size}]> {r.name};'], [r], {}


class Names:
    def __init__(self, known, translator): self.known, self.translator = known, translator
    def stable(self, load): return self.translator.stable(load)

    def split(self, address):
        if address[0] == 'add' and address[2][0] == 'c': return address[1], address[2][1]
        return address, 0

    def frame(self, writer, statements):
        self.constants = {}
        return (RawFrame if self.translator.raw else Frame)(self, writer, statements, self.translator.escaped, self.translator.f.frame, self.translator.steps)

    def parameter_kind(self, call, i):
        if call.kind == 'virtual' and call.owner and self.known.is_block(call.owner) and self.known.method_of(call.owner, call.slot):
            _, _, ps, first = self.known.method_of(call.owner, call.slot)
            full = [ps[0], ('Block*', 'this')] + ps[1:] if first else [('Block*', 'this')] + ps
            return full[i][0] if i < len(full) else None
        if call.kind == 'virtual' and call.owner == 'Level' and i == 1 and call.slot in (1, 3, 8, 17, 20, 21, 22, 28, 30, 31, 32, 33, 43, 48, 49, 50): return 'BlockPos*'
        if call.kind == 'direct' and (call.target, i) in PARAMETER_KINDS: return PARAMETER_KINDS[call.target, i]
        return None

    # ---- idioms of the game's own library
    def idioms(self, body):
        for s in body:
            for b in bodies(s): self.idioms(b)
        i = 0
        while i < len(body):
            if self.free_text(body, i) or self.neighbour(body, i) or self.share(body, i) or self.last_release(body, i): i = max(0, i - 1); continue
            i += 1
        for i in range(len(body) - 1, -1, -1): self.empty_text(body, i)
        for s in body:
            for b in bodies(s):
                for i in range(len(b) - 1, -1, -1): self.empty_text(b, i)

    def share(self, body, i):
        """a new shared pointer to what another holds: two empty words, then the game's own function that fills them"""
        s = body[i]
        if not isinstance(s, Eval) or s.call.kind != 'direct' or s.call.target != SHARE or len(s.call.args) != 4 or s.call.args[3] != C(0) or s.call.args[0][0] != 'sp': return False
        place, found = s.call.args[0], {}
        for k in range(i - 1, -1, -1):
            x = body[k]
            if isinstance(x, Store) and x.address in (place, add(place, C(4))) and x.address not in found:
                if x.size != 'u32' or x.value != C(0): return False
                found[x.address] = k
                if len(found) == 2: break
                continue
            inside = [y for e in expressions(x) for y in deep(e)]
            if not isinstance(x, (Let, Store)) or any(y[0] == 'call' or y in (place, add(place, C(4))) for y in inside): return False
            if isinstance(x, Store) and x.address[0] != 'sp': return False
        if len(found) != 2: return False
        s.call.kind, s.call.args = 'share', s.call.args[:3]
        for k in sorted(found.values(), reverse=True): del body[k]
        return True

    def last_release(self, body, i):
        """`if (!count) return x; release(count); return x;` gives the pointer back and returns either way"""
        s = body[i]
        if not isinstance(s, If) or s.other or len(s.then) != 1 or not isinstance(s.then[0], Return) or s.condition[0] != 'cmp' or s.condition[1] != '==' or not is_c(s.condition[4], 0): return False
        rest, kept, count = body[i + 1:], None, s.condition[3]
        while rest and isinstance(rest[0], Let) and rest[0].value is not None:
            if rest[0].value == s.condition[3]: count = ('var', rest[0].var)
            elif kept is None: kept = rest[0]
            else: return False
            rest = rest[1:]
        if len(rest) == 1 and s.then[0].value is None: rest = rest + [Return(None)]
        if len(rest) != 2 or not isinstance(rest[0], Eval) or not isinstance(rest[1], Return): return False
        c, value = rest[0].call, rest[1].value
        if c.kind != 'direct' or c.target != RELEASE or c.args[0] not in (count, s.condition[3]) or count != s.condition[3] and value is not None and count in walk(value): return False
        if kept: same = value == ('var', kept.var) and s.then[0].value == kept.value and not any(y[0] == 'call' for y in deep(kept.value))
        else: same = value == s.then[0].value
        if not same: return False
        c.args = [s.condition[3]]
        s.condition, s.then = ('cmp', '!=') + tuple(s.condition[2:]), [rest[0]]
        body[i:] = ([kept] if kept else []) + [s, rest[1]]
        return True

    def empty_text(self, body, i):
        """a std::wstring made without characters"""
        three = body[i:i + 3]
        if len(three) < 3 or not all(isinstance(s, Store) for s in three) or not (three[0].size == 'u32' and three[0].value == C(7)): return
        base, offset = self.split(three[0].address)
        text = add(base, C(offset - 20)) if base[0] != 'sp' else ('sp', base[1] - 20)
        if {(s.address, s.size, s.value) for s in three[1:]} != {(add(text, C(16)), 'u32', C(0)), (text, 'u16', C(0))}: return
        body[i:i + 3] = [Eval(Call('empty', None, [text]))]

    def free_text(self, body, i):
        """the end of a std::wstring: its characters are given back when they did not fit inside it"""
        s, rest = body[i], body[i + 1:]
        if not isinstance(s, If) or s.other or s.condition[0] != 'cmp' or s.condition[2] != 'u' or not is_c(s.condition[4], 8): return False
        def deletes(x):
            if not isinstance(x, Eval) or x.call.kind != 'direct' or x.call.target != translate.DELETE or len(x.call.args) != 1: return None
            a = x.call.args[0]
            if a[0] == 'var' and a[1].init: a = a[1].init
            return a[2] if a[0] == 'ld' and a[1] == 'u32' else None
        kept = [x for x in s.then if isinstance(x, Let)]
        if s.condition[1] == '>=' and kept and len(kept) == len(s.then) - 1 and all(x.value is not None and all(y[0] != 'ld' or self.split(y[2])[0][0] in ('sp', 'arg', 'c') for y in walk(x.value)) for x in kept) and deletes(s.then[-1]):
            body[i:i] = kept; del s.then[:-1]; return True          # what it keeps for later can be kept before it just as well
        if s.condition[1] == '>=' and len(s.then) == 1: text = deletes(s.then[0])
        elif s.condition[1] == '<' and len(s.then) == 1 and isinstance(s.then[0], Return) and rest and (len(rest) == 1 and s.then[0].value is None or len(rest) == 2 and isinstance(rest[1], Return) and rest[1].value == s.then[0].value): text = deletes(rest[0])
        else: return False
        room = s.condition[3]
        if room[0] == 'var' and room[1].init: room = room[1].init
        if text is None or room != ('ld', 'u32', add(text, C(20))): return False
        end = i + 1
        if s.condition[1] == '<': end += 1
        wanted = {add(text, C(20)): C(7), add(text, C(16)): C(0), text: C(0)}
        while end < len(body) and isinstance(body[end], Store) and wanted.get(body[end].address) == body[end].value: del wanted[body[end].address]; end += 1
        reset = end - i - 1 - (s.condition[1] == '<')
        if text[0] != 'sp' and reset and s.condition[1] == '<': return False
        if text[0] != 'sp' and wanted: end = i + 1               # not all of it is emptied: that stays as it is
        body[i:end] = [Eval(Call('free', None, [text]))] + ([Eval(Call('empty', None, [text]))] if text[0] != 'sp' and reset and not wanted else [])
        return True

    STEPS = {0: 0x3C, 4: 0x40, 8: 0x44}
    def neighbour(self, body, i):
        """the place next to a place, in a direction"""
        three = body[i:i + 3]
        if len(three) < 3 or not all(isinstance(s, Store) and s.size == 'u32' and s.address[0] == 'sp' for s in three): return False
        start = min(s.address[1] for s in three)
        if sorted(s.address[1] - start for s in three) != [0, 4, 8]: return False
        found = set()
        for s in three:
            k = s.address[1] - start
            if s.value[0] != 'add': return False
            hit = None
            for a, b in ((s.value[1], s.value[2]), (s.value[2], s.value[1])):
                times = C(1)
                if b[0] == 'mul': b, times = b[1], b[2]
                a, b = [x[1].init if x[0] == 'var' and x[1].init else x for x in (a, b)]
                if a[0] == 'ld' == b[0] and a[1] == b[1] == 'u32' and b[2][0] == 'add' and b[2][2] == C(self.STEPS[k]):
                    base, offset = self.split(a[2])
                    if offset == k: hit = (base, b[2][1], times)
            if not hit: return False
            found.add(hit)
        if len(found) != 1: return False
        base, direction, times = found.pop()
        body[i:i + 3] = [Eval(Call('step', None, [('sp', start), base, direction, times]))]
        return True

    # ---- objects
    def argument(self, e, writer):
        """an argument as a number"""
        if e[1] == 'r13': return 'threadArea()'
        if e[1] not in writer.parameters: raise Unsupported(f'uses {e[1]}, which is not a parameter')
        kind, name = writer.parameters[e[1]]
        return f'mcx::toAddress({name})' if kind.endswith('*') else name

    def operand(self, e, writer):
        """what a call is given: pointers as they are"""
        if e[0] == 'arg' and e[1] in writer.parameters: return writer.parameters[e[1]][1]
        if e[0] == 'c' and 0x82000000 <= e[1] < 0x82E00000: return f'0x{e[1]:08X}'
        return writer.text(e)

    def owner_of(self, cls, offset):
        """the class in whose part of the object a field lies"""
        if self.known.is_block(cls): return 'Block' if offset < BLOCK_SIZE else cls
        return {'BlockState': STATE_CLASS}.get(cls, cls)

    def field_name(self, address, size, writer):
        base, offset = self.split(address)
        if base[0] == 'sp': return {4: 'count'}.get(offset, 'value')
        if base[0] == 'c':
            a = add(base, C(offset))[1]
            name = self.known.properties.get(a) or self.known.symbols.get(a, '')
            return re.sub(r'\W', '', name.split('::')[-1]) or 'value'
        shape = self.shape(base, offset, size, writer)
        if shape: return shape.split('.')[-1].split('->')[-1]
        cls = self.known.object(base)
        if cls:
            hit = FIELD_NAMES().get((self.owner_of(cls, offset), offset))
            if hit: return hit
        return 'value'

    def shape(self, base, offset, size, writer):
        """a field of a parameter whose type says what it is"""
        if base[0] == 'arg' and base[1] in writer.parameters:
            kind, name = writer.parameters[base[1]]
            if kind in STAND:
                fields = SHAPES[STAND[kind]][1]
                if offset in fields and fields[offset][1] == size:
                    return f'{name}->{fields[offset][0]}' if kind in ('SharedPtr*', 'WideString*') else f'{STAND[kind]}::of({name}).{fields[offset][0]}'
        return None

    def place(self, address, size, writer):
        """`object, offset` for member<> and setMember<>"""
        base, offset = self.split(address)
        if base[0] == 'c': return f'0x{add(base, C(offset))[1]:08X}'
        if base[0] == 'sp': raise Unsupported('a place of the frame')
        if signed(offset) < 0 or offset > 0x4000: return writer.text(address)
        cls = self.known.object(base)
        text = self.operand(base, writer)
        if cls and cls not in ('SharedPtr', 'BlockPos', 'AABB', 'WideString', 'Vec3', 'uint32_t'):
            return f'{text}, field::{self.owner_of(cls, offset)}::unknown_0x{offset:X}'
        return f'{text}, field::unclassified::offset_0x{offset:X}' if offset else text

    def load(self, e, writer):
        _, size, address = e
        if address[0] == 'sp':
            field = writer.regions.field(address[1], size)
            if field: return field if size != 'f64' else f'double({field})'
            r, inside = writer.regions.find(address[1])
            return f'member<{WIDTH[size]}>({r.name}.address(){f", {inside}" if inside else ""})'
        base, offset = self.split(address)
        if base[0] == 'c':
            a = add(base, C(offset))[1]
            where = self.known.properties.get(a, f'0x{a:08X}')
            return f'wordAt({where})' if size == 'u32' else f'member<{WIDTH[size]}>({where})'
        shape = self.shape(base, offset, size, writer)
        if shape: return f'double({shape})' if size == 'f64' else shape
        text = f'member<{WIDTH[size] if size != "s16" else "int16_t"}>({self.place(address, size, writer)})'
        return f'uint32_t({text})' if size == 's16' else text

    def store(self, s, writer):
        value = writer.text(s.value)
        if s.address[0] == 'sp':
            field = writer.regions.field(s.address[1], s.size)
            if field: return f'{field} = {value}'
            r, inside = writer.regions.find(s.address[1])
            return f'setMember<{WIDTH[s.size]}>({r.name}.address(), {inside}, {value})'
        base, offset = self.split(s.address)
        shape = self.shape(base, offset, s.size, writer)
        if shape: return f'{shape} = {value}'
        place = self.place(s.address, s.size, writer)
        if not re.search(r', field::\w+::\w+$', place): place += ', 0'
        return f'setMember<{WIDTH[s.size]}>({place}, {value})'

    # ---- calls
    def returned(self, call):
        if call.kind in ('get', 'set'): return 'bool' if call.boolean else 'uint32_t'
        if call.result == 'f1': return 'double'
        if wide(('call', call)): return 'uint64_t'
        return 'bool' if call.boolean else 'uint32_t'

    def result(self, call, writer):
        accessor = self.known.accessors.get(call.target, ('',))[0] if call.kind == 'direct' else ''
        if accessor == 'setOn': return 'changed'
        if (call.kind == 'get' or accessor) and len(call.args) > 1:
            p = call.args[1]
            if p[0] == 'ld' and p[2][0] == 'c' and p[2][1] in self.known.properties: return self.known.properties[p[2][1]].split('::')[-1]
            return 'value'
        if call.kind == 'set': return 'changed'
        if call.kind == 'virtual': name = self.known.slot_name(call)[1]
        elif call.kind == 'direct': name = self.known.functions.get(call.target, 'result').split('::')[-1].split('<')[0]
        elif call.kind == 'atomic': return 'count'
        elif call.kind == 'pointer': return 'result'
        else: return 'text'
        if re.match(r'(slot\d|vfunc|FUN_|Function_|thunk)', name) or name.startswith('~'): return {'BlockState': 'state', 'Block': 'block'}.get(self.known.returned(call), 'result')
        name = {'get3DDataValue': 'dataValue', 'operator_new': 'memory', 'allocate': 'memory'}.get(name, name)
        m = re.match(r'(get|make|create)([A-Z]\w*)', name)
        name = m[2] if m else name
        return name[0].lower() + name[1:]

    def function(self, call, writer):
        """the name of the constant that stands for a function of the game"""
        a = call.target
        full = self.known.functions.get(a, f'function_{a:08X}')
        parts = re.sub(r'<.*>', '', full).split('::')
        name = parts[-1].lstrip('~')
        if len(parts) > 1 and parts[-1] == parts[-2]: name = f'construct{parts[-1]}'
        elif parts[-1].startswith('~'): name = f'destroy{name}'
        name = RENAMED.get(name) or re.sub(r'\W', '_', name)
        if re.match(r'(FUN|Function|thunk)_', name): name = f'function_{a:08X}'
        ret = self.returned(call) if self.is_used(call, writer) else 'void'
        for n in (name, f'{parts[-2] if len(parts) > 1 else "game"}_{name}', f'{name}_{a:08X}'):
            if n in KEYWORDS: n += '_'
            have = FILE_FUNCTIONS.get(writer.file, {}).get(n)
            mark = {'bool': AS_BOOL, 'uint32_t': AS_NUMBER, 'double': AS_AMOUNT}.get(ret, '')
            if n in RESERVED or n in METHOD_NAMES or n in self.known.property_names: continue
            if have is None: FILE_FUNCTIONS.setdefault(writer.file, {})[n] = (a, {ret}); return n + mark
            if have[0] == a: have[1].add(ret); return n + mark
        raise Unsupported('a function without a name')

    def is_used(self, call, writer): return call.inline or writer.calls[id(call)] > 0

    def call(self, call, writer):
        args = [self.operand(a, writer) for a in call.args]
        if call.kind == 'atomic': args = [writer.text(a) for a in call.args]
        if call.kind == 'atomic': return {'add': 'addAtomically', 'swap': 'swapAtomically', 'compare': 'replaceAtomically', 'compare64': 'replaceLongAtomically'}[call.target] + f'({", ".join(args)})'
        if call.kind == 'pointer': return f'callAt<{self.returned(call) if self.is_used(call, writer) else "void"}>({", ".join(args)})'
        if call.kind == 'text': return f'nameText({", ".join(args)})'
        if call.kind == 'empty': return f'emptyText({args[0]})'
        if call.kind == 'share':
            a, b = call.args[1:]
            if a[0] == 'ld' == b[0] and a[1] == b[1] == 'u32' and b[2] == add(a[2], C(4)):
                source = a[2]
                if source[0] == 'arg' and writer.parameters.get(source[1], ('',))[0] == 'SharedPtr*': return f'shareInto({args[0]}, {writer.parameters[source[1]][1]})'
            return f'shareInto({", ".join(args)})'
        if call.kind == 'free': return f'freeText({args[0]})'
        if call.kind == 'step': return f'{writer.regions.find(call.args[0][1])[0].name}->move({args[1]}, {args[2]}{"" if is_c(call.args[3], 1) else ", " + args[3]})'
        if call.kind == 'direct' and call.target in self.known.accessors:
            args[1:] = [writer.text(a) for a in call.args[1:]]
            which, kind = self.known.accessors[call.target]
            if len(args) == (2 if which == 'getFrom' else 3): 
                m = re.fullmatch(r'wordAt\(((?:[\w:]|0x)+)\)', args[1])
                if m: args[1] = m[1]
                if which == 'getFrom' and kind == 'Bool' and call.boolean: return f'isSet{"" if m else "Property"}({", ".join(args)})'
                return f'{"valueOf" if which == "getFrom" else "withValue"}{"" if m else "Property"}<property::{kind}>({", ".join(args)})'
        if call.kind in ('get', 'set'):
            p = call.args[1]
            args[0], args[2:] = self.operand(call.args[0], writer), [writer.text(a) for a in call.args[2:]]
            if call.kind == 'get' and call.target == 'Bool' and call.boolean: return f'stateIs({", ".join(args)})'
            return f'{"stateValue" if call.kind == "get" else "stateWith"}<property::{call.target}>({", ".join(args)})'
        used = self.is_used(call, writer)
        ret = self.returned(call) if used else 'void'
        if call.kind == 'direct':
            if call.target == RELEASE and not used: return f'releaseReference({args[0]})'
            return f'{self.function(call, writer)}({", ".join(args)})'
        group, name = self.known.slot_name(call)
        if hasattr(call, 'chosen'): return f'mcx::vcall<{ret}>({", ".join(args)})'
        slot = f'slot::{group}::{name}' if not name.startswith('slot') else f'slot::{group}::slot{call.slot}'
        SLOTS_USED.add((group, name, call.slot))
        if call.first: return f'mcx::vcallResultFirst<{ret}>({args[1]}, {slot}, {", ".join([args[0]] + args[2:])})'
        return f'mcx::vcall<{ret}>({", ".join([args[0], slot] + args[1:])})'

    def slot(self, owner, slot):
        call = Call('virtual', None, [], slot, owner)
        group, name = self.known.slot_name(call)
        SLOTS_USED.add((group, name, slot))
        return f'slot::{group}::{name}' if not name.startswith('slot') else f'slot::{group}::slot{slot}'

    def conditional(self, s, writer):
        """giving back a shared pointer: `if (count) release(count)`"""
        if s.other or len(s.then) != 1 or not isinstance(s.then[0], Eval): return None
        c, test = s.then[0].call, s.condition
        if c.kind != 'direct' or c.target != RELEASE or writer.calls[id(c)] or test[0] != 'cmp' or test[1] != '!=' or not is_c(test[4], 0) or c.args[0] != test[3]: return None
        x = test[3]
        if x[0] == 'ld':
            base, offset = self.split(x[2])
            if base[0] == 'arg' and offset == 4 and writer.parameters.get(base[1], ('',))[0] == 'SharedPtr*': return f'{writer.parameters[base[1]][1]}->drop()'
            if x[2][0] == 'sp' and (writer.regions.field(x[2][1], 'u32') or '').endswith('refcount'): return writer.regions.field(x[2][1], 'u32').replace('refcount', 'drop()')
        return f'releaseIfHeld({writer.text(x)})'


METHOD_NAMES = {m[1] for m in METHODS.values()} | {m[2][1] for m in helpers().values()} | {'newBlockEntity', 'getSerializedName', 'toString'} | set(BONEMEAL)          # a class's own method would be called in place of a constant of that name
PARAMETER_KINDS = {}                 # (address of a function, argument) -> the type of what it is given the address of
FILE_FUNCTIONS, SLOTS_USED = {}, set()
SLOT_NAMES = os.path.join(WORK, 'trace', 'slot_names.tsv')
TRUTHFUL, ALL_TRUTHFUL, LONG, ALL_LONG = {}, {}, {}, {}
AS_BOOL, AS_NUMBER, AS_AMOUNT = '\x01', '\x02', '\x03'          # after a function's name until the file is written: how its result is used here


def results(constants, texts):
    """the constants of a file as (name, address, result type), and its methods; a function used both ways gets one constant for each"""
    out = []
    for n, (a, used) in constants.items():
        if a is None: continue                                # one the file has already
        def shown(mark): return any(re.search(rf'\b{n}{mark}', t) for t in texts)
        kinds = [k for k, mark in (('bool', AS_BOOL), ('uint32_t', AS_NUMBER)) if k in used and shown(mark)] + sorted(used - {'void', 'bool', 'uint32_t'}) or ['void']
        if 'uint64_t' in kinds: kinds = [k for k in kinds if k != 'uint32_t']          # the wider one serves both
        both = 'bool' in kinds and ('uint32_t' in kinds or 'uint64_t' in kinds)
        amount = 'double' in kinds and len(kinds) > 1          # a number with decimals in one place, something else in another
        for r in kinds: out.append((n + 'Value' if both and r in ('uint32_t', 'uint64_t') else n + 'Amount' if amount and r == 'double' else n, a, r))
        if amount: texts = [re.sub(rf'\b{n}{AS_AMOUNT}', n + 'Amount', t) for t in texts]
        if both: texts = [re.sub(rf'\b{n}{AS_NUMBER}', n + 'Value', t) for t in texts]
    return sorted(out, key=lambda x: (x[1], x[0])), [t.replace(AS_BOOL, '').replace(AS_NUMBER, '').replace(AS_AMOUNT, '') for t in texts]

RESERVED = {'memset', 'memcpy', 'memmove', 'memcmp', 'memchr', 'strlen', 'strcmp', 'strcpy', 'strcat', 'strncpy', 'strchr', 'strstr', 'sprintf', 'swprintf', 'wcslen', 'wcscmp', 'wcscpy', 'wcstombs', 'mbstowcs', 'malloc', 'calloc', 'realloc', 'free', 'abs', 'floor', 'ceil', 'sqrt', 'sin', 'cos', 'tan', 'atan', 'atan2', 'asin', 'acos', 'pow', 'exp', 'log', 'log10', 'fmod', 'modf', 'rand', 'srand', 'time', 'clock', 'exit', 'abort', 'qsort', 'atoi', 'atof', 'strtol', 'strtod', 'tolower', 'toupper', 'read', 'write', 'close', 'open', 'send', 'recv', 'connect', 'bind', 'listen', 'accept', 'signal', 'select', 'remove', 'rename', 'printf', 'fopen', 'fclose', 'index', 'round', 'pause', 'sleep', 'shareInto', 'addAtomically', 'swapAtomically', 'replaceAtomically', 'callAt', 'highProduct', 'truncatedLong', 'emptyText', 'freeText', 'threadArea', 'nextSeed', 'addressOf', 'twoDraws', 'isSet', 'isSetProperty', 'stateIs', 'member', 'setMember', 'wordAt', 'word', 'nameText', 'stateValue', 'stateWith', 'releaseReference', 'releaseIfHeld', 'valueOf', 'withValue', 'valueOfProperty', 'withValueProperty', 'pairOf', 'product', 'truncated', 'threadArea', 'floor', 'printf', 'memcpy', 'exit', 'abs'}
RENAMED = {'PredicateConversion': 'newPredicateConversion', 'pow': 'power', 'cos': 'cosine', 'sin': 'sine', '_Ref_count': 'takeOwnership', 'wcslen': 'lengthOfText', 'operator_new[]': 'operator_new_array'}          # names that say little, or that the C library has too
_fields = None


def FIELD_NAMES():
    global _fields
    if _fields is None:
        import tidy_fields
        _fields = tidy_fields.load_names()
    return _fields


PURE_CALL = 0x82B8F2E0                 # what stands in the table for a method without a body


class Family:
    """every function of Block and its subclasses"""
    def __init__(self):
        self.machine = Machine()
        self.known = k = Known(self.machine)
        self.classes = set(k.family('Block'))
        self.done = {int(x, 16) for f in glob.glob(os.path.join(WORK, 'recomp', 'gen', 'game', 'glue', '*.cpp')) for x in re.findall(r'MCX_OVERRIDE(?:_BEHIND)?\(\w+, ([0-9A-F]{8})', open(f).read())}
        self.own = collections.OrderedDict()                     # address -> (class, slot or None, name)
        for c in sorted(self.classes, key=lambda c: (c != 'Block', self.depth(c), c)):
            for i in range(k.count[c]):
                a = k.word(k.vtable[c] + 4 * i)
                if a not in self.own and a != PURE_CALL: self.own[a] = (c, i, k.functions.get(a, ''))
        self.extra, self.compiler_made = {}, set()               # address -> (class, static, offset of the second base, method, note)
        for a, (c, static, method) in helpers().items(): self.add(a, c, static, 0, method, f'address {a:08X}')
        self.second_bases()
        self.nested()
        self.constructors()

    def add(self, address, cls, static, base, method, note):
        if address in self.own: return
        self.own[address] = (cls, None, self.known.functions.get(address, ''))
        self.extra[address] = cls, static, base, method, note + (', result first' if method[3] else '')

    def second_bases(self):
        """the methods of EntityBlock and BonemealableBlock, whose part of the object lies behind Block's"""
        k = self.known
        for r in sorted((r for r in k.rows if r[0] in self.classes and r[3] != '0'), key=lambda r: (self.depth(r[0]), r[0])):
            offset, count = int(r[3], 16), int(r[4])
            for i in range(count):
                a = k.word(int(r[2], 16) + 4 * i)
                if a in self.own or a == PURE_CALL: continue
                if count == 3: method = signature('0 ' + BONEMEAL[('isValidBonemealTarget', 'isBonemealSuccess', 'performBonemeal')[i]])
                elif i == 1: method = signature('0 ' + NEW_BLOCK_ENTITY)
                else: self.compiler_made.add(a); continue           # the way to the destructor from the second base
                self.add(a, r[0], False, offset, method, f'base 0x{offset:X}, slot {i}')

    def nested(self):
        """the values of a block's variant property: classes inside the block's"""
        for a, name in sorted(self.known.functions.items()):
            m = re.fullmatch(r'(\w+)::(\w+)::(getSerializedName|toString)', name)
            if m and m[1] in self.classes: self.add(a, m[1] + m[2], False, 0, ('uint32_t', m[3], [('WideString*', 'text')], True), f'address {a:08X}')

    def constructors(self):
        found = collections.defaultdict(list)
        for a, name in sorted(self.known.functions.items()):
            parts = name.split('::')
            if len(parts) == 2 and parts[0] == parts[1] and parts[0] in self.classes and a not in self.own: found[parts[0]].append(a)
        self.constructor_parameters = {0x8223FA18: ['material', 'mapColor']}
        def names(a, trail=()):
            if a in self.constructor_parameters or a in trail: return self.constructor_parameters.get(a, [])
            takes = sorted((r for r in self.machine.takes.get(a, ()) if r != 'r3'), key=lambda r: (int(r[1:]), r[0]))
            out, regs = [], {r: r for r in takes}
            for line in self.machine.lines.get(a, ()):              # an argument handed on to another constructor has its name
                m = re.fullmatch(r'mr (r\d+),(r\d+)', line)
                if m:
                    if m[2] in regs: regs[m[1]] = regs[m[2]]
                    else: regs.pop(m[1], None)
                    continue
                m = re.match(r'bl 0x(\w+)', line)
                if m and int(m[1], 16) in all_: 
                    inner = names(int(m[1], 16), trail + (a,))
                    given = {regs[f'r{4 + i}']: n for i, n in enumerate(inner) if f'r{4 + i}' in regs}
                    out = [given.get(r, f'argument{i + 1}') for i, r in enumerate(takes)]; break
                m = re.match(r'\w+ (r\d+),', line)
                if m and not line.startswith(('st', 'cmp')): regs.pop(m[1], None)
            else: out = [f'argument{i + 1}' for i in range(len(takes))]
            self.constructor_parameters[a] = out or [f'argument{i + 1}' for i in range(len(takes))]
            return self.constructor_parameters[a]
        all_ = {a for l in found.values() for a in l}
        for cls, l in found.items():
            used = set()
            for a in sorted(l, key=lambda a: (-len(self.machine.takes.get(a, ())), a)):
                shown = names(a)
                takes = sorted((r for r in self.machine.takes.get(a, ()) if r != 'r3'), key=lambda r: (int(r[1:]), r[0]))
                last = max((int(r[1:]) for r in takes if r[0] == 'r'), default=3)
                given = dict(zip(takes, shown))
                parameters = [('uint32_t', given.get(f'r{i}', f'unused{i - 3}')) for i in range(4, last + 1)] + [('double', given[r]) for r in takes if r[0] == 'f']
                name = 'construct' if not used else 'constructDefault' if not parameters else 'constructWith' + ''.join(n[0].upper() + n[1:] for _, n in parameters)
                if name in used: name += f'_{a:08X}'
                used.add(name)
                self.add(a, cls, False, 0, ('uint32_t', name, parameters, False), f'address {a:08X}')

    def depth(self, c):
        return len(self.known.up(c)) - 1

    def method(self, address):
        """(result, name, parameters, result first) of a virtual method"""
        if address in self.extra: return self.extra[address][3]
        cls, slot, _ = self.own[address]
        return self.known.method_of(cls, slot) if slot is not None else None

    def registers(self, parameters, first, this='Block', static=False):
        """argument register -> (type, name)"""
        order = parameters if static else ([parameters[0], (f'{this}*', 'this')] + parameters[1:]) if first else [(f'{this}*', 'this')] + parameters
        out, floats = {}, 0
        for i, (kind, name) in enumerate(order):
            if kind in ('double', 'float'): floats += 1; out[f'f{floats}' if floats <= 13 else f'fs{i}'] = kind, name
            else: out[f'r{i + 3}' if i < 8 else f's{i}'] = kind, name
        return out

    def write(self, address, file):
        """(declaration, definition) of one method"""
        cls, slot, _ = self.own[address]
        method = self.method(address)
        if method is None: raise Unsupported('a method of its class that is not in the table')
        result, name, parameters, first = method
        if address in self.extra: return self.body(address, cls, name, result, parameters, first, file, self.extra[address][4])
        return self.body(address, cls, name, result, parameters, first, file, f'slot {slot}{", result first" if first else ""}')

    def body(self, address, cls, name, result, parameters, first, file, note):
        static = self.extra[address][1] if address in self.extra else False
        registers, translator, code = self.translate(address)
        names = Names(self.known, translator)
        writer = Writer(names); writer.file = file
        lines = writer.write(code, registers, result)
        text = '\n'.join(lines)
        shown = ', '.join(f'{t} {n}' for t, n in parameters)
        unnamed = ', '.join(f'{t} {n}' if re.search(rf'\b{n}\b', text) else t for t, n in parameters)
        head = f'{result} {cls}::{name}({unnamed}) {{'
        if len(lines) == 0: definition = head + '}'
        elif len(lines) == 1 and len(head) + len(lines[0]) < 150 and not lines[0].rstrip().endswith('}'): definition = f'{head} {lines[0].strip()} }}'
        else: definition = '\n'.join([head] + lines + ['}'])
        return f'{"static " if static else ""}{result} {name}({shown});', note, definition

    def translate(self, address):
        cls = self.own[address][0]
        result, name, parameters, first = self.method(address)
        _, static, base, _, _ = self.extra.get(address, (cls, False, 0, None, ''))
        registers = self.registers(parameters, first, cls, static)
        self.known.parameters, self.known.owner = registers, cls
        translator = Translator(self.machine, self.known)
        translator.raw, translator.flat = address in RAW_FRAMES, address in IN_STEPS
        this = 'r4' if first else 'r3'
        wide_arguments = {r for r, (kind, _) in registers.items() if r[0] == 'r' and kind in ('uint64_t', 'int64_t')}
        code = translator.translate(address, {'void': None, 'double': 'f1'}.get(result, 'r3'), {this: ('add', ('arg', this), ('c', base))} if base else {}, wide_arguments)
        translate.WIDE_ARGUMENTS.clear(); translate.WIDE_ARGUMENTS.update(wide_arguments)          # for the writing, which asks as well
        widen(code, result == 'uint64_t', self.known.doublewords()[0], self.known.implementations)
        lowest_byte(code)
        return registers, translator, code


IN_STEPS = set()                       # functions written as numbered steps (Translator.flat)
RAW_FRAMES = set()                     # functions whose stack frame is written as plain memory (Translator.raw)


def lowest_byte(code):
    """An answer of yes or no that is kept with all 64 bits of its register is still only the lowest byte where it is asked for."""
    long = set()
    def is_long(e): return e[0] == 'call' and e[1].boolean and wide(e) or e[0] == 'var' and e[1].truth and wide(e)
    def asked(e):
        if is_long(e): long.add(e[1]); return ('u8', e)
        if e[0] in ('not1', 'and2', 'or2'): return (e[0], *map(asked, e[1:]))
        return inside(e)
    def inside(e):
        if e[0] in ('not1', 'and2', 'or2'): return asked(e)
        if e[0] == 'sel': return ('sel', asked(e[1]), inside(e[2]), inside(e[3]))
        return rebuild(e, inside)
    for s in list(every(code)):
        if isinstance(s, If): s.condition = asked(s.condition)
        else: change(s, inside)
    for x in long:
        if hasattr(x, 'truth'): x.truth = False
        else: x.boolean = False
    LONG_ANSWERS.extend(long)


LONG_ANSWERS = []
PLAIN_SUMS = ('add', 'sub', 'xor', 'or')
LONG_SUMS = ('sum64', 'sub64', 'op64')


def widen(code, result, arguments, versions):
    """Values that are kept, handed on, returned or calculated with all their 64 bits have 64 bits, and so has a variable that is given such
    a value anywhere. `result` says whether the function gives so many, `arguments` are the (function, register) that take them,
    `versions` tells the functions a virtual method can be. What got its 64 bits here was a number of 32 where it is compared (`widened`)."""
    code = list(every(code))
    changed = True
    def is_wide(e): return wide(e) or e[0] in PLAIN_SUMS and any(is_wide(x) for x in e[1:3])
    def whole(e):
        """all 64 bits of a value are looked at"""
        nonlocal changed
        if e is None: return
        if e[0] == 'call' and not wide(e) and e[1].result != 'f1': e[1].wide = e[1].widened = changed = True
        elif e[0] == 'sel': whole(e[2]); whole(e[3])
        elif e[0] in PLAIN_SUMS: whole(e[1]); whole(e[2])
        elif e[0] == 'var' and not e[1].wide and not e[1].floating:
            e[1].wide = e[1].widened = changed = True
            whole(e[1].init)
            for s in code:
                if isinstance(s, (Let, Assign)) and s.var is e[1]: whole(s.value)
    def given(call):
        targets = [call.target] if call.kind == 'direct' else versions(call.owner, call.slot) if call.kind == 'virtual' else ()
        for i, value in enumerate(call.args[:8]):
            if any((target, 3 + i) in arguments for target in targets): whole(value)
    def look(e):
        if e[0] == 'call': given(e[1])
        if e[0] in LONG_SUMS or is_wide(e) and e[0] in PLAIN_SUMS:          # a sum of 64 bits takes all of what goes into it
            operands = e[1:3] if e[0] != 'op64' else e[2:3] if e[1] in ('<<', '>>', '>>u', '~') else e[2:4]
            for x in operands:
                if x[0] in ('call', 'var'): whole(x)
    while changed:
        changed = False
        for s in code:
            if isinstance(s, Return) and result: whole(s.value)
            if isinstance(s, Store) and s.size == 'u64': whole(s.value)
            if isinstance(s, Eval): given(s.call)
            if isinstance(s, (Let, Assign)) and s.value is not None and not s.var.wide and not s.var.floating and is_wide(s.value): s.var.wide = s.var.widened = changed = True
            for e in expressions(s):
                for x in deep(e): look(x)


def hand_on(family):
    """arguments that a method only hands on to another virtual one show in no code, but in its signature"""
    machine = family.machine
    for a in family.own:
        found = family.method(a)
        if found is None or a not in machine.takes: continue
        _, _, parameters, first = found
        declared = set(family.registers(parameters, first, static=a in family.extra and bool(family.extra[a][1])))
        machine.takes[a] = frozenset(machine.takes[a] | declared & machine.untouched(machine.function(a)))


def first_pass(family):
    """goes through all of them once, for what the callers of the virtual methods give them"""
    for a in family.own:
        cls, slot, _ = family.own[a]
        if family.method(a) is None or a in family.done: continue
        try: family.translate(a)
        except Unsupported: pass


def report(family):
    reasons, examples, total = collections.Counter(), collections.defaultdict(list), 0
    import traceback
    last = None
    for a, (cls, slot, name) in family.own.items():
        if a in family.done: continue
        total += 1
        try: family.write(a, 'report'); reasons['written'] += 1
        except Unsupported as e: k = re.sub(r'\b[0-9A-F]{8}\b|\d+', 'N', str(e)); reasons[k] += 1; examples[k].append(f'{a:08X} {name}')
        except Exception as e: k = 'CRASH ' + repr(e)[:90]; reasons[k] += 1; examples[k].append(f'{a:08X} {name}'); last = traceback.format_exc()
    print(total, 'virtual methods left')
    for k, n in reasons.most_common(60): print(n, k, examples[k][:3])
    if last: print(last[-1200:])


HEAD = '// Written from the game\'s code.\n'


class Files:
    """adds methods to the headers and sources of block classes"""
    def __init__(self, known): self.known, self.index = known, layout.header_index()

    def header(self, cls):
        if cls not in self.index:
            base = None if cls == 'Block' or not self.known.is_block(cls) else self.known.up(cls)[1]
            path = os.path.join(layout.HEADERS, 'block', cls + '.h')
            include = f'#include "{os.path.relpath(self.header(base), layout.HEADERS)}"' if base else '#include "common/GameTypes.h"'
            open(path, 'w').write(f'#pragma once\n{include}\n\nclass {cls}{f" : public {base}" if base else ""} {{\npublic:\n{"" if base or cls == "Block" else "    // test fixture: none\n"}}};\n')
            self.index[cls] = path
        return self.index[cls]

    def add(self, cls, methods, file=None):
        """methods: [(declaration, note, definition)]"""
        path = self.header(cls)
        text = open(path).read()
        m = re.search(rf'^class {cls}\b[^{{;]*\{{\n(?:public:\n)?', text, re.M)
        wide = min(max((len(d) for d, _, _ in methods), default=0), 110)
        lines = ''.join(f'    {d.ljust(wide)}   // {n}\n' for d, n, _ in methods)
        open(path, 'w').write(text[:m.end()] + lines + text[m.end():])
        source = layout.locate_source(cls) or os.path.join(layout.SRC, 'block', cls + '.cpp')
        body = open(source).read() if os.path.exists(source) else HEAD + f'#include "{os.path.relpath(path, layout.HEADERS)}"\n'
        if '#include "common/GameCode.h"' not in body: body = re.sub(r'((?:#include [^\n]*\n)+)', lambda i: i[1] + '#include "common/GameCode.h"\n', body, count=1)
        constants, texts = results(FILE_FUNCTIONS.get(cls, {}), [t for _, _, t in methods])
        if constants:
            made = ''.join(f'constexpr mcx::GameCall<0x{a:08X}, {r}> {n}{{}};\n' for n, a, r in constants)
            body = re.sub(r'((?:#include [^\n]*\n)+)', lambda i: f'{i[1]}\nnamespace {{\n{made}}}\n', body, count=1)
        os.makedirs(os.path.dirname(source), exist_ok=True)
        open(source, 'w').write(body.rstrip('\n') + '\n\n' + '\n\n'.join(texts) + '\n')


def write(family, classes):
    files, count = Files(family.known), 0
    nested = sorted({cls for cls, _, _ in family.own.values()} - family.classes)
    for c in sorted(family.classes, key=lambda c: (family.depth(c), c)) + nested:
        if classes and c not in classes: continue
        made = []
        for a, (cls, slot, name) in family.own.items():
            if cls != c or a in family.done: continue
            try: made.append(family.write(a, c))
            except Unsupported: pass
        if made or c != 'BlockImpl': files.add(c, made); count += len(made)
    layout.relayout(False)
    with open(SLOT_NAMES, 'w') as f:                         # for tidy_slots.py, which declares them
        for group, name, slot in sorted(SLOTS_USED, key=str): f.write(f'{group}\t{slot}\t{name}\n')
    print(f'{count} methods written')
    from translate import Translator
    print(len(Translator.DROPPED), 'virtual calls with registers written before them that the signature does not name (left over, or the signature is wrong):')
    for (at, owner, slot), registers in sorted(Translator.DROPPED.items(), key=lambda x: (str(x[0][1]), x[0][2])): print(f'  {at:08X} -> {owner} slot {slot}: {" ".join(registers)}')


def main():
    family = Family()
    hand_on(family)
    first_pass(family)
    if '--report' in sys.argv: report(family); return
    if '--write' in sys.argv: write(family, sys.argv[sys.argv.index('--write') + 1:]); return
    wanted = [a for a in sys.argv[2:]]
    for a, (cls, slot, name) in family.own.items():
        if any(w == f'{a:08X}' or w == cls or w == name for w in wanted):
            try: d, note, text = family.write(a, cls); print(f'// {a:08X} {name}  {note}\n{text}\n')
            except Unsupported as e: print(f'// {a:08X} {name}: {e}\n')


if __name__ == '__main__': main()
