#!/usr/bin/env python3
"""Signature-aware alignment of a class's new vtable slots with Java Edition's newly declared
virtual methods (declaration order). Anchors (already named slots) must pair with their Java
name; elsewhere a pair scores by whether the slot returns a value like the Java method and by
parameter count (allowing MSVC's hidden result pointer for object returns). Unpaired slots
(4J additions) and Java methods (dropped) cost a gap penalty.

    align_sig.py [--holdout N]   N > 0: hide every Nth anchor and report recovery accuracy
Prints candidate rules: class, slot, name, evidence."""
import collections, os, re, sys
here = os.path.dirname(os.path.abspath(__file__)); root = os.path.dirname(os.path.dirname(here))
sys.path.insert(0, here); sys.path.insert(0, os.path.join(root, 'tools', 'analysis'))
from java_methods import load_classes, STATIC, PRIVATE, SYNTH, BRIDGE
from decomp import functions, signature

J = load_classes(f'{root}/third_party/java/1.14.4/client.jar', f'{root}/third_party/java/1.14.4/client.txt')
def java_new(cls):
    seen = set(); s = J.get(cls, {}).get('super')
    while s in J:
        seen |= {(n, a) for _, n, a in J[s]['methods']}
        s = J[s]['super'] if J[s]['super'] != s else None
    out = []
    for acc, n, args in J.get(cls, {}).get('methods', []):
        if acc & (STATIC | PRIVATE | SYNTH | BRIDGE) or n.startswith('<') or (n, args) in seen: continue
        nargs = len(re.findall(r'\[*(?:[BCDFIJSZ]|L[^;]+;)', args))
        out.append((n, nargs))
    return out
# Java return kind needs the full descriptor: reread with descriptors
import zipfile, struct
def java_returns():
    from java_methods import load_mappings, read_class
    classes, mnames = load_mappings(f'{root}/third_party/java/1.14.4/client.txt')
    ret = {}
    with zipfile.ZipFile(f'{root}/third_party/java/1.14.4/client.jar') as z:
        for e in z.namelist():
            obf = e[:-6].replace('/', '.') if e.endswith('.class') else None
            if obf not in classes: continue
            _, _, ms = read_class(z.read(e))
            simple = classes[obf].split('.')[-1].split('$')[-1]
            for acc, nm, ds in ms:
                ret[(simple, mnames.get((obf, nm, ds[1:ds.index(')')]), nm))] = ds[ds.index(')') + 1:]
    return ret
JRET = java_returns()

size, base = {}, {}
for l in open(f'{root}/work/rtti_classes.tsv'):
    p = l.rstrip('\n').split('\t')
    if p[0] == 'class' or p[3] != '0': continue
    size[p[0]] = int(p[4]); bs = [b.strip() for b in p[1].split(', ') if b.strip()]; base[p[0]] = bs[0] if bs else None
named = collections.defaultdict(dict)
for l in open(f'{root}/symbols/tu75_vslots.tsv'):
    p = l.rstrip('\n').split('\t')
    if l.startswith('#') or len(p) < 3 or p[0] == 'class' or ':' in p[1]: continue
    named[p[0]][int(p[1])] = p[2]
feat = {}
slot_of = {(c, n): s for c, d in named.items() for s, n in d.items()}   # named slots -> their function name
for name, addr, text in functions():
    m = re.match(r'(.+)::vfunc_(\d+)$', name)
    if m: key = (m.group(1), int(m.group(2)))
    elif '::' in name and (name.rsplit('::', 1)[0], name.rsplit('::', 1)[1]) in slot_of:
        c, n = name.rsplit('::', 1); key = (c, slot_of[(c, n)])
    else: continue
    ret, params = signature(text)
    feat[key] = (None if params is None else len(params), bool(re.search(r'return [^;]+;', text)), text.count('\n'))

def align(cls, anchors):
    start = size.get(base.get(cls), 0) if base.get(cls) else 0
    slots = list(range(start, size.get(cls, start)))
    jm = java_new(cls)
    if not slots or not jm: return []
    def score(slot, j):
        jn, jargs = jm[j]
        if slot in anchors: return 50 if anchors[slot] == jn else -1000
        if jn in anchors.values(): return -1000
        f = feat.get((cls, slot))
        if f is None: return 0
        nparams, returns, lines = f
        r = JRET.get((cls, jn), 'V'); jreturns = r != 'V'; obj = r.startswith('L') or r.startswith('[')
        s = 0
        if returns == jreturns: s += 2
        elif obj and not returns: s += 1          # object returned through a hidden pointer
        else: s -= 3
        if nparams is not None:
            if nparams == jargs or (obj and nparams == jargs + 1): s += 2
            else: s -= 2
        return s
    G = -1
    n, m = len(slots), len(jm)
    D = [[0.0] * (m + 1) for _ in range(n + 1)]; B = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1): D[i][0] = D[i - 1][0] + G; B[i][0] = 1
    for j in range(1, m + 1): D[0][j] = D[0][j - 1] + G; B[0][j] = 2
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            opts = (D[i - 1][j - 1] + score(slots[i - 1], j - 1), D[i - 1][j] + G, D[i][j - 1] + G)
            k = max(range(3), key=lambda x: opts[x]); D[i][j] = opts[k]; B[i][j] = k
    pairs = []; i, j = n, m
    while i > 0 and j > 0:
        k = B[i][j]
        if k == 0: pairs.append((slots[i - 1], jm[j - 1][0], score(slots[i - 1], j - 1))); i -= 1; j -= 1
        elif k == 1: i -= 1
        else: j -= 1
    return pairs[::-1]

hold = int(sys.argv[sys.argv.index('--holdout') + 1]) if '--holdout' in sys.argv else 0
right = wrong = 0; out = []
for cls, slots in sorted(named.items()):
    if not java_new(cls): continue
    anchors = {s: n for s, n in slots.items() if n in {x for x, _ in java_new(cls)}}
    hidden = {s: anchors[s] for k, s in enumerate(sorted(anchors)) if hold and k % hold == 1}
    vis = {s: n for s, n in anchors.items() if s not in hidden}
    for slot, jn, sc in align(cls, vis):
        if slot in hidden:
            if jn == hidden[slot]: right += 1
            else: wrong += 1
        elif slot not in slots and sc >= 3:
            out.append(f"{cls}\t{slot}\t{jn}\tsignature-aware alignment with Java 1.14.4 declaration order (score {sc})")
if hold: print(f"holdout: recovered {right} correctly, {wrong} wrongly, of {len(set().union(*[{(c, s) for s in v} for c, v in []])) or right + wrong} aligned hidden anchors")
else:
    print('\n'.join(out)); print(f"# {len(out)} candidates", file=sys.stderr)
