#!/usr/bin/env python3
"""Name the functions that only adjust the object pointer and jump to another function (the
compiler's adjustor thunks, and plain forwarders): they take the target's name. Exact, no
reading needed. Appends to symbols/tu75.tsv."""
import glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import ROOT, WORK, functions, library

AUTO = re.compile(r'(^|::)(vfunc_(off[0-9a-f]+_)?\d+|Function_[0-9A-Fa-f]+(_\d+)?|FUN_[0-9a-f]+|thunk_\w+)$')
IDENTIFIER = re.compile(r'^~?[A-Za-z_]\w*$')


def forwarders():
    """{address: target address} for bodies that are `[adjust r3]...; b target`."""
    out = {}
    for path in glob.glob(os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')):
        address, ops = None, []
        for line in open(path):
            m = re.match(r'PPC_FUNC_IMPL\(__imp__sub_(\w+)\)', line)
            if m:
                address, ops = m.group(1).lower(), []
                continue
            if address is None:
                continue
            s = line.strip()
            if s.startswith('// ') and not s.startswith('// ERROR'):
                ops.append(s[3:])
            elif line.startswith('}'):
                if 1 <= len(ops) <= 3:
                    jump = re.match(r'b 0x([0-9a-f]+)$', ops[-1])
                    if jump and all(re.match(r'(addi|subi) r3,r3,|lwz r\d+,-?\d+\(r3\)$|(subf|add) r3,r\d+,r3$', o) for o in ops[:-1]):
                        out[address] = jump.group(1)
                address = None
    return out


def main():
    names = {address: name for name, address, _ in functions()}
    path = os.path.join(ROOT, 'symbols', 'tu75.tsv')
    known = {l.split('\t')[0].lower(): l.split('\t')[2] for l in open(path) if not l.startswith('#') and '\tfunc\t' in l}
    jumps = forwarders()
    added = []
    for address, target in sorted(jumps.items()):
        if address in known or library(address) or not AUTO.search(names.get(address, 'x')):
            continue
        seen = set()
        while target in jumps and target not in seen:
            seen.add(target)
            target = jumps[target]
        name = known.get(target) or names.get(target, '')
        parts = name.split('::')
        if not name or AUTO.search(name) or not all(IDENTIFIER.match(p) for p in parts):
            continue
        added.append(f'{address.upper()}\tfunc\t{name}\t\tonly forwards to {target.upper()}\n')
    with open(path, 'a') as f:
        f.writelines(added)
    print(f'{len(jumps)} forwarding functions; {len(added)} named after their targets')


if __name__ == '__main__':
    main()
