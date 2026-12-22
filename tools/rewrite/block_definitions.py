#!/usr/bin/env python3
"""Writes createBlockStateDefinition of every block class, and the properties the blocks have.

    python3 tools/rewrite/block_definitions.py

Each block's function does the same with other properties: it keeps a static list of them (filled the first time) and makes
a BlockStateDefinition from it. This reads from the machine code which properties, in which order, and names each one after
the text the game creates it with and the block class it belongs to (the closest common ancestor of the blocks that use it).
Writes headers/common/BlockProperties.h, and a header and a source for each block class that has none yet."""
import bisect, collections, os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, '..', 'analysis'), os.path.join(HERE, '..', 'java'), HERE]
from decomp import functions, WORK
import layout

METHOD = 'createBlockStateDefinition'
IMAGE_BASE, CODE = 0x82000000, (0x821E0000, 0x82C00000)
OPERATOR_NEW = 0x82AE5180
PLAIN = 0x8224E020                                  # Block's own function: no properties
# properties whose creation does not follow the usual shape, named by reading it
OVERRIDES = {}
image = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
word = lambda a: struct.unpack_from('>I', image, a - IMAGE_BASE)[0]
names = {}
for name, address, _ in functions(): names.setdefault(int(address, 16), name)
starts = [a for a in sorted(names) if CODE[0] <= a < CODE[1]] + [CODE[1]]
signed = lambda w: (w & 0xFFFF) - (0x10000 if w & 0x8000 else 0)


def text_at(address):
    """the wide text there when it looks like a property's name"""
    out, at = '', address - IMAGE_BASE
    while at + 2 <= len(image) and len(out) < 40:
        c = struct.unpack_from('>H', image, at)[0]
        at += 2
        if not c: return out if re.fullmatch(r'[a-z][A-Za-z_0-9]*', out) else None
        if not 32 <= c < 127: return None
        out += chr(c)


def trace(start):
    """What a function does with known addresses, in order: ('text', t), ('call', target), ('load', global),
    ('mark', global, bit), ('store', address, where the value came from), ('field', offset)."""
    end = starts[bisect.bisect_right(starts, start)]
    known, source, events, at_branch = {}, {}, [], {}
    for pc in range(start, end, 4):
        w = word(pc)
        if pc in at_branch and word(pc - 4) >> 26 == 18 and not word(pc - 4) & 1: known, source = at_branch[pc]      # only reached by that branch
        op, rt, ra, s = w >> 26, w >> 21 & 31, w >> 16 & 31, signed(w)
        if op == 16: at_branch.setdefault((pc + signed(w & 0xFFFC)) & 0xFFFFFFFF, (dict(known), dict(source)))
        if op == 15 and ra == 0: known[rt] = (w & 0xFFFF) << 16; source.pop(rt, None)
        elif op == 14 and ra in known:
            known[rt] = known[ra] + s; source.pop(rt, None)
            t = text_at(known[rt]) if IMAGE_BASE <= known[rt] < IMAGE_BASE + 0x1E0000 else None
            if t: events.append(('text', t))
        elif op == 14: known.pop(rt, None); source.pop(rt, None)
        elif op == 32:
            if ra in known: value = ('global', known[ra] + s); events.append(('load', known[ra] + s))
            else: value = None; events.append(('field', s))
            known.pop(rt, None); source[rt] = value
        elif op == 24 and w & 0xFFFF and w != 0x60000000:          # ori: the bit that says the list is made
            if source.get(rt): events.append(('mark', source[rt][1], w & 0xFFFF))
            source[ra] = source.get(rt)
        elif op == 31 and w >> 1 & 0x3FF == 444 and rt == w >> 11 & 31:          # mr
            known.pop(ra, None); source[ra] = source.get(rt)
            if rt in known:
                known[ra] = known[rt]
                t = text_at(known[rt]) if IMAGE_BASE <= known[rt] < IMAGE_BASE + 0x1E0000 else None
                if t: events.append(('text', t))
        elif op in (36, 44) and ra in known: events.append(('store', known[ra] + s, source.get(rt)))
        elif op == 36: events.append(('store', None, source.get(rt)))
        elif op == 18 and w & 1:
            o = w & 0x03FFFFFC
            target = (pc + (o - 0x04000000 if o & 0x02000000 else o)) & 0xFFFFFFFF
            events.append(('call', target))
            for r in list(known):
                if r < 14: known.pop(r)
            for r in list(source):
                if r < 14: source.pop(r)
            source[3] = ('call', target)
        elif op in (21, 20, 40, 34, 33): known.pop(ra if op in (20, 21) else rt, None); source.pop(ra if op in (20, 21) else rt, None)
    return events


