#!/usr/bin/env python3
"""Compares the decimal numbers written in rewritten methods with those that the game's code loads.

    check_constants.py [--all]

Reported are numbers in a method that the machine code of that method does not load, while it loads one that is almost the same: 1.2f
in place of 1.0 + 0.2f, or 0.7 in place of 0.7f. The harness can miss these, when its made-up data makes the difference too small to
see. With --all also every other number that the machine code does not load: most of those are sums that the compiler worked out."""
import glob, os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, '..', 'analysis')]
from asm import read
from decomp import WORK
from machine import Machine

ALMOST = 1e-4                    # how far apart two numbers can be, relative to their size, to count as almost the same
LITERAL = re.compile(r'(?<![\w.])(\d+\.\d*(?:[eE][-+]?\d+)?|\d+[eE][-+]?\d+|\.\d+(?:[eE][-+]?\d+)?)([fF]?)(?![\w.])')
CONSTANT = re.compile(r'constexpr (?:float|double) (\w+) = ([^;]+);')
WORD = re.compile(r'\b[A-Za-z_]\w*\b')
METHOD = re.compile(r'^(?!\s|//|#)[^\n;{}]*?\b(\w+)::(~?\w+)\([^\n]*\{', re.M)
HELPER = re.compile(r'^(?!\s|//|#|namespace|struct|class)[^\n;{}:]*?\b(\w+)\([^\n]*\{', re.M)


def single(x):
    try: return struct.unpack('>f', struct.pack('>f', x))[0]
    except OverflowError: return x


def value(text):
    """of a constant expression, or None"""
    text = LITERAL.sub(lambda m: f'single({m[1]})' if m[2] else m[1], text)
    text = re.sub(r'\bdouble\(', '(', re.sub(r'\bfloat\(', 'single(', text))
    if set(WORD.findall(text)) - {'single'}: return None
    try: return float(eval(text, {'single': single, '__builtins__': {}}))
    except Exception: return None


def constants(text):
    found = {}
    for name, expression in CONSTANT.findall(text):
        for known in set(WORD.findall(expression)) & found.keys(): expression = re.sub(rf'\b{known}\b', repr(found[known]), expression)
        v = value(expression)
        if v is not None: found[name] = v
    return found


def loaded(machine, address):
    """the numbers that a function loads from the game's constants"""
    high, out = {}, set()
    for line in machine.lines.get(address, ()):
        op, _, rest = line.partition(' ')
        a = rest.split(',')
        if op == 'lis': high[a[0]] = (int(a[1], 0) & 0xFFFF) << 16; continue
        if op == 'addi' and a[1] in high: high[a[0]] = high[a[1]] + int(a[2], 0) & 0xFFFFFFFF; continue
        m = re.fullmatch(r'(-?\d+)\((\w+)\)', a[-1]) if op in ('lfs', 'lfd') else None
        if m and m[2] in high:
            at = high[m[2]] + int(m[1]) & 0xFFFFFFFF
            v = read(at, 'f', 4) if op == 'lfs' else read(at, 'd', 8)
            if v is not None: out.add(v)
            continue
        if a and a[0] in high and not op.startswith(('st', 'cmp', 'b')): del high[a[0]]
    return out


def body(text, match):
    end = text.find('\n}', match.start())
    line = text[match.start():text.find('\n', match.start())]
    return line if line.rstrip().endswith('}') else text[match.start():end]


def main():
    machine, everything = Machine(), '--all' in sys.argv
    game = os.path.join(WORK, 'game')
    addresses = {}
    for path in glob.glob(os.path.join(WORK, 'recomp', 'gen', 'game', 'glue', 'glue_*.cpp')):
        text = open(path).read()
        for address, name in re.findall(r'^constexpr Function<0x([0-9A-F]{8}), .*?> (\w+)\{\};', text, re.M): addresses.setdefault(name, set()).add(int(address, 16))
    shared = {}
    meanings = {}          # two headers can give the same name different numbers
    for path in glob.glob(os.path.join(game, 'headers', '**', '*.h'), recursive=True):
        for name, v in constants(open(path).read()).items(): shared[name] = v; meanings.setdefault(name, set()).add(abs(v))
    checked = without = 0
    for path in sorted(glob.glob(os.path.join(game, 'src', '**', '*.cpp'), recursive=True)):
        text = re.sub(r'//[^\n]*', '', open(path).read())
        own = {**shared, **constants(text)}
        helpers = {m[1]: body(text, m) for m in HELPER.finditer(text)}
        for m in METHOD.finditer(text):
            code, seen, todo = '', set(), [body(text, m)]
            while todo:
                part = todo.pop(); code += part
                for name in set(WORD.findall(part)) & helpers.keys() - seen: seen.add(name); todo.append(helpers[name])
            used = {}
            for l in LITERAL.finditer(CONSTANT.sub('', code)): used[l[0]] = single(float(l[1])) if l[2] else float(l[1])
            local = {**own, **constants(code)}
            for name in set(WORD.findall(code)) & local.keys():
                declared = re.search(rf'constexpr (?:float|double) {name} = ', text)
                if declared and name not in {**constants(text), **constants(code)}: continue          # made from another constant: that one is looked at instead
                used[name] = local[name]
            if not used: continue
            at = addresses.get(f'{m[1]}_{m[2]}')
            if not at: without += 1; continue
            checked += 1
            numbers = {abs(v) for a in at for v in loaded(machine, a)}
            for text_, v in used.items():
                v = abs(v)
                if v in numbers or text_ not in constants(text) and meanings.get(text_, set()) & numbers: continue
                near = [n for n in numbers if v and abs(n - v) <= ALMOST * v]
                if near: print(f'ALMOST {m[1]}::{m[2]}: {text_} is {v!r}, the game loads {near[0]!r}')
                elif everything and v not in (0.0, 1.0): print(f'other  {m[1]}::{m[2]}: {text_} is {v!r}')
    print(f'{checked} methods with decimal numbers checked, {without} not found in the glue')


main()
