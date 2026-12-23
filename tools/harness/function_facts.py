#!/usr/bin/env python3
"""What the harness should know about the game's functions, read from their code:
  KEEPS_FIRST    they leave their first argument in r3, so that a caller goes on with it as if it were the result (BlockPos::above
                 returns the place it filled in); a canned answer does the same
  KEEPS_NUMBER   the same for f1
  IGNORES_FIRST  they do not look at r3, so what a caller leaves in it means nothing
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
text = ''.join(f'{{0x{a:08X}, {bits}}},\n' for a, bits in sorted(known.items()))
if not os.path.exists(sys.argv[1]) or open(sys.argv[1]).read() != text: open(sys.argv[1], 'w').write(text)
print('function facts: ' + ', '.join(f'{len(found)} {kind.lower()}' for kind, found in facts.items()))
