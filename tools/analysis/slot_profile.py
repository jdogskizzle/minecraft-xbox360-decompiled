#!/usr/bin/env python3
"""Profile a class family's virtual slots: implementations, length, signatures, constant and
string returns. Use to find a slot's role before naming it in symbols/tu75_vslots.tsv.

    slot_profile.py BASE [SLOT ...] [--min N]"""
import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collections, re, sys
from decomp import functions, family, signature, string_at

args = [a for a in sys.argv[1:] if not a.startswith('--')]
minimum = int(sys.argv[sys.argv.index('--min') + 1]) if '--min' in sys.argv else 5
base, wanted = args[0], {int(s) for s in args[1:] if s.isdigit()}
fam = family(base)
st = collections.defaultdict(lambda: {'n': 0, 'lines': 0, 'params': collections.Counter(), 'ret': collections.Counter(),
                                      'consts': collections.Counter(), 'strings': collections.Counter()})
for name, _, text in functions():
    m = re.match(r'(.+)::vfunc_(\d+)$', name)
    if not m or m.group(1) not in fam: continue
    slot = int(m.group(2))
    if wanted and slot not in wanted: continue
    s = st[slot]; s['n'] += 1; s['lines'] += text.count('\n')
    ret, params = signature(text)
    if params is not None: s['params'][len(params)] += 1; s['ret'][ret] += 1
    rs = re.findall(r'return ([^;]+);', text)
    if len(rs) == 1 and re.fullmatch(r'0x[0-9a-f]+|\d+', rs[0].strip()): s['consts'][rs[0].strip()] += 1
    for a in re.findall(r'0xffffffff(8[0-9a-f]{7})', text):
        v = string_at(int(a, 16))
        if v: s['strings'][v] += 1
for slot in sorted(st):
    s = st[slot]
    if s['n'] < minimum and not wanted: continue
    print(f"slot {slot}: impls={s['n']} lines={s['lines'] // s['n']} params={s['params'].most_common(2)} "
          f"ret={s['ret'].most_common(2)} consts={s['consts'].most_common(4)} strings={s['strings'].most_common(3)}")
