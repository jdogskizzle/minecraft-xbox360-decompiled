#!/usr/bin/env python3
"""Step 2 of the cleanup: no bare virtual-slot numbers in the rewritten source.

    tidy_slots.py [--dry]

`mcx::vcall<bool>(this, 159, source)` becomes `mcx::vcall<bool>(this, slot::Entity::hurt, source)`. The names are
the ones in symbols/tu75_vslots.tsv (a slot belongs to the class that introduced it, so a call on `this` looks
the number up in the enclosing class and then its bases). A call on some other object looks in the entity classes
first, then in the class named in the call's receiver (a level, a registry ...). A slot the table does not name
becomes `slot::unnamed::slotN`: still a name, but a signal that the meaning is not known yet.

The constants are written to work/game/headers/common/VirtualSlots.h. Run again after adding code."""
import collections, os, re, sys
import places

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from decomp import ROOT, WORK, hierarchy
from tidy_addresses import identifier, sources, GAME

HEADER = os.path.join(GAME, 'headers', 'common', 'VirtualSlots.h')
SITE = re.compile(r'(?:mcx::)?vcall(?:ResultFirst)?<[^<>]*(?:<[^<>]*>[^<>]*)*>\(')
FUNCTION_START = re.compile(r'^[A-Za-z_][\w:<>\*&, ]*?\b(\w+)::(\w+)\(')
ENTITY_FIRST = ['Entity', 'LivingEntity', 'Mob', 'Player', 'Animal', 'Monster']
# what an object is, from what the call names it. Anything not listed is not guessed: its slot stays `unnamed`.
RECEIVER_CLASS = [
    (re.compile(r'^(level|world|levelObject|lvl)$|field::\w+::level\b'), 'Level'),
    (re.compile(r'^(state|blockState|oldState|newState)$'), 'BlockState'),
    (re.compile(r'^(source|damageSource)$'), 'DamageSource'),
    (re.compile(r'^(block|blockObject|block\.get\(\))$'), 'Block'),
    (re.compile(r'^property$'), 'Property'),
    (re.compile(r'^(boxed|value|current)$'), 'Boxed'),
    (re.compile(r'^material$'), 'Material'),
    (re.compile(r'^(attribute|attributes|instance|speed)$'), 'Attribute'),
    (re.compile(r'^(inventory|inventoryOf\(.*\))$'), 'Inventory'),
    (re.compile(r'^(item|stack|itemStack)$'), 'Item'),
]
ENTITYISH = re.compile(r'^(entity|who|them|victim|target|vehicle|child|passenger|living|killer|owner|attacker|rider|other|player|mine|theirs|me|mob|'
                       r'zombie|skeleton|pigman|cow|pig|again|parent|mate|leader|master|shooter|thrower|boss|dragon|horse|animal|villager|'
                       r'holder|monster|creature|mount|shooter|self)$')


def apply_edits(text, edits):
    """replace each (start, end) span, whatever order they were found in (calls nest, so an outer call is found first)"""
    out, last = [], 0
    for start, end, new in sorted(edits):
        out.append(text[last:start]); out.append(new); last = end
    out.append(text[last:])
    return ''.join(out)


def declared_slots(table):
    """names this source gave virtual methods in its own class declarations (`void tick();   // slot 4`), for slots the table leaves out"""
    for root, _, files in os.walk(os.path.join(GAME, 'headers')):
        for f in files:
            if not f.endswith(('.h',)): continue
            cls = None
            for line in open(os.path.join(root, f), errors='replace'):
                m = re.match(r'class\s+(\w+)', line)
                if m: cls = m.group(1)
                m = re.match(r'\s*[\w:<>\*& ]+?\b(\w+)\([^;]*\);\s*//\s*slot (\d+)\b', line)
                if m and cls and not m.group(1).startswith('vfunc_'): table[cls].setdefault(int(m.group(2)), m.group(1))


def load_sites():
    """(receiver text with digits as N, slot) -> (class, name), from the local model's answers (symbols/tu75_slot_sites.tsv)"""
    sites = {}
    path = os.path.join(ROOT, 'symbols', 'tu75_slot_sites.tsv')
    if os.path.exists(path):
        for line in open(path):
            p = line.rstrip('\n').split('\t')
            if len(p) >= 4 and not line.startswith('#'): sites[(p[0], int(p[1]))] = (p[2], p[3])
    return sites


