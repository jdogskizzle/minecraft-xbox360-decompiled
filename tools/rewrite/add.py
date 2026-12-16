#!/usr/bin/env python3
"""Adds rewritten methods to classes in work/game, from a spec on standard input:

    @@ Class
    == include          lines added after the header's #pragma once
    #include "entity/MobInteraction.h"
    == members          lines added at the top of the class's public: section
        bool travel(float a);    // address 823828F0
    == body             text appended to the class's .cpp

Sections can be left out; several classes can follow each other."""
import os, re, sys
game = os.path.join(os.environ.get('MCX_WORK_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'work'), 'game', 'entity')
for block in re.split(r'(?m)^@@ ', sys.stdin.read())[1:]:
    cls, _, rest = block.partition('\n')
    cls = cls.strip()
    parts = re.split(r'(?m)^== (\w+) *\n', rest)
    sections = dict(zip(parts[1::2], parts[2::2]))
    h = os.path.join(game, cls + '.h')
    s = open(h).read()
    for line in sections.get('include', '').splitlines(True):
        if line not in s: s = s.replace('#pragma once\n', '#pragma once\n' + line, 1)
    if 'members' in sections:
        m = re.search(rf'class {cls}\b[^;{{]*\{{\s*public:\n', s)
        if not m: sys.exit(f'{h}: no public: section for {cls}')
        s = s[:m.end()] + sections['members'] + s[m.end():]
    open(h, 'w').write(s)
    if 'body' in sections:
        with open(os.path.join(game, cls + '.cpp'), 'a') as f: f.write('\n' + sections['body'])
