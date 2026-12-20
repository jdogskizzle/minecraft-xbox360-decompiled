#!/usr/bin/env python3
"""Keeps the rewritten source free of bare numbers.

    tidy.py            names every address, virtual slot, field offset and data address in work/game (steps 1-4 of
                       tidy_addresses/tidy_slots/tidy_fields/tidy_constants), then reports what is still bare
    tidy.py --check    only reports (exit status 1 if anything is bare)

What counts as bare: a function address in `mcx::Function<0x...>`, a number as the slot of a `vcall`, a number added
to an object in a field access (`wordAt(self + 248)`), a place in a stack frame (`F(88)`), and an address of the game's data (`0x82...`). A place in a function's stack frame (`F(88)`, `sp + 4`) is named for what it holds (tidy_frame).
New code is written with names, and this tool names what the generators produce."""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from tidy_addresses import sources, GAME

RULES = [
    ('function address', re.compile(r'mcx::Function<\s*0x[0-9A-Fa-f]{8}')),
    ('virtual slot number', re.compile(r'vcall(?:ResultFirst)?<[^<>]*(?:<[^<>]*>[^<>]*)*>\(\s*[^,()]*(?:\([^()]*\))?[^,()]*,\s*\d+\b')),
    ('data address', re.compile(r'(?<![\w])0x82[0-9A-Fa-f]{6}(?![\w])')),
    ('allocation size', re.compile(r'\ballocate\(\d+\)')),
    ('frame size', re.compile(r'StackSpace space\(\d+\)')),
    ('long float', re.compile(r'(?<![\w.])\d+\.\d{12,}f?(?![\w.])')),
    ('stack place', re.compile(r'\bF\(\d+\)|\bsp \+ \d+\b')),
    ('entity kind mask', re.compile(r'(?<![\w.])0x0[CD]8?0000[0-9]?(?:ULL)?(?![\w])')),
]


def scan():
    import tidy_fields
    from decomp import hierarchy
    bases = hierarchy()
    found = []
    for path in sources():
        if not path.endswith('.cpp'): continue
        text = open(path, errors='replace').read()
        for position, base, begin, end, number in tidy_fields.accesses(text):
            if tidy_fields.classify(base, None, bases) is not None or base in ('self', 'this', 'mcx::toAddress(this)'):
                line = text.count('\n', 0, begin) + 1
                found.append(('field offset', path, line, text.splitlines()[line - 1].strip()))
        for number, line in enumerate(open(path, errors='replace'), 1):
            for what, pattern in RULES:
                if pattern.search(line): found.append((what, path, number, line.strip()))
    return found


def main():
    if '--check' not in sys.argv:
        import tidy_addresses, tidy_slots, tidy_fields, tidy_constants, tidy_frame, tidy_numbers
        for module in (tidy_addresses, tidy_slots, tidy_fields, tidy_constants, tidy_frame, tidy_numbers): module.main()
        import places
        added = places.add_includes()
        if added: print(f'{added} includes added')
    found = scan()
    for what, path, number, line in found[:40]:
        print(f'{os.path.relpath(path, GAME)}:{number}: bare {what}: {line[:110]}')
    if found:
        print(f'{len(found)} bare numbers left')
        return 1
    print('no bare numbers')
    return 0


if __name__ == '__main__':
    sys.exit(main())
