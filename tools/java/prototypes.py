#!/usr/bin/env python3
"""Generate function prototypes for named virtual methods from Java Edition descriptors.
For each slot named in symbols/tu75_vslots.tsv whose class declares that method in Java, emit
return and parameter types, but only where the decompiler's own parameter count agrees:
equal (value or pointer returned in r3) or one more (object returned through MSVC's hidden
result pointer, which becomes the first parameter and the return type void). Classes that
derive (directly or not) from enable_shared_from_this are shared_ptr-managed: their objects
are typed shared_ptr<T> * (results and parameters, passed by reference); other console-edition
classes are plain T *; anything else is void *.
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
# classes managed by shared_ptr: they (or an ancestor) derive from enable_shared_from_this
_bases = collections.defaultdict(set)
for _l in open(f'{root}/work/rtti_classes.tsv'):
    _p = _l.rstrip('\n').split('\t')
    if _p[0] != 'class': _bases[_p[0]] |= {b.strip() for b in _p[1].split(', ') if b.strip()}
def _shared(c, d=0):
    return d < 40 and any(b.startswith('std::tr1::enable_shared_from_this<') or _shared(b, d + 1) for b in _bases.get(c, ()))
shared = {c for c in lce if _shared(c)}
rev = {v.split('.')[-1].split('$')[-1]: k for k, v in classes.items()}
PRIM = {'Z': 'bool', 'B': 'char', 'C': 'ushort', 'S': 'short', 'I': 'int', 'J': 'longlong', 'F': 'float', 'D': 'double', 'V': 'void'}
def lce_class(t):
    if not t.startswith('L'): return None
    simple = classes.get(t[1:-1].replace('/', '.'), '').split('.')[-1].split('$')[-1]
    return simple if simple in lce else None
def ctype(t, is_return):
    if t in PRIM: return PRIM[t]
    c = lce_class(t)
    if c in shared: return f'shared_ptr<{c}> *'   # shared_ptr passed by reference to a copy
    if c: return c + ' *'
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
    if n == len(args):
        rc = lce_class(r)
        if rc in shared: skipped['shared_ptr returned in registers?'] += 1; continue
        rt = ctype(r, True); pt = jt
    elif n == len(args) + 1 and (r.startswith('L') or r.startswith('[')):
        rc = lce_class(r); rt = 'void'
        pt = [f'shared_ptr<{rc}> *' if rc in shared else 'void *'] + jt   # hidden result pointer
    else: skipped['parameter count disagrees'] += 1; continue
    out.append(f"{cls}\t{meth}\t{rt}\t{','.join(pt)}")
open(f'{root}/work/prototypes.tsv', 'w').write('\n'.join(out) + '\n')
print(f"prototypes: {len(out)} ({len(shared)} shared_ptr-managed classes); skipped: {dict(skipped)}")