def unique_names(table):
    """two slots of a class can have one name (overloads): the one a header of work/game has under this name keeps it, the other gets its number"""
    written, group = {}, None
    for line in (places.gather('slot', HEADER) or '').split('\n'):
        m = re.match(r'namespace (\w+) \{', line)
        if m: group = m[1]
        m = re.match(r'constexpr int (\w+) = (\d+);', line)
        if m and group: written[group, m[1]] = int(m[2])
    for cls, slots in table.items():
        by_name = collections.defaultdict(list)
        for number, name in slots.items(): by_name[name].append(number)
        for name, numbers in by_name.items():
            if len(numbers) < 2: continue
            keeps = written.get((identifier(cls), identifier(name)), min(numbers))
            for number in numbers:
                if number != keeps: slots[number] = f'{name}_{number}'


def load_table():
    table = collections.defaultdict(dict)
    for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
        if line.startswith('#') or line.startswith('class\t'): continue
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and p[1].isdigit(): table[p[0]][int(p[1])] = p[2]
    overrides = os.path.join(ROOT, 'symbols', 'tu75_vslot_overrides.tsv')
    if os.path.exists(overrides):
        for line in open(overrides):
            p = line.rstrip('\n').split('\t')
            if len(p) >= 3 and p[1].isdigit(): table[p[0]][int(p[1])] = p[2]
    declared_slots(table)
    unique_names(table)
    return table


def chain_of(cls, bases):
    """the class and its bases, nearest first. A class with several bases follows the one that leads to Entity (an entity's
    own table of virtual functions), else the first in alphabetical order."""
    def reaches_entity(c, seen=()):
        if c == 'Entity': return True
        return any(reaches_entity(b, seen + (c,)) for b in bases.get(c, ()) if b not in seen)
    out, seen = [], set()
    while cls and cls not in seen:
        out.append(cls); seen.add(cls)
        options = sorted(bases.get(cls, ()))
        toward = [o for o in options if reaches_entity(o)]
        cls = (toward or options or [None])[0]
    return out


def split_arguments(text, start):
    """the text of the first argument after `(` at text[start-1], and the index where it ends"""
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c in '([{': depth += 1
        elif c in ')]}':
            if depth == 0: return text[start:i], i
            depth -= 1
        elif c == ',' and depth == 0: return text[start:i], i
        i += 1
    return text[start:], i


