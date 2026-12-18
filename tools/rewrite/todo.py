#!/usr/bin/env python3
"""Lists the methods of a class that are still the game's code, with the size of each one's decompiled text.

    todo.py <Class> [<Class> ...]

A method counts as rewritten when work/game has a body for it. The size (lines of decompiled text)
says how much there is to read; the address lets asm.py show the machine code."""
import os, re, sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')
WORK = os.environ.get('MCX_WORK_DIR') or os.path.join(ROOT, 'work')


def main():
    for cls in sys.argv[1:]:
        src = os.path.join(WORK, 'src', 'entity', f'{cls}.c')
        if not os.path.exists(src): print(f'{cls}: no decompiled source'); continue
        text = open(src).read()
        done = set()
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import layout
        for path in (layout.locate_source(cls),):
            if path and os.path.exists(path):
                done = set(re.findall(rf'^\S.*? {cls}::(\w+)\(', open(path).read(), re.M))
        parts = re.split(r'(?m)^(?=// @ )', text)
        print(f'== {cls}')
        for part in parts:
            m = re.match(r'// @ ([0-9A-F]{8})', part)
            if not m: continue
            sig = re.search(rf'^[^\n/]*? {cls}::(\w+)\(', part, re.M)
            if not sig: continue
            name = sig.group(1)
            if name in done or name == cls or name.startswith('~'): continue
            print(f'  {m.group(1)} {name:32} {len(part.splitlines()):4} lines')


if __name__ == '__main__':
    main()
