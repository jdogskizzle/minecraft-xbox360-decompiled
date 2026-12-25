#!/usr/bin/env python3
"""What the harness should know about the game's functions, read from their code:
  KEEPS_FIRST    they leave their first argument in r3, so that a caller goes on with it as if it were the result (BlockPos::above
                 returns the place it filled in); a canned answer does the same
  KEEPS_NUMBER   the same for f1
  IGNORES_FIRST  they do not look at r3, so what a caller leaves in it means nothing
and which registers they read: a bit for each of r3-r10, and how many of f1-f13. A rewrite that leaves one of them out is told so.
    tools/harness/function_facts.py OUTPUT.inc
"""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rewrite'))
from machine import Machine

machine = Machine()
facts = {'KEEPS_FIRST': [a for a, changed in machine.clobbers.items() if 'r3' not in changed],
         'KEEPS_NUMBER': [a for a, changed in machine.clobbers.items() if 'f1' not in changed],
         'IGNORES_FIRST': [a for a, takes in machine.takes.items() if 'r3' not in takes]}
BIT = {'KEEPS_FIRST': 1, 'KEEPS_NUMBER': 2, 'IGNORES_FIRST': 4}          # Fact in runtime/harness.cpp
known = {}
for kind, found in facts.items():
    for a in found: known[a] = known.get(a, 0) | BIT[kind]
def reads(a):
    takes = machine.takes.get(a, ())
    if {'std r9,64(r1)', 'std r10,72(r1)'} <= set(machine.lines.get(a, ())[:8]):          # for a list of any length (as printf): it stores all of them, passed or not
        takes = [r for r in takes if r[0] == 'r' and f'std {r},{8 * int(r[1:]) - 8}(r1)' not in machine.lines[a][:8]]
    whole = sum(1 << int(r[1:]) - 3 for r in takes if r[0] == 'r' and 3 <= int(r[1:]) <= 10)
    return whole, max((int(r[1:]) for r in takes if r[0] == 'f' and int(r[1:]) <= 13), default=0)
for a, takes in machine.takes.items():
    if takes: known.setdefault(a, 0)
text = ''.join('{0x%08X, %d, 0x%02X, %d},\n' % (a, bits, *reads(a)) for a, bits in sorted(known.items()))
if not os.path.exists(sys.argv[1]) or open(sys.argv[1]).read() != text: open(sys.argv[1], 'w').write(text)
print('function facts: ' + ', '.join(f'{len(found)} {kind.lower()}' for kind, found in facts.items()))