def lists(start):
    """[(list address, made address, bit, [property global, ...])] of a block's function"""
    out, current = [], None
    for e in trace(start):
        if e[0] == 'mark': current = [None, e[1], e[2], {}]; out.append(current)
        elif e[0] == 'call': current = None
        elif e[0] == 'store' and current and e[1] and e[1] != current[1]: current[3][e[1]] = e[2][1]
    for l in out:
        at = sorted(l[3])
        if not at or at != list(range(at[0], at[0] + 4 * len(at), 4)): sys.exit(f'{start:08X}: a list with gaps')
        l[0], l[3] = at[0], [l[3][a] for a in at]
    return out


def camel(text): return 'isShort' if text == 'short' else re.sub(r'_(\w)', lambda m: m.group(1).upper(), text)       # short is a C++ type


def property_names(wanted):
    """property global -> its name: the last text used before a call's result is stored there, or the name of the property it is a copy of"""
    found, copies = {}, {}
    for f in starts[:-1]:
        text = None
        for e in trace(f):
            if e[0] == 'text': text = e[1]
            elif e[0] == 'store' and e[1]:
                if e[2] and e[2][0] == 'global': copies.setdefault(e[1], e[2][1])
                elif e[2] and e[2][0] == 'call' and text: found.setdefault(e[1], text)
    out = {}
    for g in wanted:
        at, seen = g, set()
        while at not in found and at in copies and at not in seen: seen.add(at); at = copies[at]
        out[g] = OVERRIDES.get(g) or (camel(found[at]) if at in found else None)
    return out


def hierarchy():
    parent = {}
    for line in open(os.path.join(WORK, 'rtti_classes.tsv')):
        p = line.rstrip('\n').split('\t')
        if p[0] != 'class' and p[3] == '0': parent[p[0]] = p[1].split(',')[0]
    def chain(c):
        out = [c]
        while parent.get(out[-1]) and parent[out[-1]] not in out: out.append(parent[out[-1]])
        return out
    return chain


