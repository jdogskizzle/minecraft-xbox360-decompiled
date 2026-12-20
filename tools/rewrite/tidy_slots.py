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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from decomp import ROOT, WORK, hierarchy
from tidy_addresses import identifier, sources, GAME

HEADER = os.path.join(GAME, 'headers', 'common', 'VirtualSlots.h')
SITE = re.compile(r'(?:mcx::)?vcall(?:ResultFirst)?<[^<>]*(?:<[^<>]*>[^<>]*)*>\(')
FUNCTION_START = re.compile(r'^[A-Za-z_][\w:<>\*&, ]*?\b(\w+)::(\w+)\(')
ENTITY_FIRST = ['Entity', 'LivingEntity', 'Mob', 'Player', 'Animal', 'Monster']
RECEIVER_CLASS = [(re.compile(r'\b(level|world|level\(\))\b'), 'Level')]


def load_table():
    table = collections.defaultdict(dict)
    for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
        if line.startswith('#') or line.startswith('class\t'): continue
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and p[1].isdigit(): table[p[0]][int(p[1])] = p[2]
    return table


def chain_of(cls, bases):
    out, seen = [], set()
    while cls and cls not in seen:
        out.append(cls); seen.add(cls)
        nxt = sorted(bases.get(cls, ()))
        cls = nxt[0] if nxt else None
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
    bases = hierarchy()
    # which number means what, by class, for lookups from a receiver we know nothing about
    owners = collections.defaultdict(lambda: collections.defaultdict(set))
    for cls, slots in table.items():
        for n, name in slots.items(): owners[n][name].add(cls)
    chosen = {}          # (group, number) -> name
    taken = collections.defaultdict(dict)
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
        out, last, found = [], 0, 0
        for m in SITE.finditer(text):
            receiver, end = split_arguments(text, m.end())
            if end >= len(text) or text[end] != ',': continue
            m2 = re.match(r'\s*(\d+)\b', text[end + 1:])
            if not m2: continue
            number = int(m2.group(1))
            cls = enclosing(m.start())
            r = receiver.strip()
            if r == 'this' and cls:
                chain = chain_of(cls, bases)
            else:
                chain = []
                for pattern, owner in RECEIVER_CLASS:
                    if pattern.search(r): chain.append(owner)
                if cls: chain += chain_of(cls, bases)[::-1][:0]
                chain += ENTITY_FIRST
                if cls: chain += chain_of(cls, bases)
            hit = name_for(chain, number, r)
            if hit is None:
                names = owners.get(number, {})
                if len(names) == 1:
                    name = next(iter(names)); hit = (sorted(names[name])[0], name)
            if hit is None: group, name = 'unnamed', f'slot{number}'
            else: group, name = hit[0], hit[1]
            name = register(group, number, name)
            start = end + 1 + m2.start(1)
            out.append(text[last:start]); out.append(f'slot::{group}::{name}'); last = start + len(m2.group(1))
            found += 1
        if found:
            out.append(text[last:]); plan[path] = ''.join(out); total += found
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
    open(HEADER, 'w').write('\n'.join(lines))
    for path, text in plan.items(): open(path, 'w').write(text)
    game_h = os.path.join(GAME, 'headers', 'game.h')
    text = open(game_h).read()
    include = '#include "common/VirtualSlots.h"\n'
    if include not in text:
        open(game_h, 'w').write(text.replace('#include "common/GameAddresses.h"\n', '#include "common/GameAddresses.h"\n' + include, 1))
    print(f'{total} slot numbers named in {len(plan)} files; {len(chosen)} names, {sum(1 for (g, _) in chosen if g == "unnamed")} unnamed')


if __name__ == '__main__':
    main('--dry' in sys.argv)
