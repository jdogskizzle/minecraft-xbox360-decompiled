#!/usr/bin/env python3
"""What the harness should know about the game's functions, read from their code:
  KEEPS_FIRST    they leave their first argument in r3, so that a caller goes on with it as if it were the result (BlockPos::above
                 returns the place it filled in); a canned answer does the same
  KEEPS_NUMBER   the same for f1
  IGNORES_FIRST  they do not look at r3, so what a caller leaves in it means nothing
and which registers they read: a bit for each of r3-r10, and how many of f1-f13. A rewrite that leaves one of them out is told so.
and which words they read through each of r3-r10, so that what the caller put there can be compared, and which they write, for the
canned answers to do so too.
    tools/harness/function_facts.py OUTPUT.inc
"""
import os
import re
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rewrite'))
from extents import Extents
from machine import Instruction, Machine

machine = Machine()
extents = Extents(machine)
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
def words(a, which):
    whole = [which(a, register) if reads(a)[0] >> register - 3 & 1 else 0 for register in range(3, 11)]
    while whole and not whole[-1]: whole.pop()
    return ', '.join(map(hex, whole))
text = ''.join('{0x%08X, %d, 0x%02X, %d, {%s}, {%s}},\n' % (a, bits, *reads(a), words(a, extents.looked_at), words(a, lambda *use: extents.touched(*use)[1])) for a, bits in sorted(known.items()))
if not os.path.exists(sys.argv[1]) or open(sys.argv[1]).read() != text: open(sys.argv[1], 'w').write(text)
# The places where the game's code calls something with leftovers in f1 to f3: it computed the number, used it itself, and then made the
# call. Such a number proves nothing about what the called function takes. Each place is the address after the call, with a bit for each register.
def leftovers(address, lines):
    since, at = [], address            # what the code did since the call before, and where it is ("L 82...": a place that is jumped to)
    for line in lines:
        if line.startswith('L '): at = int(line[2:], 16); continue
        made = Instruction(line)
        at += 4
        if made.op not in ('bl', 'bctrl'): since.append(made); continue
        mask = 0
        for register in ('f1', 'f2', 'f3'):
            used = False
            for before in reversed(since):
                if register in before.writes:
                    if used: mask |= 1 << int(register[1:]) - 1
                    break
                used = used or register in before.reads
        if mask: yield at, mask
        since = []
places = sorted({place: mask for a, lines in machine.lines.items() for place, mask in leftovers(a, lines)}.items())
output = os.path.join(os.path.dirname(sys.argv[1]), 'leftover_numbers.inc')
text = ''.join('{0x%08X, %d},\n' % place for place in places)
if not os.path.exists(output) or open(output).read() != text: open(output, 'w').write(text)
print(f'leftover numbers: {len(places)} calls')
print('function facts: ' + ', '.join(f'{len(found)} {kind.lower()}' for kind, found in facts.items()))
