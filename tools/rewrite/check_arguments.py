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


def slot_numbers():
    """slot::Class::name -> number"""
    out = {}
    for path in glob.glob(os.path.join(GAME, 'headers', '**', '*.h'), recursive=True):
        space = []
        for line in open(path):
            m = re.match(r'\s*namespace ([\w:]+) \{', line)
            if m:
                parts = m[1].split('::'); space = parts if parts[0] == 'game' or 'slot' in parts else space[:2] + parts; continue
            m = re.match(r'\s*constexpr int (\w+) = (\d+);', line)
            if m and 'slot' in space: out['::'.join(space[space.index('slot') + 1:] + [m[1]])] = int(m[2])
    return out


def required(machine, counter, address):
    """how many arguments a function reads at least: each has a place, whether it comes in a register for whole numbers, one for floating point, or on the stack"""
    takes = machine.takes.get(address, ())
    return max(len(takes), max((int(r[1:]) - 2 for r in takes if r[0] == 'r'), default=0), counter.stack_count(address))


def own_slot(text, i):
    """the slot of the virtual call whose arguments start at i, not that of a call among them"""
    depth, start = 0, None
    while i < len(text):
        c = text[i]
        if c in '([{': depth += 1
        elif c in ')]}': depth -= 1
        if depth < 0: return None
        if depth == 0:
            m = re.compile(r'(?<![\w:])(?:\w+::)*slot::(\w+)::(\w+)\s*[,)]').match(text, i)
            if m: return m
        i += 1


def virtual_calls(machine):
    """virtual calls that leave out arguments some version of the method reads"""
    from write_blocks import Known
    from translate import IMPORTS, Translator
    known, numbers, found, needed = Known(machine), slot_numbers(), 0, {}
    counter = Translator(machine, known)
    for path in sorted(glob.glob(os.path.join(GAME, 'src', '**', '*.cpp'), recursive=True)):
        text = open(path).read()
        for m in re.finditer(r'\bvcall(ResultFirst)?<[^()]*?>\(', text):
            name = own_slot(text, m.end())
            if not name or f'{name[1]}::{name[2]}' not in numbers: continue
            key = name[1], numbers[f'{name[1]}::{name[2]}']
            if key not in needed: needed[key] = max((required(machine, counter, v) for v in known.implementations(*key) if v in machine.takes and v not in IMPORTS), default=0)
            got = arguments(text, m.end() - 1) - 1
            if got < needed[key]:
                found += 1
                print(f'{os.path.relpath(path, GAME)}:{text.count(chr(10), 0, m.start()) + 1}: {name[1]}::{name[2]} takes {needed[key]}, given {got}')
    return found


def main():
    from translate import IMPORTS, Translator
    from write_blocks import Known
    machine, known, found, text_at = Machine(), addresses(), 0, texts()
    counter = Translator(machine, Known(machine))
    folders = sys.argv[1:] or ['']
    for path in sorted(p for f in folders for p in glob.glob(os.path.join(GAME, 'src', f, '**', '*.cpp'), recursive=True)):
        text = open(path).read()
        for m in re.finditer(r'constexpr mcx::(?:GameCall|Function)<\s*(addr::[\w:]+|0x[0-9A-Fa-f]{8}),.*?> (\w+)\{\};', text):
            address = known.get(m[1]) if m[1].startswith('addr') else int(m[1], 16)
            takes = machine.takes.get(address)
            if takes is None: continue
            if re.search(r', (?:u?int\d+_t|bool)>', m[0]) and machine.gives.get(address) == {'f1'} and re.search(rf'(?:=|\?|:|return|\(|,) {m[2]}\(', text):
                print(f'{os.path.relpath(path, GAME)}: {m[2]} ({address:08X}) gives a floating point number'); found += 1
            for call in re.finditer(rf'(?<![\w:.>]){m[2]}\(', text):
                got = arguments(text, call.end() - 1)
                first = machine.variadic(address)
                if first:                                  # as many values as the format says
                    shown = re.match(r'(?:[^,()]|\([^()]*\))*(?:, *(?:[^,()]|\([^()]*\))*)*?, *data::text::(\w+)', text[call.end():call.end() + 400])
                    wanted = format_count(text_at[shown[1]], address) if shown and shown[1] in text_at else 0
                    if got - (first - 3) < wanted:
                        found += 1
                        print(f'{os.path.relpath(path, GAME)}:{text.count(chr(10), 0, call.start()) + 1}: {m[2]} ({address:08X}) prints {wanted} values, given {got - (first - 3)}')
                    continue
                if got < required(machine, counter, address):
                    found += 1
                    print(f'{os.path.relpath(path, GAME)}:{text.count(chr(10), 0, call.start()) + 1}: {m[2]} ({address:08X}) takes {" ".join(sorted(takes, key=lambda r: (r[0] == "f", int(r[1:]))))}, given {got}')
    if not sys.argv[1:]: found += virtual_calls(machine)
    print(f'{found} calls leave out an argument')


if __name__ == '__main__': main()
