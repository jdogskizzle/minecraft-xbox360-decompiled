#!/usr/bin/env python3
"""Fix sound labels that were named after the wrong event. The game registers a mob's hurt and
death sounds under similar names, so the symbol file has two "..._hurt" labels where one is the
death sound. The source in work/game shows which label each getter returns, so a label returned
by getDeathSound is renamed ..._death and the other ..._hurt (symbol file and source together).

    sound_labels.py"""
import glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import ROOT, WORK

GAME = os.path.join(WORK, 'game')


def main():
    symbols = os.path.join(ROOT, 'symbols', 'tu75.tsv')
    lines = open(symbols).read().split('\n')
    address_of = {}
    for line in lines:
        p = line.split('\t')
        if len(p) >= 3 and p[1] == 'label' and p[2].startswith('SoundEvents::'): address_of[p[2][13:]] = p[0]
    # the generated member names add _2, _3 to repeated labels in file order
    members, seen = {}, {}
    for line in lines:
        p = line.split('\t')
        if len(p) >= 3 and p[1] == 'label' and p[2].startswith('SoundEvents::'):
            base = re.sub(r'\W+', '_', p[2][13:])
            seen[base] = seen.get(base, 0) + 1
            members[base if seen[base] == 1 else f'{base}_{seen[base]}'] = p[0]
    returns = {}                                    # (getter, member) found in the source
    for path in glob.glob(os.path.join(GAME, '**', '*.cpp'), recursive=True):
        for m in re.finditer(r'SoundEvent\* (\w+)::(getDeathSound|getHurtSound)\(\) \{\n    return SoundEvents::(\w+);', open(path).read()):
            returns[m.group(2), m.group(3)] = members.get(m.group(3))
    rename = {}                                     # address -> new label
    taken = set(members)
    for (getter, member), address in sorted(returns.items()):
        if not address: continue
        base = re.sub(r'_(hurt|death)(_\d+)?$', '', member)
        want = f'{base}_{"death" if getter == "getDeathSound" else "hurt"}'
        if member != want and re.search(r'_hurt(_\d+)?$|_death(_\d+)?$', member): rename[address] = want
    # a label can't be both: skip addresses wanted under two names
    wanted = {}
    for a, n in rename.items(): wanted.setdefault(n, set()).add(a)
    rename = {a: n for a, n in rename.items() if len(wanted[n]) == 1}
    by_address = {a: n for n, a in members.items()}
    old_to_new = {by_address[a]: n for a, n in rename.items() if a in by_address}
    out = []
    for line in lines:
        p = line.split('\t')
        if len(p) >= 3 and p[1] == 'label' and p[0] in rename:
            p[2] = f'SoundEvents::{rename[p[0]]}'; line = '\t'.join(p)
        out.append(line)
    open(symbols, 'w').write('\n'.join(out))
    changed = 0
    for path in glob.glob(os.path.join(GAME, '**', '*.cpp'), recursive=True):
        text = open(path).read(); new = text
        for i, old in enumerate(old_to_new): new = re.sub(rf'SoundEvents::{old}\b', f'SoundEvents::@@{i}@@', new)
        for i, (old, name) in enumerate(old_to_new.items()): new = new.replace(f'@@{i}@@', name)
        if new != text: open(path, 'w').write(new); changed += 1
    print(f'{len(rename)} labels renamed; {changed} source files updated')


if __name__ == '__main__':
    main()
