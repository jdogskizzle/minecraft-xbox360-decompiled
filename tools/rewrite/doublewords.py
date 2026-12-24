"""Which arguments and results of the game's functions fill all 64 bits of their register.

The game's compiler hands over a structure of eight bytes (an array's address with its length, a file's handle) in one register, as it
does a long. A function that only passes such a value on looks as if it took a plain word, so what is known about one function is
carried to those that call it and that it calls."""
import collections, re

from machine import save_helper

FIRST, LAST = 3, 10                       # the registers of arguments: r3 to r10
KEPT = 14                                 # from this one on, a register survives a call
WIDE_OPERATIONS = {'mulld', 'divd', 'divdu', 'srad', 'sradi', 'cntlzd', 'cmpd', 'cmpld', 'cmpdi', 'cmpldi', 'fcfid', 'sld', 'srd'}
WORDS = {'lwz', 'lwzx', 'lhz', 'lbz', 'addi', 'addis', 'add', 'subf', 'clrlwi', 'rlwinm', 'srawi', 'lis'}          # what these give is no more than a word
SUMS = {'add', 'addi', 'subf', 'xor', 'xori', 'xoris', 'or', 'ori', 'oris'}
ON_STACK = re.compile(r'(\w+) r(\d+),(-?\d+)\(r1\)$')


def takes_apart(operation, operands):
    """does a turn of a register look at the upper half of what it turns?"""
    if operation not in ('rldicl', 'rldicr', 'rldic', 'clrldi'): return False
    if operation == 'clrldi': return int(operands[2]) < 32
    turn, end = int(operands[2]), int(operands[3])
    kept = range(0, end + 1) if operation == 'rldicr' else range(end, 64 if operation == 'rldicl' else 64 - turn)
    return operation == 'rldicl' and any((bit + turn) % 64 < 32 for bit in kept)          # the others move an index to its place, whatever is above it


def registers(operands): return [int(x[1:]) for x in operands if re.fullmatch(r'r\d+', x)]


def halves_used(lines):
    """places on the stack that are looked at by the word: those hold a structure, not a register put aside"""
    found = set()
    for l in lines:
        m = ON_STACK.match(l)
        if m and m[1] in ('lwz', 'stw', 'lhz', 'lbz', 'sth', 'stb', 'lfs', 'stfs'): found.add(int(m[3]) & ~7)
        m = re.match(r'addi r\d+,r1,(-?\d+)$', l)
        if m: found.add(int(m[1]) & ~7)
    return found


def survey(machine):
    """({(function, register)}: arguments of 64 bits, {function}: results of 64 bits)"""
    arguments, results, passed = set(), set(), collections.defaultdict(set)
    whole, plain = set(), set()              # arguments some caller gives a value of 64 bits, and those some caller gives a word
    for address, lines in machine.lines.items():
        structures = halves_used(lines)
        came = {r: ('argument', r) for r in range(FIRST, LAST + 1)}          # what is known of a register: an argument, a result, or a value of 64 bits
        def wide(register):
            kind, which = came.get(register, (None, None))
            if kind == 'argument': arguments.add((address, which))
            if kind == 'result': results.add(which)
        for l in lines:
            operation, _, rest = l.partition(' ')
            operands = rest.split(',')
            named = registers(operands)
            if operation == 'L': continue
            used = named[:1] if operation in ('stw', 'stwu', 'cmpw', 'cmplw', 'cmpwi', 'cmplwi') else []          # taken as a word, or as an address
            used += [int(r) for r in re.findall(r'\(r(\d+)\)', l)]
            plain.update((address, came[r][1]) for r in used if came.get(r, ('',))[0] == 'argument')
            if operation in ('std', 'stdx', 'stdu') and named:
                m = ON_STACK.match(l)
                if '(r1)' not in l or m and int(m[3]) in structures: wide(named[0])
                continue
            if operation == 'bl' and save_helper(int(operands[-1], 16)): continue          # puts registers aside and changes none
            if operation in WIDE_OPERATIONS or takes_apart(operation, operands):
                for r in named[0 if operation.startswith('cmp') else 1:]: wide(r)
            if operation in ('bl', 'b') and operands[-1].startswith('0x'):
                target = int(operands[-1], 16)
                if target in machine.lines:
                    for name in machine.takes.get(target, ()):
                        if name[0] != 'r' or int(name[1:]) > LAST: continue
                        kind, which = came.get(int(name[1:]), (None, None))
                        if kind == 'argument': passed[address].add((which, target, int(name[1:])))
                        if kind == 'wide': whole.add((target, int(name[1:])))
                        if kind == 'word': plain.add((target, int(name[1:])))
            if operation in ('bl', 'bctrl'):
                came = {r: v for r, v in came.items() if r >= KEPT}
                if operation == 'bl': came[FIRST] = ('result', int(operands[-1], 16))
                continue
            if operation.startswith(('st', 'cmp', 'mt', 'b')) or not named or not re.fullmatch(r'r\d+', operands[0]): continue
            value = None
            if operation == 'mr': value = came.get(named[1])
            elif operation in ('ld', 'ldx'):
                m = ON_STACK.match(l)
                if '(r1)' not in l or m and int(m[3]) in structures: value = ('wide', None)
            elif operation in SUMS:          # what is made of an argument is as wide as the argument
                known = {came[r] for r in named[1:] if came.get(r, ('word',))[0] in ('argument', 'result')}
                value = known.pop() if len(known) == 1 else ('word', None) if operation in WORDS else None
            elif operation in WORDS: value = ('word', None)
            came.pop(named[0], None)
            if value: came[named[0]] = value
    arguments |= whole - plain
    changed = True
    while changed:
        changed = False
        for address, calls in passed.items():
            for register, target, given in calls:
                if (target, given) in arguments and (address, register) not in arguments:
                    arguments.add((address, register)); changed = True
    return arguments, results
