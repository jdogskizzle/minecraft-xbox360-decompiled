#!/usr/bin/env python3
"""Remove old declarations (no address comment) in a class of game.h that a new declaration (with one) duplicates.
usage: dedupe_decls.py game.h ClassName"""
import re, sys
path, cls = sys.argv[1], sys.argv[2]
lines = open(path).read().split('\n')
start = next(i for i, l in enumerate(lines) if re.match(r'class %s\b.*\{' % cls, l))
end = next(i for i in range(start, len(lines)) if lines[i].startswith('};'))
decl = re.compile(r'^\s+(?:virtual\s+|static\s+)?[\w:\*&<> ]+?\s+\**(\w+)\(([^)]*)\);')
def argc(a): return 0 if not a.strip() else a.count(',') + 1
keys = set()
for i in range(start, end):
    m = decl.match(lines[i])
    if m and '// address' in lines[i]: keys.add((m.group(1), argc(m.group(2))))
drop = []
for i in range(start, end):
    m = decl.match(lines[i])
    if m and '// address' not in lines[i] and (m.group(1), argc(m.group(2))) in keys: drop.append(i)
for i in reversed(drop): print('removed:', lines[i].strip()); del lines[i]
open(path, 'w').write('\n'.join(lines))
