#!/usr/bin/env python3
"""Who calls whom, from the recompiled functions' branch instructions (bl and b to another
function). Writes work/callgraph.json: {callee address: [caller addresses]}.

    callgraph.py"""
import collections, glob, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decomp import WORK


def main():
    callers = collections.defaultdict(set)
    for path in glob.glob(os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')):
        current, start = None, None
        for line in open(path):
            m = re.match(r'PPC_FUNC_IMPL\(__imp__sub_(\w+)\)', line)
            if m:
                current = m.group(1).lower()
                continue
            if current is None:
                continue
            m = re.match(r'\s*// (?:bl|b) 0x([0-9a-f]{8})$', line)
            if m and m.group(1) != current:
                callers[m.group(1)].add(current)
            elif line.startswith('}'):
                current = None
    with open(os.path.join(WORK, 'callgraph.json'), 'w') as f:
        json.dump({k: sorted(v) for k, v in callers.items()}, f)
    print(f'{len(callers)} functions are called by another function; '
          f'{sum(len(v) for v in callers.values())} call edges')


if __name__ == '__main__':
    main()
