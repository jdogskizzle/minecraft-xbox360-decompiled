"""How much of what a pointer leads to a function of the game uses: the size an object on the stack must at least have.

Two addresses in a function's stack frame are two objects only if nothing that is given the first one reaches the second.
Otherwise the second address is a part of the first object: a base class inside it, or the end of a list."""
import re

from machine import save_helper

SIZES = {'b': 1, 'h': 2, 'w': 4, 'd': 8, 'fs': 4, 'fd': 8}
MEMORY = re.compile(r'(?:l|st)(fs|fd|b|h|w|d)[az]?(u?)$')
PLACE = re.compile(r'(-?\d+)\((r\d+)\)$')
FIRST, LAST = 3, 10                 # the registers arguments come in
STACK = 1
KEPT = 14                           # registers from here on survive a call
DEEPEST = 8                         # calls to follow
LARGEST = 4096                      # beyond this it is not an object on the stack
VIRTUAL = 'virtual'                   # a function that is only known when the game runs
SMALLEST_BLOCK = 16                 # a number that follows an address is taken for its length from here on
MEMORY_SET, MEMORY_COPIES = 0x82B8FD20, (0x82B8E8B0, 0x82B8EDE0)


class Extents:
    def __init__(self, machine): self.machine, self.known = machine, {}

    def of(self, target, register, depth=0):
        """the first byte after the last one that the function reaches through the register"""
        key = target, register
        if key in self.known: return self.known[key]
        self.known[key] = 0                                  # for a function that calls itself
        lines = self.machine.lines.get(target)
        if not lines or depth > DEEPEST: return 0
        most, complete = 0, depth < DEEPEST
        for register_, offset, instruction, callee, constants in self.uses(lines, {register: 0}):
            if callee is None: end = offset
            else:
                size = self.given(callee, register_, constants, depth + 1)
                end = offset + size if size else offset + SIZES['w'] if offset > 0 else 0          # what is inside it and handed on is at least a word
            if end <= LARGEST: most = max(most, end)
        if complete: self.known[key] = most
        else: del self.known[key]
        return most

    def given(self, callee, register, constants, depth=0):
        """how much of an address handed over in a register a call uses"""
        if callee == VIRTUAL:
            length = constants.get(register + 1, 0)
            return length if SMALLEST_BLOCK <= length <= LARGEST and length % 4 == 0 else 0
        if callee == MEMORY_SET: return constants.get(5, 0) if register == 3 else 0
        if callee in MEMORY_COPIES: return constants.get(5, 0) if register in (3, 4) else 0
        return self.of(callee, register, depth)

    @staticmethod
    def uses(lines, held):
        """every use of the addresses held in registers: (register, end or offset, line, called function or None, constants in registers)"""
        held, constants = dict(held), {}
        arriving, straight_on = {}, True                    # what is in the registers where a branch leads to; whether the line before leads here
        for line in lines:
            op, _, rest = line.partition(' ')
            args = rest.split(',')
            if op == 'L':
                if not straight_on: held, constants = (dict(x) for x in arriving.get(int(rest, 16), ({}, {})))
                straight_on = True
                continue
            if op.startswith('b') and op not in ('bl', 'bctrl') and args[-1].startswith('0x'):
                arriving.setdefault(int(args[-1], 16), (dict(held), dict(constants)))
            straight_on = op not in ('b', 'blr', 'bctr')
            memory, place = MEMORY.match(op), PLACE.search(line)
            if memory and place:
                base = int(place[2][1:])
                if base in held:
                    offset = held[base] + int(place[1])
                    yield base, offset + SIZES[memory[1]], line, None, constants
                    if memory[2] and base != STACK: held.pop(base)
            if op == 'bl' and save_helper(int(args[-1], 16)): continue          # puts registers aside and changes none
            if op == 'bl' or op == 'b' and args[-1].startswith('0x'):
                callee = int(args[-1], 16) if args[-1].startswith('0x') else None
                if callee is not None:
                    for register, offset in list(held.items()):
                        if FIRST <= register <= LAST: yield register, offset, line, callee, dict(constants)
            if op == 'bctrl':
                for register, offset in list(held.items()):
                    if FIRST <= register <= LAST: yield register, offset, line, VIRTUAL, dict(constants)
            if op in ('bl', 'bctrl'):
                held = {r: o for r, o in held.items() if r >= KEPT or r == STACK}
                constants = {r: o for r, o in constants.items() if r >= KEPT}
                continue
            if op.startswith(('st', 'cmp', 'mt', 'b')) or not re.fullmatch(r'r\d+', args[0]): continue
            target, source = int(args[0][1:]), int(args[1][1:]) if len(args) > 1 and re.fullmatch(r'r\d+', args[1]) else None
            address = held.get(source) if op == 'mr' else held[source] + int(args[2]) if op == 'addi' and source in held else None
            constant = int(args[1]) if op == 'li' else constants.get(source) if op == 'mr' else None
            held.pop(target, None); constants.pop(target, None)
            if address is not None: held[target] = address
            if constant is not None: constants[target] = constant


def walked_back(lines):
    """the addresses in the frame that the code goes backwards from, and how far with a fixed distance: they are inside a list, not at the start of one"""
    stepped_down = {m[1] for l in lines for m in [re.fullmatch(r'addi (r\d+),\1,-\d+', l)] if m}
    held, found = {}, {}
    for l in lines:
        given = re.fullmatch(r'addi (r\d+),r1,(\d+)', l)
        if given:
            if given[1] not in ('r1', 'r12'): held[given[1]] = int(given[2])
            continue
        op, _, rest = l.partition(' ')
        args = rest.split(',')
        if re.fullmatch(r'(l|st)\w*x', op) and len(args) == 3:
            for base, index in (args[1:], args[:0:-1]):
                if base in held and index in stepped_down: found.setdefault(held[base], 0)
        before = re.search(r',(-\d+)\((r\d+)\)$', l)
        if before and before[2] in held: found[held[before[2]]] = min(found.get(held[before[2]], 0), int(before[1]))
        if args[0] in held and not op.startswith(('st', 'cmp', 'mt', 'b')): held.pop(args[0])
    return found


def separate_objects(addresses, machine, function):
    """the addresses in the frame of a function at which an object of its own begins"""
    if not addresses: return addresses
    lines = machine.lines.get(function, ())
    back, lowest = walked_back(lines), min(addresses)
    starts = {o + back[o] if back.get(o) else o for o in addresses if o not in back or back[o] or o == lowest}
    if not hasattr(machine, 'extents'): machine.extents = Extents(machine)
    parts = set()
    for register, offset, _, callee, constants in Extents.uses(lines, {STACK: 0}):
        if callee is None or register == STACK or offset not in starts: continue
        size = machine.extents.given(callee, register, constants)
        parts |= {o for o in starts if offset < o < offset + size}
    return sorted(starts - parts)
