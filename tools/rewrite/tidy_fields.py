#!/usr/bin/env python3
"""Step 3 of the cleanup: no bare field offsets in the rewritten source.

    tidy_fields.py [--dry]

`wordAt(self + 248)` becomes `wordAt(self + field::Entity::level)`. The name of a field comes from, in order:
symbols/tu75_field_overrides.tsv (names worked out by hand), symbols/tu75_fields.tsv (names read from the save and
load routines), and the members the class headers already declare at known offsets (`// +0x118`). A field nobody has
named yet becomes `unknown_0x390` in the class that uses it, so it is still one searchable name, and naming it in
the override table renames every use at once.

`self` is the object the method belongs to, so its offsets are looked up in that class and its bases. Other
receivers are handled when their name says what they are (an entity, a level); a stack frame (`sp`) and plain
buffers are left alone. The offsets are written to work/game/headers/common/FieldOffsets.h; run again after adding code."""
import collections, os, re, sys
import places

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from decomp import ROOT, hierarchy
from tidy_addresses import identifier, sources, GAME
from tidy_slots import chain_of, apply_edits

HEADER = os.path.join(GAME, 'headers', 'common', 'FieldOffsets.h')
overrides_only = set()
ACCESS = re.compile(r'((?:wordAt|word|doubleAt|floatWord|halfAt)\(|g_base\[|be<\w+>>\()\s*\(?\s*([A-Za-z_]\w*(?:\(\))?)\s*\+\s*(0x[0-9A-Fa-f]+|\d+)(?=\s*[\)\]])')
ENTITYISH = re.compile(r'^(entity|target|living|mob|player|owner|victim|who|attacker|rider|vehicle|passenger)$')
LEVELISH = re.compile(r'^(level|world|level\(\)|lvl)$')
ENTITY_CHAIN = ['Entity', 'LivingEntity', 'Mob', 'Player']
# The layouts of the library types the game's code builds objects from. A receiver is taken for one of them
# when its name says so; any other receiver's offsets go to the group `unclassified`.
LAYOUTS = {
    'Vector': ({'list', 'vec', 'vector', 'entries', 'items', 'players', 'passengers', 'found', 'pending'},
               {0: 'begin', 4: 'end', 8: 'capacityEnd', 12: 'allocator'}),
    'SharedPtr': ({'arg', 'pair', 'owner'}, {0: 'object', 4: 'count'}),
    'WString': ({'text', 'name', 'key', 'string'}, {0: 'data', 16: 'length', 20: 'capacity'}),
    'Box': ({'box', 'bounds'}, {0: 'minX', 8: 'minY', 16: 'minZ', 24: 'maxX', 32: 'maxY', 40: 'maxZ'}),
}
FRAME = re.compile(r'^(sp|r1)$')
FUNCTION = re.compile(r'(?m)^[A-Za-z_][\w:<>\*&, ]*?\b(\w+)::\w+\([^;{]*\)?[^;{]*\{?\s*$')
SIZES = {'double': 8, 'uint64_t': 8, 'float': 4, 'uint32_t': 4, 'int32_t': 4, 'uint16_t': 2, 'int16_t': 2, 'uint8_t': 1, 'int8_t': 1, 'bool': 1}


def declared_members():
    """(class, offset) -> name from `type a, b;   // +0xOFF` lines in the class headers"""
    found = {}
    for root, _, files in os.walk(os.path.join(GAME, 'headers')):
        for f in files:
            if not f.endswith('.h'): continue
            cls = None
            for line in open(os.path.join(root, f), errors='replace'):
                m = re.match(r'class\s+(\w+)', line)
                if m: cls = m.group(1)
                m = re.match(r'\s*(?:mcx::)?(?:be<(\w+)>|ptr32<\w+>|(\w+))\s+([\w, ]+);\s*//\s*\+0x([0-9A-Fa-f]+)', line)
                if m and cls:
                    kind = m.group(1) or m.group(2) or 'uint32_t'
                    size = SIZES.get(kind, 4)
                    offset = int(m.group(4), 16)
                    for name in [n.strip() for n in m.group(3).split(',') if n.strip()]:
                        found[(cls, offset)] = name; offset += size
    # and from `static_assert(offsetof(Class, member) == 0x15C)`, which the compiler checks against the real layout
    for root, _, files in os.walk(os.path.join(GAME, 'headers')):
        for f in files:
            if f.endswith('.h'):
                for m in re.finditer(r'static_assert\(offsetof\((\w+),\s*(\w+)\)\s*==\s*(0x[0-9A-Fa-f]+|\d+)\)', open(os.path.join(root, f), errors='replace').read()):
                    found[(m.group(1), int(m.group(3), 0))] = m.group(2)
    return found


