#!/usr/bin/env python3
"""Infer class field types from the decompiled output and write work/field_types.tsv
(class, field offset, type):
  - constructors: a field assigned a value produced by X::X(...) in the same constructor is X *
  - shared_ptr results: a field whose address is passed as the hidden result of a method whose
    prototype (work/prototypes.tsv) returns shared_ptr<T> is shared_ptr<T>
Conflicting evidence for the same (class, offset) drops it."""
import os, sys, re, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decomp import functions, WORK

hidden = {}   # method name -> shared_ptr<T> * (hidden result type)
pt = os.path.join(WORK, 'prototypes.tsv')
if os.path.exists(pt):
    for l in open(pt):
        c, m, r, ps = (l.rstrip('\n').split('\t') + [''])[:4]
        first = ps.split(',')[0] if ps else ''
        if r == 'void' and first.startswith('shared_ptr<'): hidden[m] = first
ev = collections.defaultdict(collections.Counter)
for name, addr, text in functions():
    if '::' not in name: continue
    cls, meth = name.rsplit('::', 1)
    body = text.split('{', 1)[1] if '{' in text else ''
    if meth == cls.split('::')[-1]:   # constructor
        made = {}
        for v, x in re.findall(r'\b(\w+) = (?:\(\w+ \*\))?(\w+)::\2\(', body): made[v] = x
        for off, v in re.findall(r'(?:\*\([\w ]+\*\)&)?\(?this->field_0x([0-9a-f]+)\)? = (?:\([\w ]+\*?\))?(\w+);', body):
            if v in made: ev[(cls, int(off, 16))][made[v] + ' *'] += 1
        for off, x in re.findall(r'(?:\*\([\w ]+\*\)&)?\(?this->field_0x([0-9a-f]+)\)? = (?:\([\w ]+\*?\))?(\w+)::\2\(', body):
            ev[(cls, int(off, 16))][x + ' *'] += 1
    for m, off in re.findall(r'(?:->vtbl->|::)(\w+)\)?\(\s*[^,;()]*,\s*(?:\([^)]*\))?&this->field_0x([0-9a-f]+)', body):
        if m in hidden: ev[(cls, int(off, 16))][hidden[m].rstrip(' *')] += 1
out = []
for (cls, off), c in sorted(ev.items()):
    if len(c) == 1: out.append(f"{cls}\t{off}\t{next(iter(c))}")
open(os.path.join(WORK, 'field_types.tsv'), 'w').write('\n'.join(out) + '\n')
kinds = collections.Counter('shared_ptr' if 'shared_ptr' in l else 'pointer' for l in out)
print(f"field types: {len(out)} ({dict(kinds)}); conflicting dropped: {sum(1 for c in ev.values() if len(c) > 1)}")
