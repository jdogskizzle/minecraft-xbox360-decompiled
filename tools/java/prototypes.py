#!/usr/bin/env python3
"""Generate function prototypes for named virtual methods from Java Edition descriptors.
For each slot named in symbols/tu75_vslots.tsv whose class declares that method in Java, emit
return and parameter types, but only where the decompiler's own parameter count agrees:
equal (value or pointer returned in r3) or one more (object returned through MSVC's hidden
result pointer, which becomes the first parameter and the return type void). Object
parameters stay generic pointers (the console edition passes many as shared_ptr); object
returns become a pointer to the matching class when the console edition has one.
Writes work/prototypes.tsv: class, name, return type, parameter types (comma separated)."""
import collections, os, re, sys, zipfile
here = os.path.dirname(os.path.abspath(__file__)); root = os.path.dirname(os.path.dirname(here))
sys.path.insert(0, here); sys.path.insert(0, os.path.join(root, 'tools', 'analysis'))
from java_methods import load_mappings, read_class, STATIC, PRIVATE, SYNTH, BRIDGE
from decomp import functions, signature
ver = '1.14.4'
classes, mnames = load_mappings(f'{root}/third_party/java/{ver}/client.txt')
desc = {}   # (simple class, method) -> descriptor of its first non-synthetic declaration
with zipfile.ZipFile(f'{root}/third_party/java/{ver}/client.jar') as z:
    for e in z.namelist():
        obf = e[:-6].replace('/', '.') if e.endswith('.class') else None
        if obf not in classes: continue
        _, _, ms = read_class(z.read(e))
        simple = classes[obf].split('.')[-1].split('$')[-1]
        for acc, nm, ds in ms:
            if acc & (STATIC | PRIVATE | SYNTH | BRIDGE): continue
            desc.setdefault((simple, mnames.get((obf, nm, ds[1:ds.index(')')]), nm)), ds)
lce = {l.split('\t')[0] for l in open(f'{root}/work/rtti_classes.tsv')}
rev = {v.split('.')[-1].split('$')[-1]: k for k, v in classes.items()}
PRIM = {'Z': 'bool', 'B': 'char', 'C': 'ushort', 'S': 'short', 'I': 'int', 'J': 'longlong', 'F': 'float', 'D': 'double', 'V': 'void'}
def ctype(t, is_return):
    if t in PRIM: return PRIM[t]
    if t.startswith('L') and is_return:
        named = classes.get(t[1:-1].replace('/', '.'), '')
        simple = named.split('.')[-1].split('$')[-1]
        if simple in lce: return simple + ' *'
    return 'void *'
def split_args(a): return re.findall(r'\[*(?:[BCDFIJSZ]|L[^;]+;)', a)
rules = []
for l in open(f'{root}/symbols/tu75_vslots.tsv'):
    p = l.rstrip('\n').split('\t')
    if l.startswith('#') or len(p) < 3 or p[0] == 'class' or ':' in p[1]: continue
    rules.append((p[0], p[2]))
inferred = {}
for name, addr, text in functions():
    if '::' not in name: continue
    ret, params = signature(text)
    if params is not None: inferred.setdefault(name, len(params))
out = []; skipped = collections.Counter()
for cls, meth in rules:
    d = desc.get((cls, meth))
    if not d: skipped['not in Java'] += 1; continue
    args = split_args(d[1:d.index(')')]); r = d[d.index(')') + 1:]
    n = inferred.get(f'{cls}::{meth}')
    if n is None: skipped['no inferred count'] += 1; continue
    jt = [ctype(a, False) for a in args]
    if n == len(args): rt = ctype(r, True); pt = jt
    elif n == len(args) + 1 and (r.startswith('L') or r.startswith('[')): rt = 'void'; pt = ['void *'] + jt
    else: skipped['parameter count disagrees'] += 1; continue
    out.append(f"{cls}\t{meth}\t{rt}\t{','.join(pt)}")
open(f'{root}/work/prototypes.tsv', 'w').write('\n'.join(out) + '\n')
print(f"prototypes: {len(out)}; skipped: {dict(skipped)}")
