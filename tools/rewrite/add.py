#!/usr/bin/env python3
"""Adds rewritten methods to classes in work/game, from a spec on standard input:

    @@ Class
    == include          lines added after the header's #pragma once
    #include "entity/MobInteraction.h"
    == members          lines added at the top of the class's public: section
        bool travel(float a);    // address 823828F0
    == body             text appended to the class's .cpp

Sections can be left out; several classes can follow each other. A class is found wherever it sits in
headers/ and src/ (see layout.py); an include may name a header by its folder or just its file name."""
import os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout
index = layout.header_index()
rel = {n: os.path.relpath(p, layout.HEADERS).replace(os.sep, '/') for n, p in index.items()}


def include_line(line):
    m = re.match(r'\s*#include "((?:\w+/)*(\w+)\.h)"', line)
    return f'#include "{rel[m.group(2)]}"\n' if m and m.group(2) in rel else line


for block in re.split(r'(?m)^@@ ', sys.stdin.read())[1:]:
    cls, _, rest = block.partition('\n')
    cls = cls.strip()
    parts = re.split(r'(?m)^== (\w+) *\n', rest)
    sections = dict(zip(parts[1::2], parts[2::2]))
    h = index.get(cls)
    builtin = False
    if not h and re.search(rf'(?m)^class {cls}\b[^;{{]*\{{', open(os.path.join(layout.HEADERS, 'game.h')).read()):
        h, builtin = os.path.join(layout.HEADERS, 'game.h'), True      # a class the shared game.h declares
    if not h:       # a class nothing has declared yet: create its header (and its bases'), then lay the files out
        import emit
        h = emit.header_of(cls)
        index = layout.header_index()
    if not h: sys.exit(f'{cls}: no header in {layout.HEADERS}')
    s = open(h).read()
    source_only = ''        # includes of helpers that every header must not see (their names would clash with a source's own)
    for line in sections.get('include', '').splitlines(True):
        line = include_line(line)
        if 'common/Memory.h' in line: source_only += line; continue
        if line not in s: s = s.replace('#pragma once\n', '#pragma once\n' + line, 1)
    if 'members' in sections:
        m = re.search(rf'class {cls}\b[^;{{]*\{{[^\n]*\n\s*public:\n', s)
        if not m: sys.exit(f'{h}: no public: section for {cls}')
        s = s[:m.end()] + sections['members'] + s[m.end():]
    open(h, 'w').write(s)
    if 'body' in sections:
        folder = {'Mob': 'entity/livingentity/mob', 'LivingEntity': 'entity/livingentity', 'Entity': 'entity'}.get(cls) or layout.plan().get(cls, 'entity')
        source = layout.locate_source(cls) or (os.path.join(layout.SRC, folder, cls + '.cpp') if builtin else None) or os.path.join(os.path.dirname(h).replace(layout.HEADERS, layout.SRC), cls + '.cpp')
        fresh = not os.path.exists(source)
        os.makedirs(os.path.dirname(source), exist_ok=True)
        head = '#include "game.h"\n' if builtin else '#include "%s"\n' % os.path.relpath(h, layout.HEADERS).replace(os.sep, '/')
        with open(source, 'a') as f: f.write(('// Written from the game'"'"'s code.\n' + head if fresh else '') + '\n' + source_only + sections['body'])

# the new code keeps no bare numbers: name its function addresses, virtual slots, field offsets and data addresses now
# (see tidy.py); `tidy.py --check` and check.sh stop anything left
import subprocess as _subprocess
_subprocess.run([sys.executable, '-I', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tidy.py')], check=False)
