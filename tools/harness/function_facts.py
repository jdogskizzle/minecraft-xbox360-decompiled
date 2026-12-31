#!/usr/bin/env python3
"""What the harness should know about the game's functions, read from their code:
  KEEPS_FIRST    they leave their first argument in r3, so that a caller goes on with it as if it were the result (BlockPos::above
                 returns the place it filled in), or put it away and give it back at the end, as constructors do; a canned answer
                 does the same
  KEEPS_NUMBER   the same for f1
  IGNORES_FIRST  they do not look at r3, so what a caller leaves in it means nothing
and which registers they read: a bit for each of r3-r10, and how many of f1-f13. A rewrite that leaves one of them out is told so.
and which words they read through each of r3-r10, so that what the caller put there can be compared, and which they write, for the
canned answers to do so too; the bytes that they write one or two at a time (a flag in a record) are listed apart.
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
# What a function takes is partly concluded from its callers. One that never reads r3, and calls nothing but such functions, does not look
# at it, whatever a caller leaves there.
def never_reads(a, assumed):
    for line in machine.lines[a]:
        if line.startswith('L '): continue
        made = Instruction(line)
        if 'r3' in made.reads or made.op.rstrip('+-') in ('bctr', 'bctrl') or made.op == 'bl' and made.target not in assumed: return False
        if made.op.startswith('b') and made.op != 'bl' and made.target and not in_function(a, made.target): return False
    return True
places_of = lambda a: {int(line[2:], 16) for line in machine.lines[a] if line.startswith('L ')} | {a}
in_function = lambda a, target: target in places_of(a)
ignoring = set(facts['IGNORES_FIRST'])
while True:
    more = {a for a in machine.lines if a not in ignoring and 'r3' in machine.takes.get(a, ()) and never_reads(a, ignoring)}
    if not more: break
    ignoring |= more
facts['IGNORES_FIRST'] = sorted(ignoring)
# Puts r3 away before anything else changes it, never writes to where it is kept, and ends in no other way than by giving it back.
REGISTERS_BACK = range(0x82B8E690, 0x82B8E6E0)          # the shared ends of functions, which load r14-r31 again and return
def gives_first_back(a):
    lines = machine.lines[a]
    kept, holds, ends = None, False, 0          # holds: r3 is the first argument again, here
    for i, line in enumerate(lines):
        if line.startswith('L '): holds = False; continue
        made = Instruction(line)
        returns = made.op == 'blr' or made.op == 'b' and made.target in REGISTERS_BACK
        if returns:
            if not holds: return False
            ends += 1
        elif made.op == 'b' and not in_function(a, made.target) or made.op.rstrip('+-') in ('bctr', 'beqlr', 'bnelr', 'bltlr', 'bgelr', 'bgtlr', 'blelr'): return False
        elif kept is None:
            if line.split()[0] == 'mr' and line.split()[1].endswith(',r3') and int(line.split()[1][1:].split(',')[0]) >= 14: kept = line.split()[1].split(',')[0]
            elif made.op in ('bl', 'bctrl') and made.target not in SAVING or 'r3' in made.writes: return False
        elif line.strip() == f'mr r3,{kept}': holds = True
        elif made.op in ('bl', 'bctrl') or 'r3' in made.writes: holds = False
        elif kept in made.writes and not (holds and line.strip().startswith(f'ld {kept},') and line.endswith('(r1)')): return False
    return ends > 0
SAVING = range(0x82B8E640, 0x82B8E690)          # the shared starts of functions, which store r14-r31
facts['KEEPS_FIRST'] = sorted(set(facts['KEEPS_FIRST']) | {a for a in machine.lines if gives_first_back(a)})
BIT = {'KEEPS_FIRST': 1, 'KEEPS_NUMBER': 2, 'IGNORES_FIRST': 4}          # Fact in runtime/harness.cpp
known = {}
for kind, found in facts.items():
    for a in found: known[a] = known.get(a, 0) | BIT[kind]
def reads(a):
    takes = machine.takes.get(a, ())
    if {'std r9,64(r1)', 'std r10,72(r1)'} <= set(machine.lines.get(a, ())[:8]):          # for a list of any length (as printf): it stores all of them, passed or not
        takes = [r for r in takes if r[0] == 'r' and f'std {r},{8 * int(r[1:]) - 8}(r1)' not in machine.lines[a][:8]]
    if a in ignoring: takes = [r for r in takes if r != 'r3']
    whole = sum(1 << int(r[1:]) - 3 for r in takes if r[0] == 'r' and 3 <= int(r[1:]) <= 10)
    return whole, max((int(r[1:]) for r in takes if r[0] == 'f' and int(r[1:]) <= 13), default=0)
for a, takes in machine.takes.items():
    if takes: known.setdefault(a, 0)
def words(a, which):
    whole = [which(a, register) if reads(a)[0] >> register - 3 & 1 else 0 for register in range(3, 11)]
    while whole and not whole[-1]: whole.pop()
    return ', '.join(map(hex, whole))
HALF = 64          # a number of the harness holds the bytes of 16 words
def pieces(a):
    whole = [extents.pieces(a, register) if reads(a)[0] >> register - 3 & 1 else 0 for register in range(3, 11)]
    while whole and not whole[-1]: whole.pop()
    return ', '.join('{%#x, %#x}' % (bytes_ & (1 << HALF) - 1, bytes_ >> HALF) for bytes_ in whole)
text = ''.join('{0x%08X, %d, 0x%02X, %d, {%s}, {%s}, {%s}},\n' % (a, bits, *reads(a), words(a, extents.looked_at), words(a, lambda *use: extents.touched(*use)[1]), pieces(a)) for a, bits in sorted(known.items()))
if not os.path.exists(sys.argv[1]) or open(sys.argv[1]).read() != text: open(sys.argv[1], 'w').write(text)
# The places where the game's code calls something right after it put a number of its own into f1, f2 or f3: only there can a number be
# meant for the called function. One that the code used itself in between was made for that, and one it did not touch is what the call
# before returned. Each place is the address after the call, with a bit for each register.
def numbers_for(address, lines):
    since, at = [], address            # what the code did since the call before, and where it is ("L 82...": a place that is jumped to)
    for line in lines:
        if line.startswith('L '): at = int(line[2:], 16); continue
        made = Instruction(line)
        at += 4
        if made.op not in ('bl', 'bctrl'): since.append(made); continue
        mask = 0
        for register in ('f1', 'f2', 'f3'):
            for before in reversed(since):
                if register in before.writes: mask |= 1 << int(register[1:]) - 1
                if register in before.writes or register in before.reads and not before.op.startswith('fcmp'): break
        if mask: yield at, mask
        since = []
places = sorted({place: mask for a, lines in machine.lines.items() for place, mask in numbers_for(a, lines)}.items())
output = os.path.join(os.path.dirname(sys.argv[1]), 'numbers_passed.inc')
text = ''.join('{0x%08X, %d},\n' % place for place in places)
if not os.path.exists(output) or open(output).read() != text: open(output, 'w').write(text)
print(f'numbers passed: {len(places)} calls')
print('function facts: ' + ', '.join(f'{len(found)} {kind.lower()}' for kind, found in facts.items()))