def load_names():
    names = {}
    global overrides_only
    overrides_only = set()
    for path in ('tu75_fields.tsv', 'tu75_fields_java.tsv', 'tu75_field_overrides.tsv'):
        full = os.path.join(ROOT, 'symbols', path)
        if not os.path.exists(full): continue
        for line in open(full):
            if line.startswith('#') or not line.strip(): continue
            p = line.rstrip('\n').split('\t')
            if len(p) >= 3:
                names[(p[0], int(p[1], 0))] = p[2]
                if path == 'tu75_field_overrides.tsv': overrides_only.add((p[0], int(p[1], 0)))
    for key, name in declared_members().items(): names.setdefault(key, name)
    return names


OPENERS = re.compile(r'\b(?:wordAt|word|doubleAt|floatWord|halfAt|object)\(|g_base\[|\bfromAddress<[^()]*?>\(')
LITERAL = re.compile(r'\s*(0x[0-9A-Fa-f]+|\d+)\s*')
OBJECT_OF = re.compile(r'^(\w+)(?:->|\.)object$')
ENTITY_VARIABLES = re.compile(r'^(entity|target|living|mob|player|owner|victim|who|attacker|rider|vehicle|passenger|other|them|mount|horse|shooter|copy|again|killer|child|parent|mate|leader|master|thrower|boss|dragon|holder|source|me|mine|theirs)$')


def accesses(text):
    """every address computed as `<something> + <number>` inside a read or write of the game's memory: (where the access starts,
    the base expression, the number's position, the number)"""
    for m in OPENERS.finditer(text):
        close = ']' if text[m.end() - 1] == '[' else ')'
        depth, i = 1, m.end()
        while i < len(text) and depth:
            c = text[i]
            if c in '([': depth += 1
            elif c in ')]': depth -= 1
            i += 1
        arg = text[m.end():i - 1]
        terms, depth, start = [], 0, 0
        for k, c in enumerate(arg):
            if c in '([': depth += 1
            elif c in ')]': depth -= 1
            elif c == '+' and depth == 0: terms.append((start, k)); start = k + 1
        terms.append((start, len(arg)))
        literals = [(a, b) for a, b in terms if LITERAL.fullmatch(arg[a:b])]
        if len(literals) != 1 or len(terms) < 2: continue
        a, b = literals[0]
        piece = arg[a:b]
        begin = m.end() + a + (len(piece) - len(piece.lstrip()))
        base = ' + '.join(arg[x:y].strip() for x, y in terms if (x, y) != (a, b))
        yield m.start(), base, begin, begin + len(piece.strip()), piece.strip()


def classify(base, cls, bases):
    """(chain of classes to look the offset up in, group for a name nobody has given, or None to leave it alone)"""
    if re.fullmatch(r'sp|r1|mcx::abi::require\(\)\.r1\.u32', base): return None
    if base in ('self', 'this', 'mcx::toAddress(this)') and cls: return chain_of(cls, bases), cls
    if re.search(r'\bfield::\w+::level\b|^(?:level|world|lvl|level\(\)|level\.get\(\))$', base): return ['Level'], 'Level'
    m = OBJECT_OF.match(base)
    variable = m.group(1) if m else base
    if (m or '->' not in base) and ENTITY_VARIABLES.match(variable):
        if variable == 'player': return chain_of('Player', bases), 'Player'
        return (chain_of(cls, bases) if cls else []) + ENTITY_CHAIN, 'Entity'
    return False


