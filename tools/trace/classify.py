#!/usr/bin/env python3
"""Place functions in classes from the tracing build's records: a function whose first argument
was always an object of one class (or of classes sharing an ancestor) is taken to be that
class's method. Functions already in a class (from their vtable) measure how often this is right.

    classify.py FAMILY trace.tsv [trace.tsv ...]     writes work/trace/owners.tsv"""
import collections, glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import WORK, functions
from match import Hierarchy

MINIMUM = 3        # calls with an object needed before it means anything


def takes_r3():
    """addresses of functions that read r3 before writing it: it is really an argument"""
    out = set()
    for path in glob.glob(os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')):
        address, decided = None, True
        for line in open(path):
            m = re.match(r'PPC_FUNC_IMPL\(__imp__sub_(\w+)\)', line)
            if m:
                address, decided = m.group(1).lower(), False
                continue
            s = line.strip()
            if decided or not s.startswith('// ') or s.startswith('// ERROR'):
                continue
            op, _, args = s[3:].partition(' ')
            regs = re.findall(r'\b(r\d+)\b', args)
            if op in ('mflr',) or 'savegpr' in args:
                continue
            if op in ('b', 'bl', 'bctr', 'bctrl', 'blr'):      # passed on unchanged, or unused
                if op in ('b', 'bl'):
                    out.add(address)
                decided = True
            elif 'r3' in regs:
                writes_first = not op.startswith(('st', 'cmp', 'tw', 'td')) and regs[0] == 'r3' and 'r3' not in regs[1:]
                if not writes_first:
                    out.add(address)
                decided = True
    return out


def main():
    root, traces = sys.argv[1], sys.argv[2:]
    h = Hierarchy()
    vtables = {}
    for line in open(os.path.join(WORK, 'rtti_classes.tsv')):
        p = line.rstrip('\n').split('\t')
        if p[0] != 'class' and p[3] == '0':
            vtables[int(p[2], 16)] = p[0]
    names = {address: name for name, address, _ in functions()}
    seen = collections.defaultdict(collections.Counter)     # address -> class of r3 -> calls
    called = set()
    for trace in traces:
        for line in open(trace):
            p = line.rstrip('\n').split('\t')
            address = p[0][-8:].lower()
            called.add(address)
            for item in p[2:]:
                arg, vtable, count = item.split(':')
                if arg == '0' and int(vtable, 16) in vtables:
                    seen[address][vtables[int(vtable, 16)]] += int(count)

    def ancestor(classes):
        chains = [h.chain(c)[::-1] for c in classes]
        common = None
        for level in zip(*chains):
            if len(set(level)) != 1:
                break
            common = level[0]
        return common

    arguments = takes_r3()
    fam = h.members(root)
    checked = right = compatible = 0
    owners = []
    for address, classes in seen.items():
        name = names.get(address)
        if not name or address not in arguments or sum(classes.values()) < MINIMUM:
            continue
        owner = ancestor(classes)
        if not owner:
            continue
        if '::' in name:
            known = name.rsplit('::', 1)[0]
            if known in fam:
                checked += 1
                right += owner == known
                compatible += owner == known or known in h.chain(owner) or owner in h.chain(known)
        elif owner in fam:
            owners.append((address, name, owner, sum(classes.values()), len(classes)))
    with open(os.path.join(WORK, 'trace', 'owners.tsv'), 'w') as f:
        for row in sorted(owners):
            f.write('\t'.join(map(str, row)) + '\n')
    print(f'{len(called)} functions ran; {len(seen)} were seen with an object in r3')
    print(f'check on {checked} methods of known class in {root}: exact class {right}, same line of inheritance {compatible}')
    print(f'{len(owners)} loose functions placed in the {root} family ({sum(o[4] == 1 for o in owners)} seen with one class only)')


if __name__ == '__main__':
    main()
