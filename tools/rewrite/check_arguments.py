#!/usr/bin/env python3
"""Finds calls into the game that leave out an argument the called function reads.

    check_arguments.py [FOLDER of work/game/src...]

The test harness compares the arguments a rewrite passes, so one it forgets goes unnoticed there. Here every call through an
mcx::GameCall or mcx::Function constant is held against what the machine code of the called function takes."""
import glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, '..', 'analysis')]
from decomp import WORK
from machine import Machine
from translate import format_count

GAME = os.path.join(WORK, 'game')


def addresses():
    """addr::Class::name -> address, from every header"""
    out = {}
    for path in glob.glob(os.path.join(GAME, 'headers', '**', '*.h'), recursive=True):
        space = []
        for line in open(path):
            m = re.match(r'\s*namespace ([\w:]+) \{', line)
            if m: space = m[1].split('::'); continue
            m = re.match(r'\s*constexpr uint32_t (\w+) = 0x([0-9A-Fa-f]{8});', line)
            if m and 'addr' in space: out['::'.join(space[space.index('addr'):] + [m[1]])] = int(m[2], 16)
    return out


def arguments(text, start):
    """how many arguments the call whose `(` is at `start` passes"""
    depth, count, some, i = 0, 1, False, start
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while text[i] != '"': i += 2 if text[i] == '\\' else 1
        elif c == '<' and re.search(r'(member|vcall|vcallResultFirst|callAt|at|be|fromAddress|valueOf|withValue|stateValue|stateWith|_cast|swapped)$', text[max(0, i - 40):i]):
            level = 1
            while level: i += 1; level += {'<': 1, '>': -1}.get(text[i], 0)
        elif c in '([{': depth += 1
        elif c in ')]}':
            depth -= 1
            if depth == 0: return count if some else 0
        elif c == ',' and depth == 1: count += 1
        if depth and i > start and not c.isspace(): some = True
        i += 1
    raise ValueError('a call without an end')


def texts():
    """name -> address of the game's texts"""
    out = {}
    for path in glob.glob(os.path.join(GAME, 'headers', '**', '*.h'), recursive=True):
        for m in re.finditer(r'^\s*constexpr uint32_t (\w+) = 0x(82[0-9A-Fa-f]{6});', open(path).read(), re.M): out.setdefault(m[1], int(m[2], 16))
    return out


def main():
    machine, known, found, text_at = Machine(), addresses(), 0, texts()
    folders = sys.argv[1:] or ['']
    for path in sorted(p for f in folders for p in glob.glob(os.path.join(GAME, 'src', f, '**', '*.cpp'), recursive=True)):
        text = open(path).read()
        for m in re.finditer(r'constexpr mcx::(?:GameCall|Function)<\s*(addr::[\w:]+|0x[0-9A-Fa-f]{8}),.*?> (\w+)\{\};', text):
            address = known.get(m[1]) if m[1].startswith('addr') else int(m[1], 16)
            takes = machine.takes.get(address)
            if takes is None: continue
            for call in re.finditer(rf'(?<![\w:.>]){m[2]}\(', text):
                got = arguments(text, call.end() - 1)
                first = machine.variadic(address)
                if first:                                  # as many values as the format says
                    shown = re.match(r'(?:[^,()]|\([^()]*\))*(?:, *(?:[^,()]|\([^()]*\))*)*?, *data::text::(\w+)', text[call.end():call.end() + 400])
                    wanted = format_count(text_at[shown[1]]) if shown and shown[1] in text_at else 0
                    if got - (first - 3) < wanted:
                        found += 1
                        print(f'{os.path.relpath(path, GAME)}:{text.count(chr(10), 0, call.start()) + 1}: {m[2]} ({address:08X}) prints {wanted} values, given {got - (first - 3)}')
                    continue
                if got < len(takes):
                    found += 1
                    print(f'{os.path.relpath(path, GAME)}:{text.count(chr(10), 0, call.start()) + 1}: {m[2]} ({address:08X}) takes {" ".join(sorted(takes, key=lambda r: (r[0] == "f", int(r[1:]))))}, given {got}')
    print(f'{found} calls leave out an argument')


if __name__ == '__main__': main()
