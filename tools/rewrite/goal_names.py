#!/usr/bin/env python3
"""Writes the spec (for add.py) of every `getName` of the AI classes that only builds a text from a literal.

    goal_names.py [FOLDER]  | python3 tools/rewrite/add.py        FOLDER: a folder of work/src, default ai

A goal's getName returns its class's name as a std::wstring built in the result slot: it stores the length 0 and capacity 7,
clears the first character, and assigns the literal. The machine code is the same each time but for the literal's address."""
import os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import WORK

SHAPE = ['li r11,0', 'li r10,7', 'stw r11,16(r3)', 'stw r10,20(r3)', 'sth r11,0(r3)', 'bl 0x82b8eea0', 'bl 0x82228648']


def left(cls):
    out = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'left.py'), cls], capture_output=True, text=True).stdout
    return re.findall(r'^---- (\w+) ([0-9A-F]{8})', out, re.M)


def main(folder='ai'):
    specs = []
    for f in sorted(os.listdir(os.path.join(WORK, 'src', folder))):
        if not f.endswith('.c'): continue
        cls = f[:-2]
        for name, address in left(cls):
            if name != 'getName': continue
            asm = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'asm.py'), address], capture_output=True, text=True).stdout
            ins = [l.strip().split('  ')[0].strip() for l in asm.splitlines()[1:]]
            if not all(any(i.startswith(s) for i in ins) for s in SHAPE): continue
            m = re.search(r'= (0x[0-9A-F]{8})', asm)
            if not m: continue
            specs.append(f'''@@ {cls}
== include
#include "common/Text.h"
== members
    uint32_t getName(uint32_t text);   // address {address}, result first
== body
uint32_t {cls}::getName(uint32_t text) {{ return nameText(text, {m.group(1)}); }}
''')
    sys.stdout.write('\n'.join(specs))
    sys.stderr.write(f'{len(specs)} getName methods\n')


if __name__ == '__main__':
    main(*sys.argv[1:2])
