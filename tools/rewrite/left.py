#!/usr/bin/env python3
"""Prints what is still the game's code in one or more classes, ready to read.

    left.py <Class> [<Class> ...]

For each function of the class that has no rewrite yet: name, address, virtual slot, and its instructions
with constants and globals resolved (stack-frame boilerplate left out). A function counts as rewritten
when the generated glue hooks it, the same rule as the progress page."""
import os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
for d in ('.', '../site', '../analysis', '../java'): sys.path.insert(0, os.path.join(HERE, d))
import asm, subprocess
import rewrite_stats as R
from decomp import ROOT, functions, library

slots = {}
for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
    p = line.rstrip('\n').split('\t')
    if len(p) >= 3 and p[1].isdigit(): slots.setdefault(p[2], set()).add(p[1])

BORING = re.compile(r'^  (mflr|mtlr|mtctr|stw r12|lwz r12|stwu r1|addi r1,r1|bl 0x82b8e6[6-9]|(std|ld) r(2\d|3[01]),-\d+\(r1\)|(stfd|lfd) f(2\d|3[01]),-\d+\(r1\))')
done = R.rewritten()
for cls in sys.argv[1:]:
    print(f'######## {cls}')
    for name, address, _ in functions():
        parts = R.scopes(name)
        if len(parts) < 2 or '::'.join(parts[:-1]) != cls or library(address): continue
        m = parts[-1]
        if m == parts[-2] or m.startswith('~') or m == 'create' or m.endswith('_deleting') or address.upper() in done: continue
        out = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'asm.py'), address], capture_output=True, text=True).stdout
        print(f'---- {m} {address.upper()} slot {"/".join(sorted(slots.get(m, []))) or "-"}')
        for l in out.splitlines()[1:]:
            l = re.sub(r' *\(slot [^)]*\)', '', l)
            l = re.sub(r' *global 0x820[0-9A-F]+ \(holds 0x[0-9A-F]+\)', '', l)
            l = re.sub(r' *global 0x[0-9A-F]+ \(holds 0x0+\)', '', l).rstrip()
            l = re.sub(r' {2,}', '  ', l[2:])
            if not l or BORING.match('  ' + l): continue
            if l == 'blr' or re.match(r'b 0x82b8e6[b-f]', l): l = 'return'
            print('  ' + l[:110])
