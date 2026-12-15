#!/usr/bin/env python3
"""Put the reading results of a family into the symbol database: high and medium confidence
names only, each noting how it was found. Names in that family that rested only on the Java
declaration order are removed (reading the code showed about half of them wrong).

    apply.py FAMILY     reads work/naming/<family>/{key.json,out/*.tsv}"""
import collections, glob, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import ROOT, WORK
from match import Hierarchy

ORDER_ONLY = re.compile(r'alignment|declaration order')
IDENTIFIER = re.compile(r'^~?[A-Za-z_]\w*$')


def answers(path_glob):
    for path in glob.glob(path_glob):
        for line in open(path):
            p = line.rstrip('\n').split('\t')
            if len(p) >= 4:
                yield p[0], p[1].strip(), p[2].strip()


def main():
    root = sys.argv[1]
    base = os.path.join(WORK, 'naming', root)
    key = json.load(open(os.path.join(base, 'key.json')))
    classes = Hierarchy().members(root)
    slots_path = os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')
    symbols_path = os.path.join(ROOT, 'symbols', 'tu75.tsv')

    kept, removed, have = [], 0, set()
    for line in open(slots_path).read().split('\n'):
        p = line.split('\t')
        if not line.startswith('#') and len(p) >= 4 and p[0] in classes and ORDER_ONLY.search(p[3]):
            removed += 1
            continue
        if len(p) >= 3 and p[1].isdigit():
            have.add((p[0], int(p[1])))
        kept.append(line)

    slots, functions = [], []
    for uid, name, confidence in answers(os.path.join(base, 'out', 'agent_*.tsv')):
        row = key.get(uid)
        if not row or row['truth'] or confidence not in ('high', 'medium') or not IDENTIFIER.match(name):
            continue
        note = f'read from the code ({confidence} confidence)' + ('; the Java matcher agrees' if row['matcher'] == name else '')
        k = row['key']
        if k[0] == 'slot' and (k[1], k[2]) not in have:
            slots.append((k[1], k[2], name, note))
        elif k[0] == 'function':
            functions.append((k[2].upper(), f'{k[1]}::{name}', note))

    known = {line.split('\t')[0].upper() for line in open(symbols_path) if not line.startswith('#')}
    for address, name, confidence in answers(os.path.join(base, 'out', 'loose_*.tsv')):
        address = address.upper()
        parts = name.split('::')
        if confidence not in ('high', 'medium') or not 1 <= len(parts) <= 3 or not all(IDENTIFIER.match(p) for p in parts):
            continue
        functions.append((address, name, f'read from the code ({confidence} confidence); class seen at run time'))

    text = '\n'.join(kept).rstrip('\n')
    text += ''.join(f'\n{c}\t{n}\t{name}\t{note}' for c, n, name, note in sorted(slots)) + '\n'
    open(slots_path, 'w').write(text)
    added = [f for f in sorted(set(functions)) if f[0] not in known]
    with open(symbols_path, 'a') as out:
        out.writelines(f'{a}\tfunc\t{name}\t\t{note}\n' for a, name, note in added)
    print(f'{len(slots)} slot names and {len(added)} function names added; {removed} unverified order-only names removed')


if __name__ == '__main__':
    main()
