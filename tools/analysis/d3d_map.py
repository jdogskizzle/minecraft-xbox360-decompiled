#!/usr/bin/env python3
"""Profile the statically linked Direct3D library (TU75: 0x82B6D000-0x82B82000) for the PC
graphics layer: every function the rest of the game calls (the API surface), with its size,
parameter count, call sites by caller group, the kernel imports it reaches and sample
constant arguments from call sites (render state ids, formats, flags). Writes
work/d3d_map.tsv, the work list for naming and reimplementing Direct3D. Derived from the
decompile, so it stays in work/."""
import os, sys, re, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decomp import functions, WORK

LO, HI = 0x82B6D000, 0x82B82000
fs = [(int(a, 16), n, t) for n, a, t in functions()]
by_addr = {a: (n, t) for a, n, t in fs}
by_name = {n: a for a, n, t in fs}
imports = set(l.strip() for l in open(os.path.join(WORK, 'recomp', 'imports.txt'))) if os.path.exists(os.path.join(WORK, 'recomp', 'imports.txt')) else set()

def reach(a, depth=0, seen=None):
    seen = seen if seen is not None else set()
    if a in seen or depth > 4 or a not in by_addr: return set()
    seen.add(a); out = set()
    for c in set(re.findall(r'\b(\w+)\(', by_addr[a][1])):
        if c in imports: out.add(c)
        elif c in by_name: out |= reach(by_name[c], depth + 1, seen)
    return out

sites = collections.defaultdict(collections.Counter)
args = collections.defaultdict(collections.Counter)
for a, n, t in fs:
    if LO <= a < HI: continue
    group = 'Renderer' if n.startswith('Renderer') else 'UI' if 0x82A38000 <= a < 0x82A68000 else 'game'
    for m in re.finditer(r'\b(?:FUN|Function)_(82b[6-8][0-9a-f]{4})\(([^;]*)\);', t, re.I):
        x = int(m.group(1), 16)
        if not LO <= x < HI: continue
        sites[x][group] += 1
        consts = tuple(c for c in re.findall(r'(?<![\w.])(0x[0-9a-f]+|\d+)(?![\w.])', m.group(2)))[:4]
        if consts: args[x][consts] += 1
rows = []
for x in sorted(sites):
    n, t = by_addr[x]
    sig = t[t.find('(', t.find(n)) + 1:t.find('{')].rsplit(')', 1)[0]
    np = 0 if sig.strip() in ('', 'void') else sig.count(',') + 1
    rows.append((f'{x:08X}', n, len(t.splitlines()), np, sum(sites[x].values()),
                 ' '.join(f'{k}:{v}' for k, v in sites[x].most_common()),
                 ','.join(sorted(reach(x))), ' '.join('(' + ','.join(c) + ')' for c, _ in args[x].most_common(3))))
with open(os.path.join(WORK, 'd3d_map.tsv'), 'w') as f:
    f.write('address\tname\tlines\tparams\tcalls\tcallers\timports\tsample_constant_args\n')
    for r in rows: f.write('\t'.join(map(str, r)) + '\n')
print(f'{len(rows)} Direct3D entry points -> {os.path.join(WORK, "d3d_map.tsv")}')
