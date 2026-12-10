#!/usr/bin/env python3
"""Pair each key a load routine reads with the vtable slot it calls next (the setter), across
all load / readAdditionalSaveData / loadSaveData functions, or the named ones.

    load_trace.py [FUNCTION ...]"""
import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collections, re, sys
from decomp import functions, string_at

names = set(sys.argv[1:])
agg = collections.defaultdict(lambda: collections.defaultdict(set))
for name, _, text in functions():
    if names and name not in names: continue
    if not names and not re.search(r'::(load|readAdditionalSaveData|loadSaveData)$', name): continue
    key = None; read = False
    for line in text.split('\n'):
        for k in re.findall(r'0xffffffff(820[0-9a-f]{5})', line):
            s = string_at(int(k, 16))
            if s and s[0].isalpha() and len(s) > 1: key, read = s, False
        if key and re.search(r'CompoundTag::(get\w+|contains\w*)\(', line): read = True
        v = re.search(r'\(\*\*\(code \*\*\)\((?:\*\w+|\w+) \+ (0x[0-9a-f]+)\)\)', line)
        if v and key and read:
            agg[int(v.group(1), 16) // 4][key].add(name.rsplit('::', 1)[0]); key = None
for slot, keys in sorted(agg.items()):
    print(slot, '; '.join(f"{k}: {','.join(sorted(c)[:3])}" for k, c in keys.items()))
