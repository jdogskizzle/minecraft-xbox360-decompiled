#!/usr/bin/env python3
"""Finds rewritten methods whose declared result is a whole number where the machine code gives a floating point number, or the reverse.

    check_decimals.py

The harness compares what a method is declared to give, so it cannot see a wrong declaration: the caller then reads whatever the
register held before. Reported are methods that
    LOSES   leave a number in f1 that nothing has read, but are declared to give something else
    INVENTS are declared to give a number, though no way through them puts one in f1
    PASSES  end in a call of a virtual method from another object: what that gives has to be read in the called class
A method that gives nothing can be reported too, when f1 only holds a left over value: read the machine code before a change."""
import glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, '..', 'analysis')]
from decomp import WORK
from machine import Machine, save_helper

NUMBER = re.compile(r'\bf1\b')
KINDS = {'double', 'float'}


def rewritten_methods():
    """address -> (name, declared result, arguments)"""
    out = {}
    for path in glob.glob(os.path.join(WORK, 'recomp', 'gen', 'game', 'glue', 'glue_*.cpp')):
        for address, result, arguments, name in re.findall(r'constexpr Function<0x([0-9A-F]{8}), ([\w:<>* ]+?)\((.*?)\)> (\w+)\{\};\nMCX_OVERRIDE', open(path).read()):
            out[int(address, 16)] = name, result, arguments
    return out


def left_in_f1(lines):
    """what put the last value in f1, for every way out: ('set', line), ('call', target), ('tail', target) or None if nothing did or it was read"""
    where = {int(l[2:], 16): k for k, l in enumerate(lines) if l.startswith('L ')}
    out, todo, seen = set(), [(0, None)], set()
    while todo:
        k, last = todo.pop()
        while k < len(lines) and (k, last) not in seen:
            seen.add((k, last))
            op, _, rest = lines[k].partition(' ')
            args = rest.split(',')
            target = int(args[-1], 16) if args[-1].startswith('0x') else None
            k += 1
            if op == 'L' or op == 'bl' and save_helper(target): continue
            if op in ('bl', 'bctrl'): last = 'call', target
            elif op == 'bctr': out.add(('tail', None)); break
            elif op == 'blr': out.add(last); break
            elif op == 'b' and target not in where: out.add(last if save_helper(target) else ('tail', target)); break
            elif op == 'b': k = where[target]
            elif op.startswith('b'):
                if 'lr' in op: out.add(last)
                if target in where: todo.append((where[target], last))
            else:
                only_reads = op.startswith(('st', 'fcmp'))
                if any(NUMBER.search(a) for a in (args if only_reads else args[1:])): last = None
                if not only_reads and args[0] == 'f1': last = 'set', lines[k - 1]
    return out


def main():
    machine, methods, known = Machine(), rewritten_methods(), {}

    def may_give(address):
        """whether some way through the function leaves a number, as far as can be known"""
        if address not in known:
            known[address] = False
            known[address] = any(x and (x[0] == 'set' or x[1] is None or may_give(x[1])) for x in left_in_f1(machine.lines.get(address) or []))
        return known[address]

    for address, (name, result, arguments) in sorted(methods.items()):
        lines = machine.lines.get(address) or []
        ways = left_in_f1(lines) - {None}
        if result in KINDS:
            if not may_give(address): print(f'INVENTS {address:08X} {name}({arguments})')
        elif any(kind == 'set' or by in methods and methods[by][1] in KINDS for kind, by in ways): print(f'LOSES   {address:08X} {result} {name}({arguments})')
        elif ('tail', None) in ways and not any(l.startswith(('lwz r11,0(r3)', 'lwz r10,0(r3)')) for l in lines): print(f'PASSES  {address:08X} {result} {name}({arguments})')


main()
