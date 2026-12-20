#!/usr/bin/env python3
"""Step 6 of the cleanup: the plain numbers a reader meets in the rewritten source.

    tidy_numbers.py [--dry]

- Floating-point literals the compiler printed with every digit (`0.10000000149011612f`, `0.20000000298023224`) are written the
  way a person writes them (`0.1f`, `double(0.2f)`): the same value, the shortest text that gives it.
- `allocate(112)` takes the size from what is built in it: `allocate(size::ClientboundSetTitlePacket)`, the sizes being written to
  common/ObjectSizes.h under the name of the class whose constructor runs next (`size::unclassified::bytes_112` when none does).
- The size of an array's element, `* 4`, is `* sizeof(uint32_t)`.
- `mcx::StackSpace space(48)` takes its size from a constant declared above it, `frameBytes`."""
import os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from tidy_addresses import sources, GAME, identifier

SIZES = os.path.join(GAME, 'headers', 'common', 'ObjectSizes.h')
FLOAT = re.compile(r'(?<![\w.])(\d+\.\d{6,})(f?)(?![\w.])')
ALLOCATE = re.compile(r'\ballocate\((\d+)\)')
ELEMENT = re.compile(r'(\))\s*\*\s*4\b')
FRAME = re.compile(r'^(\s*)mcx::StackSpace space\((\d+)\);')
ALIAS = re.compile(r'constexpr mcx::Function<addr::(\w+)::(\w+),[^>]*>+\s+(\w+)\{\};')


def shortest_float(text):
    value = struct.unpack('>f', struct.pack('>f', float(text)))[0]
    for digits in range(1, 10):
        candidate = f'{value:.{digits}g}'
        if struct.unpack('>f', struct.pack('>f', float(candidate)))[0] == value:
            return candidate if ('.' in candidate or 'e' in candidate) else candidate + '.0'
    return text


def main(dry=False):
    sizes = {}                    # group -> bytes
    if os.path.exists(SIZES):
        group = None
        for line in open(SIZES):
            m = re.match(r'namespace (\w+) \{', line)
            m2 = re.match(r'constexpr uint32_t (\w+) = (\d+);', line)
            if m2 and group: sizes[(group, m2.group(1))] = int(m2.group(2))
            if m: group = m.group(1)
    changed = floats = allocations = 0
    plan = {}
    for path in sources():
        if not path.endswith('.cpp'): continue
        text = open(path, errors='replace').read()
        aliases = {m.group(3): m.group(1) for m in ALIAS.finditer(text)}
        def literal(m):
            value, suffix = m.group(1), m.group(2)
            as_float = struct.unpack('>f', struct.pack('>f', float(value)))[0]
            short = shortest_float(value)
            if suffix == 'f':
                return short + 'f' if float(short) != float(value) else m.group(0)
            if as_float == float(value) and float(short) != float(value) and len(short) < len(value):
                return f'double({short}f)'
            return m.group(0)
        new = FLOAT.sub(literal, text)
        lines = new.split('\n')
        out = []
        for i, line in enumerate(lines):
            m = FRAME.match(line)
            if m:
                out.append(f'{m.group(1)}constexpr uint32_t frameBytes = {m.group(2)};')
                line = f'{m.group(1)}mcx::StackSpace space(frameBytes);'
            for a in ALLOCATE.finditer(line):
                n = int(a.group(1))
                # the next lines that call a constructor with the allocated memory as the first argument name the class
                variable = re.match(r'\s*(?:uint32_t )?(\w+)\s*=\s*allocate', line)
                group = None
                if variable:
                    for later in lines[i + 1:i + 6]:
                        c = re.search(r'(\w+)\(\s*%s\b' % re.escape(variable.group(1)), later)
                        if c and c.group(1) in aliases: group = aliases[c.group(1)]; break
                if group is None: group, name = 'unclassified', f'bytes_{n}'
                else: name = 'object'
                key = (group, name)
                if key in sizes and sizes[key] != n: name = f'{name}_{n}'; key = (group, name)
                sizes[key] = n
                line = line.replace(a.group(0), f'allocate(size::{group}::{name})', 1)
                allocations += 1
            line = ELEMENT.sub(lambda mm: mm.group(1) + ' * sizeof(uint32_t)', line) if re.search(r'(?:wordAt|word|g_base|object|fromAddress)', line) else line
            out.append(line)
        result = '\n'.join(out)
        if result != text: plan[path] = result; changed += 1
    lines = ['// How many bytes the game\'s objects take, for the places where the rewritten code allocates one.',
             '//', '// Written by tools/rewrite/tidy_numbers.py. `allocate(size::ClientboundSetTitlePacket::object)` asks for memory for one',
             '// of that class; the number is the one the game itself asks for. `unclassified` holds sizes where no constructor follows.',
             '#pragma once', '#include <cstdint>', '', 'namespace game::size {']
    groups = {}
    for (group, name), n in sizes.items(): groups.setdefault(group, []).append((name, n))
    for group in sorted(groups):
        lines.append(f'namespace {group} {{')
        for name, n in sorted(groups[group]): lines.append(f'constexpr uint32_t {name} = {n};')
        lines.append('}')
    lines += ['}  // namespace game::size', '', 'namespace size = game::size;', '']
    print(f'{changed} files changed; {allocations} allocation sizes named; {len(sizes)} sizes')
    if dry: return
    open(SIZES, 'w').write('\n'.join(lines))
    for path, text in plan.items(): open(path, 'w').write(text)
    game_h = os.path.join(GAME, 'headers', 'game.h')
    text = open(game_h).read()
    include = '#include "common/ObjectSizes.h"\n'
    if include not in text:
        open(game_h, 'w').write(text.replace('#include "common/GameData.h"\n', '#include "common/GameData.h"\n' + include, 1))


if __name__ == '__main__':
    main('--dry' in sys.argv)