def main(dry=False):
    names = load_names()
    bases = hierarchy()
    by_offset = collections.defaultdict(dict)
    for (cls, offset), name in names.items(): by_offset[offset][cls] = name
    chosen = {}      # (group, offset) -> name
    taken = collections.defaultdict(dict)
    if places.gather('field', HEADER):          # names given by earlier runs stay as they are
        group = None
        for line in places.gather('field', HEADER).split('\n'):
            m = re.match(r'namespace (\w+) \{', line)
            if m: group = m.group(1)
            m = re.match(r'constexpr uint32_t (\w+) = 0x([0-9A-F]+);', line)
            if m and group: chosen[(group, int(m.group(2), 16))] = m.group(1); taken[group][m.group(1)] = int(m.group(2), 16)
    def register(group, offset, name):
        key = (group, offset)
        if key in chosen: return chosen[key]
        name = identifier(name)
        if name in taken[group] and taken[group][name] != offset: name = f'{name}_0x{offset:X}'
        taken[group][name] = offset; chosen[key] = name
        return name
    def resolve(chain, offset):
        for cls in chain:
            if (cls, offset) in names: return cls, names[(cls, offset)]
        return None
    renames = {}       # `field::Group::old` -> `field::Group::new`, for names that were placeholders or have been renamed since
    for (group, offset), old_name in list(chosen.items()):
        # a placeholder in a subclass whose base class has since named that offset is the base class's field
        if old_name.startswith('unknown_') and group in bases or old_name.startswith('unknown_'):
            hit = resolve(chain_of(group, bases)[1:], offset)
            if hit and hit[0] != group:
                shared = register(hit[0], offset, hit[1])          # the name the base class's constant really has (made unique if need be)
                renames[f'field::{group}::{old_name}'] = f'field::{hit[0]}::{shared}'
                del taken[group][old_name]; del chosen[(group, offset)]
                continue
        better = names.get((group, offset))
        if better and identifier(better) != old_name and (old_name.startswith('unknown_') or (group, offset) in overrides_only):
            new_name = identifier(better)
            if new_name in taken[group] and taken[group][new_name] != offset: new_name = f'{new_name}_0x{offset:X}'
            renames[f'field::{group}::{old_name}'] = f'field::{group}::{new_name}'
            del taken[group][old_name]; taken[group][new_name] = offset; chosen[(group, offset)] = new_name
    plan, total, skipped = {}, 0, collections.Counter()
    for path in sources():
        if not path.endswith('.cpp'): continue
        text = open(path, errors='replace').read()
        marks = [(m.start(), m.group(1)) for m in FUNCTION.finditer(text)]
        def enclosing(pos):
            cls = None
            for start, name in marks:
                if start > pos: break
                cls = name
            return cls
        edits, found = [], 0
        for position, base, begin, end, number in accesses(text):
            offset = int(number, 0)
            cls = enclosing(position)
            kind = classify(base, cls, bases)
            if kind is None:
                skipped[base] += 1; continue
            if kind:
                chain, fallback = kind
                hit = resolve(chain, offset)
                group, name = hit if hit else (fallback, f'unknown_0x{offset:X}')
            else:
                group, name = 'unclassified', f'offset_0x{offset:X}'
                for layout, (members, offsets) in LAYOUTS.items():
                    if base in members and offset in offsets: group, name = layout, offsets[offset]; break
            name = register(group, offset, name)
            edits.append((begin, end, f'field::{group}::{name}')); found += 1
        if found:
            plan[path] = apply_edits(text, edits); total += found
    if renames:
        pattern = re.compile('|'.join(re.escape(k) + r'\b' for k in sorted(renames, key=len, reverse=True)))
        for path in sources():
            if not path.endswith('.cpp'): continue
            text = plan.get(path) or open(path, errors='replace').read()
            new = pattern.sub(lambda m: renames[m.group(0)], text)
            if new != text: plan[path] = new
    # every `field::Group::name` the source uses must be in the header: repair any that a rename left behind
    reverse = {(g, identifier(n)): o for (g, o), n in names.items()}
    defined = {(g, n) for (g, o), n in chosen.items()}
    named = re.compile(r'field::(\w+)::([A-Za-z_]\w*)\b')
    for path in sources():                  # a name the sources use but no header defines any more: define it again from the tables
        if not path.endswith('.cpp'): continue
        for g, n in named.findall(plan.get(path) or open(path, errors='replace').read()):
            if n.startswith('offset_0x') and g == 'unclassified': register(g, int(n[9:], 16), n)
            if n.startswith(('unknown_', 'offset_')) or (g, n) in defined: continue
            if (g, n) in reverse:
                register(g, reverse[(g, n)], n); defined.add((g, n))
    dangling = re.compile(r'field::(\w+)::(unknown_0x([0-9A-Fa-f]+))\b')
    for path in sources():
        if not path.endswith('.cpp'): continue
        text = plan.get(path) or open(path, errors='replace').read()
        def repair(m):
            group, offset = m.group(1), int(m.group(3), 16)
            if (group, offset) in chosen and chosen[(group, offset)] == m.group(2): return m.group(0)
            hit = resolve(chain_of(group, bases), offset)
            if hit:
                return f'field::{hit[0]}::{register(hit[0], offset, hit[1])}'
            return f'field::{group}::{register(group, offset, m.group(2))}'
        new = dangling.sub(repair, text)
        if new != text: plan[path] = new
    lines = ['// Where each field of the game\'s objects sits, by name (the distance from the start of the object, in bytes).',
             '//',
             '// Generated by tools/rewrite/tidy_fields.py. `wordAt(self + field::Entity::level)` reads the level pointer of the',
             '// entity `self`. Names come from the decompiled program (symbols/tu75_fields.tsv), from the members the class headers',
             '// declare, and from hand-made names in symbols/tu75_field_overrides.tsv; `unknown_0x..` is a field nobody has named yet.',
             '#pragma once',
             '#include <cstdint>',
             '', 'namespace game::field {']
    groups = collections.defaultdict(list)
    for (group, offset), name in chosen.items(): groups[group].append((offset, name))
    unknown = sum(1 for (_, o), n in chosen.items() if n.startswith('unknown_'))
    for group in sorted(groups):
        lines.append(f'namespace {group} {{')
        for offset, name in sorted(groups[group]): lines.append(f'constexpr uint32_t {name} = 0x{offset:X};')
        lines.append('}')
    lines += ['}  // namespace game::field', '', 'namespace field = game::field;', '']
    summary = f'{total} offsets named in {len(plan)} files; {len(chosen)} names ({unknown} still unknown); left alone: {sum(skipped.values())} sites on {len(skipped)} other receivers'
    if dry:
        print(summary); print(skipped.most_common(10)); return
    places.distribute('field', '\n'.join(lines), HEADER)
    for path, text in plan.items(): open(path, 'w').write(text)
    print(summary)


if __name__ == '__main__':
    main('--dry' in sys.argv)