def main():
    chain = hierarchy()
    blocks = {n.split('::')[0]: a for a, n in names.items() if n.endswith('::' + METHOD) and a != PLAIN}
    made = {c: lists(a) for c, a in sorted(blocks.items())}
    for c, a in blocks.items():                                                     # one property, in a list on the stack
        if not made[c]: made[c] = [[None, None, None, [e[1] for e in trace(a) if e[0] == 'load']]]
    users = collections.defaultdict(list)
    for c in made:
        for l in made[c]:
            for g in l[3]:
                if c not in users[g]: users[g].append(c)
    named = property_names(users)
    owner = {}
    for g, cs in users.items():
        common = [k for k in chain(cs[0]) if all(k in chain(c) for c in cs)]
        owner[g] = common[0] if common and common[0] != 'Block' else cs[0]
    missing = [f'{g:08X} of {users[g]}' for g in users if not named[g]]
    if missing: sys.exit('no name found for ' + '; '.join(missing))
    by_owner = collections.defaultdict(dict)
    for g in sorted(users):
        n = named[g]
        if n in by_owner[owner[g]].values(): sys.exit(f'{owner[g]} has two properties {n} ({g:08X})')
        by_owner[owner[g]][g] = n
    out = ['// Written by tools/rewrite/block_definitions.py from the game\'s code.', '#pragma once', '#include "common/BlockStateDefinition.h"', '#include <initializer_list>', '',
           '// The properties of the blocks (where the game keeps the pointer to each), by the block class they belong to, and where',
           '// a block class keeps its list of them: `list`, or `doubleList` for the slab that fills its block.', 'namespace properties {',
           'struct List { uint32_t entries, made, madeBit; };           // the list, and the flag that is set once it is filled', '']
    for c in sorted(set(by_owner) | {c for c in made if made[c][0][0]}):
        out.append(f'namespace {c} {{')
        out += [f'constexpr uint32_t {n} = 0x{g:08X};' for g, n in sorted(by_owner[c].items())]
        for l, n in zip(made.get(c, []), ('doubleList', 'list') if len(made.get(c, [])) == 2 else ('list',)):
            if l[0]: out.append(f'constexpr List {n}{{0x{l[0]:08X}, 0x{l[1]:08X}, {l[2]}}};')
        out += ['}', '']
    out += ['// makes the definition of a block\'s states from its properties, or null when there is no memory',
            'uint32_t define(Block* block, const List& list, std::initializer_list<uint32_t> blockProperties);',
            'uint32_t define(Block* block, uint32_t onlyProperty);        // for a block whose class does not keep a list', '}']
    open(os.path.join(layout.HEADERS, 'common', 'BlockProperties.h'), 'w').write('\n'.join(out) + '\n')

    index, folder = layout.header_index(), os.path.join(layout.HEADERS, 'block')
    os.makedirs(folder, exist_ok=True)
    os.makedirs(os.path.join(layout.SRC, 'block'), exist_ok=True)
    def header(c):
        if c in index: return
        up = chain(c)[1]
        if up != 'Block': header(up)
        member = f'\n    uint32_t {METHOD}();' if c in blocks else ''
        base = '#include <mcx/game/Block.h>\n#include "common/Prelude.h"' if up == 'Block' else f'#include "block/{up}.h"'
        index[c] = os.path.join(folder, c + '.h')
        open(index[c], 'w').write(f'#pragma once\n{base}\n\nclass {c} : public {up} {{\npublic:{member}\n}};\n')
    written = 0
    for c in sorted(blocks):
        header(c)
        source = os.path.join(layout.SRC, 'block', c + '.cpp')
        if layout.locate_source(c): continue
        full = lambda g: (f'properties::{owner[g]}::' if owner[g] != c else '') + named[g]
        call = lambda l, n: f'properties::define(this, {n}, {{{", ".join(full(g) for g in l[3])}}})'
        ls = made[c]
        using = f'    using namespace properties::{c};\n' if ls[0][0] or any(owner[g] == c for g in ls[0][3]) else ''
        if len(ls) == 2: body = f'    if (mcx::vcall<bool>(this, 145)) return {call(ls[0], "doubleList")};\n    return {call(ls[1], "list")};\n'
        elif ls[0][0]: body = f'    return {call(ls[0], "list")};\n'
        elif len(ls[0][3]) == 1: body = f'    return properties::define(this, wordAt({full(ls[0][3][0])}));\n'
        else: body = '    return properties::define(this, mcx::vcall<uint32_t>(this, 146));\n'      # the class that knows its kinds has the property
        open(source, 'w').write(f'// Written from the game\'s code.\n#include "block/{c}.h"\n#include "common/BlockProperties.h"\n#include "common/Memory.h"\n\nuint32_t {c}::{METHOD}() {{\n{using}{body}}}\n')
        written += 1
    layout.relayout(False)
    print(f'{len(blocks)} blocks, {len(users)} properties; {written} sources written')


if __name__ == '__main__': main()
