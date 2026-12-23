#!/usr/bin/env python3
"""Step 4 of the cleanup: no bare addresses of the game's data, and named entity masks and common numbers.

    tidy_constants.py [--dry]

A number like 0x82C6C4B0 in the rewritten source is an address in the game's own memory: a global variable, a
string, a table of constants. Each becomes a name from work/game/headers/common/GameData.h, which this tool writes:

    data::text::Pos             the wide string "Pos" in the game's read-only data (named from its content)
    data::global::<name>        a global variable (the symbol database's name, else the name the rewritten code
                                already gave it, else `unnamed_<address>`)
    data::rodata::<name>        other read-only data (tables of numbers, vtables)

The masks that tell what kind of entity an object is (`type & 0x0C800000`) and the handful of numbers every
reader asks about (degrees to radians, the 32-bit range) get names from the tables below. Run again after adding
code: new addresses are added, existing names stay."""
import collections, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from decomp import ROOT
from tidy_addresses import identifier, sources, GAME
from tidy_slots import apply_edits
import asm

HEADER = os.path.join(GAME, 'headers', 'common', 'GameData.h')
ADDRESS = re.compile(r'(?<![\w])0x(82[0-9A-Fa-f]{6})(?![\w])')
LOCAL_CONSTANT = re.compile(r'constexpr\s+uint32_t\s+([^;]*?);')
ONE_CONSTANT = re.compile(r'(\w+)\s*=\s*0x(82[0-9A-Fa-f]{6})\b')
OVERRIDES = os.path.join(ROOT, 'symbols', 'tu75_data_overrides.tsv')

# the bit patterns of an entity's kind (what `instanceof` and `getType` work with)
MASKS = [('0x0C000000', 'living'), ('0x0C800000', 'player'), ('0x0D000000', 'mob'), ('0x0C800001', 'serverPlayer'), ('0x0C800003', 'localPlayer')]
# numbers worth a name wherever they appear: (text in the source, name, what it is)
NUMBERS = [
    ('0.01745329238474369f', 'degreesToRadians', 'float'),
    ('2147483648.0', 'int32Limit', 'double'),
    ('57.29577791868204', 'degreesPerRadian', 'double'),
    ('0.017453293005625408', 'radiansPerDegree', 'double'),
    ('0.00392156862745098', 'oneOver255', 'double'),
    ('0.010000000000000002', 'hundredth', 'double'),
    ('0.011111111111111112', 'oneOver90', 'double'),
    ('0.3333333333333333', 'third', 'double'),
    ('0.08333333333333333', 'twelfth', 'double'),
    ('0.041666666666666664', 'oneOver24', 'double'),
    ('3.333333333333333', 'threeAndAThird', 'double'),
]


def is_text(address):
    chars = []
    for i in range(0, 80, 2):
        c = asm.read(address + i, 'H', 2)
        if c is None: return None
        if c == 0: break
        if not 0x20 <= c < 0x7F: return None
        chars.append(chr(c))
    else: return None
    text = ''.join(chars)
    return text if len(text) >= 1 else None


def text_name(text):
    words = [w for w in re.split(r'[^A-Za-z0-9]+', text) if w]
    if not words: return 'text'
    return identifier(words[0] if len(words) == 1 else words[0] + ''.join(w[:1].upper() + w[1:] for w in words[1:]))


def read_overrides():
    names = {}
    if os.path.exists(OVERRIDES):
        for line in open(OVERRIDES):
            p = line.rstrip('\n').split('\t')
            if len(p) >= 2 and not line.startswith('#'):
                names[p[0].upper().replace('0X', '')] = p[1]
    return names


