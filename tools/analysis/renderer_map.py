#!/usr/bin/env python3
"""Profile 4J's Renderer (the console implementation of C4JRender) for the PC graphics layer:
for every vtable slot, its address, size, how often the game calls it (through the global
instance's vtable, RENDER_GLOBALS), its parameters, and what it touches. Writes
work/renderer_map.tsv. Output is derived from the decompile and stays in work/."""
import os, sys, re, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decomp import functions, WORK

# the global Renderer instance pointer (TU75: set by Renderer::Renderer), and its copy
RENDER_GLOBALS = ('DAT_82ce4d40', 'DAT_82ce4d18')
vcall = re.compile(r'\*\(code \*\*\)\(\*(?:\(int \*\))?(?:%s) \+ (0x[0-9a-f]+)\)|\(\*\*\(code \*\*\)\*?(?:%s)\)'
                   % ('|'.join(RENDER_GLOBALS), '|'.join(RENDER_GLOBALS)))
F = {}
calls = collections.Counter()
for n, a, t in functions():
    F[n] = (a, t)
    for off in vcall.findall(t): calls[f'vfunc_{int(off, 16) // 4 if off else 0}'] += 1
rows = []
for n, (a, t) in F.items():
    m = re.fullmatch(r'Renderer::vfunc_(\d+)', n)
    if not m: continue
    slot = int(m.group(1))
    sig = t[t.find('Renderer::vfunc_'):t.find('{')].split('(', 1)[1].rsplit(')', 1)[0].replace('\n', ' ')
    nparams = 0 if sig.strip() in ('void', '') else sig.count(',') + 1
    body = t.split('{', 1)[1] if '{' in t else ''
    inner = sorted(set(re.findall(r'Renderer::vfunc_(\d+)\(', body)))
    imports = sorted(set(re.findall(r'\b(Vd\w+|Ke\w+|Nt\w+|XGraphics\w*|XGSetTexture\w*)\(', body)))
    floats = sorted(set(re.findall(r'\b\d+\.\d+\b', body)))[:4]
    rows.append((slot, a, len(t.splitlines()), calls.get(f'vfunc_{slot}', 0), nparams,
                 ','.join(inner), ','.join(imports), ','.join(floats), re.sub(r'\s+', ' ', sig)[:90]))
rows.sort()
out = os.path.join(WORK, 'renderer_map.tsv')
with open(out, 'w') as f:
    f.write('slot\taddress\tlines\tcallers\tparams\tcalls_slots\timports\tfloats\tsignature\n')
    for r in rows: f.write('\t'.join(map(str, r)) + '\n')
print(f'{len(rows)} slots -> {out}; called from game code: {sum(1 for r in rows if r[3])}')