def main(dry=False):
    table = load_table()
    sites = load_sites()
    bases = hierarchy()
    # which number means what, by class, for lookups from a receiver we know nothing about
    owners = collections.defaultdict(lambda: collections.defaultdict(set))
    for cls, slots in table.items():
        for n, name in slots.items(): owners[n][name].add(cls)
    chosen = {}          # (group, number) -> name
    taken = collections.defaultdict(dict)
    if places.gather('slot', HEADER):          # names given by earlier runs stay as they are
        group = None
        for line in places.gather('slot', HEADER).split('\n'):
            m = re.match(r'namespace (\w+) \{', line)
            if m: group = m.group(1)
            m = re.match(r'constexpr int (\w+) = (\d+);', line)
            if m and group: chosen[(group, int(m.group(2)))] = m.group(1); taken[group][m.group(1)] = int(m.group(2))
    def name_for(cls_chain, number, receiver):
        for cls in cls_chain:
            if number in table.get(cls, {}):
                return cls, table[cls][number]
        return None
    def register(group, number, name):
        if (group, number) in chosen: return chosen[(group, number)]
        name = identifier(name)
        if name in taken[group] and taken[group][name] != number: name = f'{name}_{number}'
        taken[group][name] = number
        chosen[(group, number)] = name
        return name
    renames = {}
    for (group, number), old_name in list(chosen.items()):
        better = table.get(group, {}).get(number)
        if better and identifier(better) != old_name and group != 'unnamed':
            new_name = identifier(better)
            if new_name in taken[group] and taken[group][new_name] != number: new_name = f'{new_name}_{number}'
            renames[f'slot::{group}::{old_name}'] = f'slot::{group}::{new_name}'
            del taken[group][old_name]; taken[group][new_name] = number; chosen[(group, number)] = new_name
    total = changed = 0
    plan = {}
    for path in sources():
        if not path.endswith('.cpp'): continue
        text = open(path, errors='replace').read()
        # the class each position is inside, from the function definitions at the start of lines
        marks = [(m.start(), m.group(1)) for m in re.finditer(r'(?m)^[A-Za-z_][\w:<>\*&, ]*?\b(\w+)::\w+\([^;{]*\)?[^;{]*\{?\s*$', text)]
        def enclosing(pos):
            cls = None
            for start, name in marks:
                if start > pos: break
                cls = name
            return cls
        edits, found = [], 0
        for m in SITE.finditer(text):
            receiver, end = split_arguments(text, m.end())
            if end >= len(text) or text[end] != ',': continue
            m2 = re.match(r'\s*(?:(\d+)|slot::unnamed::slot(\d+))\b', text[end + 1:])
            if not m2: continue
            was_unnamed = m2.group(2) is not None
            number = int(m2.group(1) or m2.group(2))
            cls = enclosing(m.start())
            r = receiver.strip()
            root = r
            while True:
                inner = re.sub(r'^(?:mcx::)?(?:object|fromAddress<\w+>)\((.*)\)$', r'\1', root)
                inner = re.sub(r'(->object|\.get\(\)|\(\))$', '', inner)
                if inner == root: break
                root = inner
            if r == 'this' and cls: chain = chain_of(cls, bases)
            elif root == 'self' and cls: chain = chain_of(cls, bases)
            else:
                chain = []
                for pattern, owner in RECEIVER_CLASS:
                    if pattern.search(root): chain += chain_of(owner, bases)
                if not chain and ENTITYISH.match(root): chain = (chain_of(cls, bases) if cls else []) + ENTITY_FIRST
            hit = name_for(chain, number, r) if chain else None
            if hit is None:
                key = (re.sub(r'\d+', 'N', re.sub(r'^(?:mcx::)?object\((.*)\)$', r'\1', r.strip())), number)
                if key in sites: hit = sites[key]
            if hit is None: group, name = 'unnamed', f'slot{number}'
            else: group, name = hit[0], hit[1]
            if was_unnamed and group == 'unnamed': continue          # still not known: leave it
            name = register(group, number, name)
            which = 2 if was_unnamed else 1
            start = end + 1 + m2.start(which)
            stop = end + 1 + m2.end(which)
            if was_unnamed: start = end + 1 + m2.start(2) - len('slot::unnamed::slot')
            edits.append((start, stop, f'slot::{group}::{name}'))
            found += 1
        if found:
            plan[path] = apply_edits(text, edits); total += found
    if renames:
        pattern = re.compile('|'.join(re.escape(k) + r'\b' for k in sorted(renames, key=len, reverse=True)))
        for path in sources():
            if not path.endswith('.cpp'): continue
            text = plan.get(path) or open(path, errors='replace').read()
            new = pattern.sub(lambda m: renames[m.group(0)], text)
            if new != text: plan[path] = new
    # a name a generator wrote for a slot of a class it knew, not declared yet
    numbers = {(g, identifier(n)): k for g, slots in table.items() for k, n in slots.items()}
    generated = os.path.join(WORK, 'trace', 'slot_names.tsv')
    if os.path.exists(generated):
        for line in open(generated):
            g, k, n = line.rstrip('\n').split('\t')
            if k.isdigit(): numbers.setdefault((g, identifier(n)), int(k)); numbers.setdefault((g, n), int(k))
    declared = {(g, n) for (g, _), n in chosen.items()}
    for path in sources():
        if not path.endswith('.cpp'): continue
        text = plan.get(path) or open(path, errors='replace').read()
        for group, name in set(re.findall(r'\bslot::(\w+)::(\w+)\b', text)):
            if (group, name) in declared: continue
            m = re.fullmatch(r'(?:slot|vfunc_)(\d+)', name)
            number = numbers.get((group, name), int(m.group(1)) if m else None)
            if number is None: continue
            real = register(group, number, name); declared.add((group, real))
            if real != name: plan[path] = re.sub(rf'\bslot::{group}::{name}\b', f'slot::{group}::{real}', plan.get(path) or text)
    lines = ['// The numbers of the game\'s virtual functions (the position in an object\'s table of them), by name.',
             '//',
             '// Generated by tools/rewrite/tidy_slots.py from symbols/tu75_vslots.tsv. `mcx::vcall<bool>(this, slot::Entity::hurt, ...)`',
             '// calls whatever the object\'s own class does for `hurt`. A slot belongs to the class that introduced it; the group',
             '// `unnamed` holds slots the table does not name yet.',
             '#pragma once',
             '', 'namespace game::slot {']
    groups = collections.defaultdict(list)
    for (group, number), name in chosen.items(): groups[group].append((number, name))
    for group in sorted(groups):
        lines.append(f'namespace {group} {{')
        for number, name in sorted(groups[group]): lines.append(f'constexpr int {name} = {number};')
        lines.append('}')
    lines += ['}  // namespace game::slot', '', 'namespace slot = game::slot;', '']
    if dry:
        print(f'{total} sites, {len(chosen)} slot names in {len(groups)} groups; unnamed {sum(1 for (g, _) in chosen if g == "unnamed")}'); return
    places.distribute('slot', '\n'.join(lines), HEADER)
    for path, text in plan.items(): open(path, 'w').write(text)
    print(f'{total} slot numbers named in {len(plan)} files; {len(chosen)} names, {sum(1 for (g, _) in chosen if g == "unnamed")} unnamed')


if __name__ == '__main__':
    main('--dry' in sys.argv)
