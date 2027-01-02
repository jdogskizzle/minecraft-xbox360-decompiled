#!/usr/bin/env python3
"""Gives every function of the game that no rewritten class has a home: the class whose source file it most likely came from.

    homes.py            writes work/homes.tsv (address, class, name, member or loose, why) and prints how many there are of each kind

The executable does not say where a function without a class belongs, but there are signs of it: its only callers are one class's, or
the functions next to it in memory (the linker keeps those of a source file together). A function that already has a class's name
(constructors, destructors, factories) stays with that class. What starts or ends the game's global objects goes to GlobalObjects*."""
import bisect, collections, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
for d in ('.', '../analysis', '../java', '../site'): sys.path.insert(0, os.path.join(HERE, d))
import layout
from decomp import WORK, functions, library
from machine import Machine, save_helper
from rewrite_stats import rewritten, scopes
from write_family import identifier

OUT = os.path.join(WORK, 'homes.tsv')
GLOBALS_PER_FILE = 200                 # functions that start or end global objects in one source file
ROUNDS = 6                             # how often a home is handed on from callers to what they call


def class_of(name):
    """the class in a function's name, or None"""
    parts = scopes(name)
    if len(parts) < 2 or parts[0] in ('std', 'stdext', '_') or parts[0].startswith('switchD'): return None
    return '::'.join(parts[:-1])


def targets(lines):
    """the functions a function calls or goes on to"""
    for line in lines:
        m = re.match(r'bl? 0x([0-9a-f]{8})$', line)
        if m and not save_helper(int(m[1], 16)): yield int(m[1], 16)


def homes():
    """{address: (class, name, kind, why)} for everything that is left"""
    machine, known = Machine(), layout.header_index()
    names = {int(a, 16): n for n, a, _ in functions()}
    done = {int(a, 16) for a in rewritten()}
    game = [a for a in sorted(machine.lines) if not library(f'{a:08X}') and not save_helper(a)]
    callers = collections.defaultdict(set)
    for a in game:
        for t in targets(machine.lines[a]): callers[t].add(a)
    home = {a: c for a in game for c in [class_of(names.get(a, ''))] if c and identifier(c) in known}
    settled = sorted(home)
    left, out, places = [a for a in game if a not in done], {}, 0
    for a in left:
        name = names.get(a, '')
        if class_of(name): out[a] = class_of(name), scopes(name)[-1], 'member', 'name'
        elif re.match(r'global(Initializer|Destructor)', name):
            out[a] = f'GlobalObjects{places // GLOBALS_PER_FILE + 1}', name, 'loose', 'global'; places += 1
    for _ in range(ROUNDS):                              # one class's callers only
        new = {}
        for a in left:
            if a in out: continue
            found = {home.get(c) for c in callers[a]} - {None}
            if len(found) == 1 and all(c in home for c in callers[a]): new[a] = found.pop()
        if not new: break
        for a, c in new.items(): out[a] = c, names.get(a, ''), 'loose', 'callers'; home[a] = c
    for a in left:
        if a in out: continue
        i = bisect.bisect(settled, a)
        near = [settled[j] for j in (i - 1, i) if 0 <= j < len(settled)]
        votes = collections.Counter(home[c] for c in callers[a] if c in home)
        around = sorted(near, key=lambda b: (-votes[home[b]], abs(b - a)))
        out[a] = home[around[0]], names.get(a, ''), 'loose', 'between' if len({home[b] for b in near}) == 1 else 'nearest'
    return out


def read():
    """[(address, class, name, member?)] as written by the last run"""
    rows = (l.rstrip('\n').split('\t') for l in open(OUT))
    return [(int(r[0], 16), r[1], r[2], r[3] == 'member') for r in rows]


if __name__ == '__main__':
    found = homes()
    with open(OUT, 'w') as f: f.writelines(f'{a:08X}\t' + '\t'.join(row) + '\n' for a, row in sorted(found.items()))
    print(len(found), 'functions left;', dict(collections.Counter(r[3] for r in found.values())))
    print('most in one class:', collections.Counter(r[0] for r in found.values()).most_common(12))
