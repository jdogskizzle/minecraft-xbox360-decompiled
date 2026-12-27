#!/usr/bin/env python3
"""Finds rewritten methods whose indirect calls leave out arguments that the machine code hands over on the stack.

    check_indirect_calls.py

What a callback or a virtual method takes is not known at the place where it is called, so an argument behind the eighth is easily
lost: the called code then takes whatever lies in that place. A method is reported when it has fewer calls with enough arguments than
the machine code has places. Values that are only put together on the stack are reported too: read the machine code before a change."""
import glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, '..', 'analysis')]
from decomp import WORK
from machine import Machine

REGISTER_ARGUMENTS = 8
FIRST_ON_STACK, PLACE = 84, 8       # a word lies in the second half of its place of 8 bytes
LOOK_BACK = 60                      # lines before a call in which its arguments are laid down


def argument_count(text, start):
    """how many arguments the call whose `(` is at `start` passes"""
    depth, count, i = 0, 1, start
    while i < len(text):
        c, before = text[i], text[i - 1]
        if c in '([{' or (c == '<' and before not in ' <'): depth += 1
        elif c in ')]}' or (c == '>' and before not in '-> '):
            depth -= 1
            if c == ')' and depth <= 0: break
        elif c == ',' and depth == 1: count += 1
        i += 1
    return count


def rewritten_methods():
    """address -> name of the function that stands for it"""
    out = {}
    for path in glob.glob(os.path.join(WORK, 'recomp', 'gen', 'game', 'glue', 'glue_*.cpp')):
        for address, name in re.findall(r'MCX_OVERRIDE\w*\(\w+, ([0-9A-F]{8}), (\w+),', open(path).read()): out[int(address, 16)] = name
    return out


def sources():
    """Class_method -> its text"""
    out = {}
    for path in glob.glob(os.path.join(WORK, 'game', 'src', '**', '*.cpp'), recursive=True):
        text = open(path).read()
        for m in re.finditer(r'^[\w:<>*& ]+?\b(\w+)::(~?\w+)\([^\n]*\{.*$', text, re.M):
            end = m.end() if m[0].rstrip().endswith('}') else text.find('\n}', m.start())
            out[f'{m[1]}_{m[2]}'] = text[text.index('{', m.start()):end]
    return out


def places_on_stack(lines):
    """for every indirect call with arguments on the stack: how many"""
    text = ' '.join(lines)
    used = {int(x) for x in re.findall(r'l\w+ \w+,(\d+)\(r1\)|addi r\d+,r1,(\d+)', text) for x in x if x}
    if FIRST_ON_STACK - 4 in used and re.search(r'addi r\d+,r1,(?:72|76|80)\b', text): return []      # a local lies there: the compiler kept no room for arguments
    out = []
    for at, line in enumerate(lines):
        if line != 'bctrl': continue
        stored = set()
        for before in reversed(lines[max(0, at - LOOK_BACK):at]):
            if before.startswith(('bl ', 'bctrl', 'b ')): break
            m = re.fullmatch(r'st(?:w|d|fs|fd|b|h) \w+,(\d+)\(r1\)', before)
            if m: stored.add(int(m[1]))
        count = 0
        while FIRST_ON_STACK + count * PLACE in stored: count += 1
        own = {FIRST_ON_STACK + k * PLACE for k in range(count)}
        if count and not own & used: out.append(count)
    return sorted(out, reverse=True)


def main():
    machine, texts, found = Machine(), sources(), 0
    for address, name in sorted(rewritten_methods().items()):
        places = places_on_stack(machine.lines.get(address) or [])
        if not places or name not in texts: continue
        text = texts[name]
        calls = sorted((argument_count(text, m.end() - 1) - m[0].startswith('callAt') for m in re.finditer(r'\b\w+(?:<[^();]*?>)?\(', text)), reverse=True)
        needed = [REGISTER_ARGUMENTS + count for count in places]
        if any(k >= len(calls) or calls[k] < n for k, n in enumerate(needed)):
            found += 1; print(f'{address:08X} {name}: calls with {needed} arguments, the text has {calls[:len(needed)]}')
    print(found, 'methods to look at')


if __name__ == '__main__': main()
