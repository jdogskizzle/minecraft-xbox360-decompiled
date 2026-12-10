#!/usr/bin/env python3
"""Gap-fill vtable slot names from Java Edition's declaration order. For each class, take named
slots (anchors) that also exist in Java; between two consecutive anchors whose slot distance
equals their Java index distance, every slot in between maps one-to-one to the Java methods in
between. Prints candidate rules (class, slot, name, reason) for symbols/tu75_vslots.tsv.

    align.py [--version 1.14.4] [--min-gap 1]"""
import collections, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from java_methods import load_classes, new_virtuals
root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ver = sys.argv[sys.argv.index('--version') + 1] if '--version' in sys.argv else '1.14.4'
J = load_classes(f'{root}/third_party/java/{ver}/client.jar', f'{root}/third_party/java/{ver}/client.txt')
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
out = []
for cls, slots in sorted(named.items()):
    jv = new_virtuals(J, cls)
    if not jv: continue
    start = size.get(base.get(cls), 0) if base.get(cls) else 0
    anchors = sorted((s, jv.index(n)) for s, n in slots.items() if n in jv)
    for (s1, j1), (s2, j2) in zip(anchors, anchors[1:]):
        if s2 - s1 != j2 - j1 or s2 - s1 < 2: continue
        for k in range(1, s2 - s1):
            slot, name = s1 + k, jv[j1 + k]
            if slot not in slots:
                out.append((cls, slot, name, f"between anchors {slots[s1]} (slot {s1}) and {slots[s2]} (slot {s2}), same distance in Java {ver}"))
for cls, slot, name, why in out: print(f"{cls}\t{slot}\t{name}\t{why}")
print(f"# {len(out)} candidate slot names", file=sys.stderr)
