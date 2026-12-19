#!/usr/bin/env python3
"""Rename file-local wrappers that a new member's name would hide.
usage: rename_clashes.py spec-file src-dir   (reads `// address` member names from the spec)"""
import re, sys, pathlib
spec, root = sys.argv[1], pathlib.Path(sys.argv[2])
cls = re.search(r'^@@ (\w+)', open(spec).read(), re.M).group(1)
names = set(re.findall(r'(\w+)\([^)]*\);\s*// address', open(spec).read()))
for path in root.rglob('*.cpp'):
    if path.name == cls + '.cpp': continue
    text = path.read_text(); orig = text
    for n in names:
        if re.search(r'> %s\{\}' % n, text):
            text = re.sub(r'(?<![:\w.>])%s(?=\(\w|\{\})' % n, n + 'Call', text)
            text = re.sub(r'> %s\{\}' % n, '> %sCall{}' % n, text)
    if text != orig:
        path.write_text(text); print('renamed in', path)
