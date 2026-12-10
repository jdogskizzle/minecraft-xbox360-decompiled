#!/usr/bin/env python3
"""For a function that stores registered objects in globals by name (sound, block, item, ...
holders), print symbol-database label rows: global address, kind label, PREFIX::name.

    holder_map.py ADDRESS PREFIX >> symbols/tu75.tsv  (review first)"""
import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import re, sys
from decomp import functions, string_at

addr, prefix = sys.argv[1].lower(), sys.argv[2]
for name, a, text in functions():
    if a != addr: continue
    lines = [l.strip() for l in text.split('\n')]
    seen = set()
    for i, l in enumerate(lines):
        m = re.search(r'0xffffffff(8[0-9a-f]{7})', l)
        s = string_at(int(m.group(1), 16)) if m else None
        if not s or not re.fullmatch(r'[a-z0-9_.]+', s): continue
        for j in range(i + 1, min(i + 9, len(lines))):
            d = re.match(r'_?DAT_([0-9a-f]{8}) = ', lines[j])
            if d:
                g = d.group(1).upper()
                if g not in seen:
                    seen.add(g)
                    print(f"{g}\tlabel\t{prefix}::{re.sub(r'[^A-Za-z0-9_]', '_', s)}\t\t\"{s}\", stored by {name}.")
                break
            if re.search(r'0xffffffff8[0-9a-f]{7}', lines[j]): break
    print(f"# {len(seen)} labels from {name}", file=sys.stderr)
