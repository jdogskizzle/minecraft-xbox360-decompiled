#!/usr/bin/env python3
"""Counts how much of the game exists as readable C++ in work/game (counts and names only).

A class is *complete* when every function the game has for it is rewritten: constructors, destructors and
the `create` factory are not counted yet (nothing rewrites them), but every other function of the class is,
named or not. A function is rewritten when the generated glue hooks it (work/recomp/gen/game/glue/, made by
tools/bind/bind.py from the class sources).

    rewrite_stats.py     prints the table"""
import collections, glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import ROOT, WORK, functions, library
from match import Hierarchy
sys.path.insert(0, HERE)
import categories

# the same systems, in the same order, as the source tree (tools/export/build_tree.py): the first whose family holds a class
# wins. Classes of no family are sorted by categories.py
SYSTEMS = [('Entities and mobs', 'Entity'), ('AI goals', 'Ai'), ('Block states', 'States'), ('Blocks', 'Block'),
           ('Block entities', 'BlockEntity'), ('Items', 'Item'), ('World generation', 'WorldGen'), ('World', 'World'),
           ('Storage', 'Storage'), ('Network', 'Network'), ('Menus', 'Menus'), ('Rendering', 'Rendering'), ('Rules', 'Rules')]
OTHER = 'Everything else'


def scopes(name):
    """the parts of a name split at :: outside <>"""
    out, depth, cur, i = [], 0, '', 0
    while i < len(name):
        c = name[i]
        depth += (c == '<') - (c == '>')
        if name.startswith('::', i) and depth == 0:
            out.append(cur); cur = ''; i += 2; continue
        cur += c; i += 1
    out.append(cur)
    return out


def rewritten():
    folder = os.path.join(WORK, 'recomp', 'gen', 'game', 'glue')
    if not os.path.isdir(folder):
        sys.exit('no generated glue: run tools/recomp/build_runtime.sh first')
    text = ''.join(open(os.path.join(folder, n)).read() for n in sorted(os.listdir(folder)) if n.endswith('.cpp'))
    return {m.group(1).upper() for m in re.finditer(r'MCX_OVERRIDE(?:_BEHIND)?\(mod_\w+, ([0-9A-Fa-f]{8}),', text)}


def counted():
    """{class: [(method, address)]} of the functions that count, and how many constructors and the like do not"""
    methods, skipped = collections.defaultdict(list), 0
    for name, address, _ in functions():
        if library(address): continue
        parts = scopes(name)
        if len(parts) < 2 or parts[0] in ('std', 'stdext', '_') or parts[0].startswith('switchD'): continue
        cls, method = '::'.join(parts[:-1]), parts[-1]
        short = re.sub(r'<.*', '', parts[-2])
        if method == short or method.startswith('~') or method == 'create' or method.endswith('_deleting'):
            skipped += 1
            continue
        methods[cls].append((method, address.upper()))
    return methods, skipped


def whole_game():
    """(rewritten, all) functions of the game's own code, whether or not they have a name or a class"""
    addresses = set()
    for path in glob.glob(os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')):
        addresses |= set(re.findall(r'^PPC_FUNC_IMPL\(__imp__sub_([0-9A-F]{8})\)', open(path).read(), re.M))
    game, done = {a for a in addresses if not library(a)}, rewritten()
    return len(game & done), len(game)


def outside_families(hierarchy):
    """{class: system} for the classes of no family, as categories.py sorts them"""
    inside = set().union(*(hierarchy.members(group) for _, group in SYSTEMS))
    return {cls: categories.category(cls, hierarchy.chain(cls)) or OTHER for cls in counted()[0] if cls not in inside}


def stats():
    done = rewritten()
    h = Hierarchy()
    members = [(label, h.members(group)) for label, group in SYSTEMS]
    methods, skipped = counted()
    outside = outside_families(h)
    systems = collections.OrderedDict((label, {'classes': 0, 'complete': 0, 'partial': 0, 'done': 0, 'total': 0}) for label, _ in SYSTEMS)
    for label in categories.EXTRA + [OTHER]: systems[label] = {'classes': 0, 'complete': 0, 'partial': 0, 'done': 0, 'total': 0}
    near = []
    for cls, ms in methods.items():
        label = outside.get(cls) or next(l for l, group in members if cls in group)
        s = systems[label]
        finished = sum(1 for _, a in ms if a in done)
        s['classes'] += 1; s['total'] += len(ms); s['done'] += finished
        if finished == len(ms): s['complete'] += 1
        elif finished: s['partial'] += 1
        if 0 < finished < len(ms): near.append((len(ms) - finished, -len(ms), cls, finished, len(ms),
                                                 sorted(m for m, a in ms if a not in done)))
    near.sort()
    return {'systems': systems, 'skipped': skipped, 'rewritten': len(done),
            'near': [(cls, f, t, left) for _, _, cls, f, t, left in near[:12]]}


if __name__ == '__main__':
    r = stats()
    for label, s in r['systems'].items():
        print(f'{label:20} {s["complete"]:4} of {s["classes"]:4} classes complete, {s["partial"]:4} partly; {s["done"]:5} of {s["total"]:6} functions rewritten')
    print(f'{r["skipped"]} constructors, destructors and factories are not counted; {r["rewritten"]} functions hooked in all')
    for cls, f, t, left in r['near']: print(f'  nearest: {cls} {f}/{t}, left: {", ".join(left[:5])}')