def main(dry=False):
    symbols, _ = asm.symbols()
    symbols = {a: n for a, n in symbols.items()}
    from decomp import functions as all_functions
    functions = {int(address, 16): name for name, address, _ in all_functions() if not name.startswith(('FUN_', 'Function_'))}
    overrides = read_overrides()
    local_names = collections.defaultdict(collections.Counter)
    uses = collections.Counter()
    for path in sources():
        if not path.endswith('.cpp'): continue
        for line in open(path, errors='replace'):
            if 'mcx::Function<' in line or 'mcx::GameCall<' in line: continue
            for m in LOCAL_CONSTANT.finditer(line):
                for name, address in ONE_CONSTANT.findall(m.group(1)): local_names[address.upper()][name] += 1
            for m in re.finditer(r'0x(82[0-9A-Fa-f]{6})', line): uses[m.group(1).upper()] += 1
    existing = {}
    if os.path.exists(HEADER):
        group = None
        for line in open(HEADER):
            m = re.match(r'namespace (\w+) \{', line)
            if m: group = m.group(1)
            m = re.search(r'constexpr uint32_t (\w+) = 0x([0-9A-F]{8});', line)
            if m and group: existing[m.group(2)] = (group, m.group(1))
    chosen, taken = dict(existing), collections.defaultdict(set)
    for group, name in existing.values(): taken[group].add(name)
    for address in sorted(uses):
        if address in chosen: continue
        a = int(address, 16)
        text = is_text(a)
        if address in overrides: group, name = 'global' if a >= 0x82C00000 else 'rodata', overrides[address]
        elif text: group, name = 'text', text_name(text)
        elif a in functions: group, name = 'function', identifier(functions[a].replace('::', '_'))
        elif a in symbols and not symbols[a].startswith(('FUN_', 'Function_')): group, name = ('global' if a >= 0x82C00000 else 'rodata'), identifier(symbols[a].replace('::', '_'))
        elif local_names.get(address) and len(local_names[address].most_common(1)[0][0]) >= 5: group, name = ('global' if a >= 0x82C00000 else 'rodata'), identifier(local_names[address].most_common(1)[0][0].lower() if local_names[address].most_common(1)[0][0].isupper() else local_names[address].most_common(1)[0][0])
        else: group, name = ('global' if a >= 0x82C00000 else 'rodata'), f'unnamed_{address}'
        if name in taken[group]: name = f'{name}_{address}'
        taken[group].add(name); chosen[address] = (group, name)
    renames = {}      # a placeholder that has since been given a name
    for address, (group, name) in list(chosen.items()):
        if name.startswith('unnamed_') and address in overrides:
            new_name = identifier(overrides[address])
            if new_name in taken[group]: new_name = f'{new_name}_{address}'
            renames[f'data::{group}::{name}'] = f'data::{group}::{new_name}'
            taken[group].discard(name); taken[group].add(new_name); chosen[address] = (group, new_name)
    plan, total = {}, 0
    for path in sources():
        if not path.endswith('.cpp'): continue
        text = open(path, errors='replace').read()
        edits = []
        for m in ADDRESS.finditer(text):
            line_start = text.rfind('\n', 0, m.start()) + 1
            line_end = text.find('\n', m.end()); line_end = len(text) if line_end < 0 else line_end
            line = text[line_start:line_end]
            if ('mcx::Function<' in line or 'mcx::GameCall<' in line) and 'constexpr' in line: continue
            # a local `constexpr uint32_t NAME = 0x82...;` keeps its own name; its value becomes the shared name
            group, name = chosen[m.group(1).upper()]
            edits.append((m.start(), m.end(), f'data::{group}::{name}'))
        for literal, name in MASKS:
            for m in re.finditer(r'(?<![\w.])' + re.escape(literal) + r'(?:ULL)?(?![\w])', text):
                edits.append((m.start(), m.end(), f'EntityKind::{name}'))
        for literal, name, kind in NUMBERS:
            for m in re.finditer(r'(?<![\w.])' + re.escape(literal) + r'(?![\w.])', text):
                edits.append((m.start(), m.end(), f'number::{name}'))
        text_now = apply_edits(text, edits) if edits else text
        if renames:
            text_now = re.sub('|'.join(re.escape(k) + r'\b' for k in sorted(renames, key=len, reverse=True)), lambda m: renames[m.group(0)], text_now)
        if text_now != text:
            plan[path] = text_now; total += len(edits)
    lines = ['// The game\'s own data, by name: the strings, tables and variables its code reads.',
             '//',
             '// Generated by tools/rewrite/tidy_constants.py. `data::text::Pos` is the address of the wide string "Pos" in the game\'s',
             '// memory; `data::global::emptyItemStack` is a variable the game keeps. Names come from the string\'s own text, from the',
             '// symbol database (symbols/tu75.tsv), from names this source already used, and from symbols/tu75_data_overrides.tsv;',
             '// `unnamed_<address>` is data nobody has named yet. The tables of numbers the rewritten code shares are below.',
             '#pragma once',
             '#include <cstdint>',
             '',
             'namespace game::data {']
    groups = collections.defaultdict(list)
    for address, (group, name) in chosen.items(): groups[group].append((address, name))
    for group in sorted(groups):
        lines.append(f'namespace {group} {{')
        for address, name in sorted(groups[group]): lines.append(f'constexpr uint32_t {name} = 0x{address};')
        lines.append('}')
    lines += ['}  // namespace game::data', '', 'namespace data = game::data;', '',
              '// what kind of entity an object is: the bits `getType` returns, tested as `(type & mask) == mask`',
              'namespace EntityKind {']
    for literal, name in MASKS: lines.append(f'constexpr uint32_t {name} = {literal};')
    lines += ['}', '', 'namespace number {']
    for literal, name, kind in NUMBERS:
        lines.append(f'constexpr {"float" if kind == "float" else "double"} {name} = {literal};')
    lines += ['}', '']
    unnamed = sum(1 for g, n in chosen.values() if n.startswith('unnamed_'))
    summary = f'{total} constants named in {len(plan)} files; {len(chosen)} data names ({unnamed} unnamed)'
    if dry: print(summary); return
    open(HEADER, 'w').write('\n'.join(lines))
    for path, text in plan.items(): open(path, 'w').write(text)
    game_h = os.path.join(GAME, 'headers', 'common', 'Prelude.h')
    text = open(game_h).read()
    include = '#include "common/GameData.h"\n'
    if include not in text:
        open(game_h, 'w').write(text.replace('#include <mcx/gen/registries.h>\n', '#include <mcx/gen/registries.h>\n' + include, 1))
    print(summary)


if __name__ == '__main__':
    main('--dry' in sys.argv)
