#!/usr/bin/env python3
"""Labels the loot table objects that getDefaultLootTable methods return, named after the first class that returns each.

    loot_labels.py      appends LootTables::<class> rows to symbols/tu75.tsv (then run tools/sdk/gen.py)"""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, HERE)
from decomp import ROOT, functions
import asm


def snake(name):
    return re.sub(r'(?<!^)(?=[A-Z])', '_', name).lower()


def main():
    tsv = os.path.join(ROOT, 'symbols', 'tu75.tsv')
    have = set()
    for line in open(tsv):
        p = line.split('\t')
        if len(p) >= 3 and p[1] == 'label': have.add(int(p[0], 16))
    rows, taken = [], set()
    for name, address, _ in sorted(functions(), key=lambda f: f[0]):
        kind = 'LootTables' if name.endswith('::getDefaultLootTable') else 'DefaultItems' if name.endswith('::getDefaultMainHandItem') else None
        if not kind or name.count('::') != 1: continue
        cls = name.split('::')[0]
        try: body = asm.source(int(address, 16))
        except SystemExit: continue
        ins = [m.group(1).strip() for m in re.finditer(r'^\t// (.*)$', body, re.M)]
        if len(ins) != 3 or ins[2] != 'blr': continue
        a = re.fullmatch(r'lis (r\d+),(-?\d+)', ins[0]); b = re.fullmatch(r'addi r3,(r\d+),(-?\d+)', ins[1])
        if not (a and b and a.group(1) == b.group(1)): continue
        target = ((int(a.group(2)) << 16) + int(b.group(2))) & 0xFFFFFFFF
        if target in have or target in taken: continue
        taken.add(target)
        rows.append(f'{target:08X}\tlabel\t{kind}::{snake(cls)}\t\t{"The loot table" if kind == "LootTables" else "The item held in the main hand by default"} of {cls} (first class found that returns it).\n')
    open(tsv, 'a').write(''.join(rows))
    print(f'{len(rows)} loot tables labelled')


if __name__ == '__main__':
    main()
