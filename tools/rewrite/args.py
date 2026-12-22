#!/usr/bin/env python3
"""Finds calls of the rewrite that pass too few arguments.

    args.py [--all]

The differential test compares the arguments a rewrite passes, so one that it leaves out goes unseen (the decompiler
sometimes hides an argument, and the call then uses whatever is in the register). For every `mcx::Function<address,
signature>` in work/game, this reads the start of that game function and reports each argument register that it reads
before writing it although the signature does not pass it. It follows the code in a straight line up to the first call,
and through that call for the registers that are still untouched, so a report is a hint to look, not a proof; --all also
lists signatures it could not resolve."""
import glob, os, re, sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')
WORK = os.environ.get('MCX_WORK_DIR') or os.path.join(ROOT, 'work')
FIRST_SAVE, LAST_SAVE = 0x82B8E600, 0x82B8F400       # the compiler's register save and restore helpers, which keep the arguments
MAX_DEPTH = 4


def game_functions():
    found = {}
    for path in glob.glob(os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')):
        text = open(path).read()
        for m in re.finditer(r'PPC_FUNC_IMPL\(__imp__sub_([0-9A-F]{8})\)(.*?)\n}\n', text, re.S):
            found[int(m.group(1), 16)] = re.findall(r'^\t// (.*)$', m.group(2), re.M)
    return found


def is_save_helper(address):
    return FIRST_SAVE <= address < 0x82B8E638 or 0x82B8E640 <= address <= 0x82B8E6D0 or 0x82B8F340 <= address < LAST_SAVE


def reads_before_writes(functions, address, depth=0):
    """The argument registers (r3-r10, f1-f13) that a function uses as it finds them."""
    read, written = set(), set()
    for ins in functions.get(address, []):
        op, _, rest = ins.strip().partition(' ')
        if re.fullmatch(r'\s*mr (r\d+),\1\s*', ins): continue         # does nothing
        registers = re.findall(r'\b([rf]\d+)\b', rest)
        if op in ('bl', 'b'):
            target = re.match(r'0x([0-9a-f]+)', rest.strip())
            target = int(target.group(1), 16) if target else 0
            if op == 'bl' and is_save_helper(target): continue
            if target in functions and depth < MAX_DEPTH: read |= reads_before_writes(functions, target, depth + 1) - written
            break
        if op in ('bctrl', 'bctr', 'blr'): break
        if op.startswith('b') and not registers: continue
        stores = op.startswith(('st', 'cmp', 'fcmp', 'mt', 'dcb', 'tw', 'td')) or op == 'rlwimi'
        sources, target = (registers, None) if stores else (registers[1:], registers[0] if registers else None)
        read |= {r for r in sources if r not in written}
        if target: written.add(target)
        if op == 'rlwimi' and registers: written.add(registers[0])
    return {r for r in read if re.fullmatch(r'r([3-9]|10)|f([1-9]|1[0-3])', r)}


def constants():
    values = {}
    for path in glob.glob(os.path.join(WORK, 'game', 'headers', '**', '*.h'), recursive=True):
        scope = []
        for line in open(path):
            m = re.match(r'\s*namespace ([\w:]+) \{\}?', line)
            if m and not line.rstrip().endswith('{}'): scope = m.group(1).split('::')
            m = re.match(r'\s*constexpr uint32_t (\w+) = 0x([0-9A-Fa-f]{8});', line)
            if m: values['::'.join(scope[1:] if scope[:1] == ['game'] else scope) + '::' + m.group(1)] = int(m.group(2), 16)
    return values


def split_types(text):
    parts, depth, part = [], 0, ''
    for ch in text:
        if ch in '<(': depth += 1
        if ch in '>)': depth -= 1
        if ch == ',' and not depth: parts.append(part.strip()); part = ''
        else: part += ch
    return [p for p in parts + [part.strip()] if p and p != 'void']


def main():
    functions, values = game_functions(), constants()
    unresolved = 0
    reports = set()
    for path in sorted(glob.glob(os.path.join(WORK, 'game', 'src', '**', '*.cpp'), recursive=True)):
        for m in re.finditer(r'^constexpr mcx::Function<([\w:]+), ([^\n]*?)> (\w+)\{\};', open(path).read(), re.M):
            where, signature, name = m.groups()
            address = int(where, 16) if where.startswith('0x') else values.get(where)
            if address is None:
                unresolved += 1
                if '--all' in sys.argv: print(f'unresolved {where}')
                continue
            types = split_types(signature[signature.index('(') + 1:signature.rindex(')')])
            passed, floats = set(), 0
            for slot, kind in enumerate(types):
                if kind in ('float', 'double'): floats += 1; passed.add(f'f{floats}')
                elif slot < 8: passed.add(f'r{slot + 3}')
            missing = reads_before_writes(functions, address) - passed
            if missing: reports.add((os.path.relpath(path, os.path.join(WORK, 'game', 'src')), name, f'{address:08X}', signature, ' '.join(sorted(missing))))
    for path, name, address, signature, missing in sorted(reports): print(f'{path}: {name} {address} {signature} does not pass {missing}')
    print(f'{len(reports)} suspicious, {unresolved} addresses not resolved')


if __name__ == '__main__':
    main()
