"""How much of what a pointer leads to a function of the game uses: the size an object on the stack must at least have.

Two addresses in a function's stack frame are two objects only if nothing that is given the first one reaches the second.
Otherwise the second address is a part of the first object: a base class inside it, or the end of a list."""
import re

from machine import save_helper

SIZES = {'b': 1, 'h': 2, 'w': 4, 'd': 8, 'fs': 4, 'fd': 8}
MEMORY = re.compile(r'(?:l|st)(fs|fd|b|h|w|d)[az]?(u?)$')
INDEXED = re.compile(r'(l|st)(fs|fd|b|h|w|d)[az]?x$')
PLACE = re.compile(r'(-?\d+)\((r\d+)\)$')
FIRST, LAST = 3, 10                 # the registers arguments come in
STACK = 1
KEPT = 14                           # registers from here on survive a call
DEEPEST = 8                         # calls to follow
LARGEST = 4096                      # beyond this it is not an object on the stack
VIRTUAL = 'virtual'                   # a function that is only known when the game runs
SMALLEST_BLOCK = 16                 # a number that follows an address is taken for its length from here on
WORDS = 32                          # as many words of an object as the harness compares
HASH_BUCKETS, BUCKETS_AT = 0x82494850, 16     # makes room in the table of a hash container, and where that table is in the container
MEMORY_SET, MEMORY_COPIES = 0x82B8FD20, (0x82B8E8B0, 0x82B8EDE0)
SIGN_IN_INFO = 0x82B5F358, 5, 40       # the console's system fills in a player's sign-in record, which its code doesn't show: function, register, size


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
        if (callee, register) == SIGN_IN_INFO[:2]: return SIGN_IN_INFO[2]
        if callee == MEMORY_SET: return constants.get(5, 0) if register == 3 else 0
        if callee in MEMORY_COPIES: return constants.get(5, 0) if register in (3, 4) else 0
        return self.of(callee, register, depth)

    def touched(self, target, register, depth=0):
        """which of the first 32 words a function reads, and which it writes, through the register: a bit for each"""
        key = 'touched', target, register
        if key in self.known: return self.known[key]
        self.known[key] = 0, 0
        lines = self.machine.lines.get(target)
        if not lines or depth > DEEPEST: return 0, 0
        read = written = 0
        bits = lambda first, end: sum(1 << w for w in range(first // 4, (end + 3) // 4) if 0 <= w < WORDS)
        for register_, offset, line, callee, constants in self.uses(lines, {register: 0}):
            if callee is None:
                size = SIZES[MEMORY.match(line.partition(' ')[0])[1]]
                if line.startswith('l'): read |= bits(offset - size, offset)
                elif size >= SIZES['w']: written |= bits(offset - size, offset)
            elif callee == VIRTUAL or offset < 0 or offset % 4: continue
            elif callee == MEMORY_SET or callee in MEMORY_COPIES:
                reached = bits(offset, offset + constants.get(5, 0))
                if register_ == 3: written |= reached
                elif register_ == 4 and callee != MEMORY_SET: read |= reached
            else:
                inside = [mask << offset // 4 & (1 << WORDS) - 1 for mask in self.touched(callee, register_, depth + 1)]
                read |= inside[0]; written |= inside[1]
        self.known[key] = read, written
        return read, written

    def pieces(self, target, register, depth=0):
        """which of the bytes in those words a function writes one or two at a time: a bit for each"""
        key = 'pieces', target, register
        if key in self.known: return self.known[key]
        self.known[key] = 0
        lines = self.machine.lines.get(target)
        if not lines or depth > DEEPEST: return 0
        all_of_them = (1 << 4 * WORDS) - 1
        written = 0
        for register_, offset, line, callee, constants in self.uses(lines, {register: 0}):
            if callee is None:
                size = SIZES[MEMORY.match(line.partition(' ')[0])[1]]
                if line.startswith('st') and size < SIZES['w'] and offset >= size: written |= (1 << size) - 1 << offset - size & all_of_them
            elif callee != VIRTUAL and offset >= 0 and callee != MEMORY_SET and callee not in MEMORY_COPIES:
                written |= self.pieces(callee, register_, depth + 1) << offset & all_of_them
        self.known[key] = written
        return written

    def looked_at(self, target, register):
        """the words a function reads and never writes"""
        read, written = self.touched(target, register)
        return read & ~written

    @staticmethod
    def uses(lines, held):
        """every use of the addresses held in registers: (register, end or offset, line, called function or None, constants in registers)"""
        held, constants = dict(held), {}
        turns, count = counted_loops(lines), None           # the loops that count down, and how often the next one runs
        arriving, straight_on = {}, True                    # what is in the registers where a branch leads to; whether the line before leads here
        for at, line in enumerate(lines):
            op, _, rest = line.partition(' ')
            args = rest.split(',')
            if op == 'mtctr': count = constants.get(int(rest[1:]))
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
                    step = turns.get(at, {}).get(place[2], 0)
                    for turn in range(count if step and count and 0 < step * count <= LARGEST else 1):
                        yield base, offset + turn * step + SIZES[memory[1]], line, None, constants
                    if memory[2] and base != STACK: held.pop(base)
            # an address and an index that is a known number: the same as an offset
            indexed = INDEXED.match('stwx' if op == 'stfiwx' else op)          # stfiwx: a whole number straight from a decimal register
            if indexed and len(args) == 3:
                sides = [int(r.lstrip('r')) for r in args[1:]]
                for base, index in (sides, sides[::-1]):
                    offset = 0 if index == 0 and base == sides[1] else constants.get(index)
                    if base in held and offset is not None and index not in held:
                        yield base, held[base] + offset + SIZES[indexed[2]], f'{indexed[1]}{indexed[2]} {rest}', None, constants
                        break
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


def counted_loops(lines):
    """for each line inside a loop that counts down: how far each register that walks through an object goes with every turn"""
    starts, found = {}, {}
    for at, line in enumerate(lines):
        op, _, rest = line.partition(' ')
        if op == 'L': starts[int(rest, 16)] = at
        if op != 'bdnz' or int(rest.split(',')[-1], 16) not in starts: continue
        first, steps = starts[int(rest.split(',')[-1], 16)], {}
        for inside in lines[first:at]:
            m = re.fullmatch(r'addi (r\d+),\1,(\d+)', inside)
            walks = MEMORY.match(inside.partition(' ')[0])
            place = PLACE.search(inside)
            if m: steps[m[1]] = steps.get(m[1], 0) + int(m[2])
            elif walks and walks[2] and place: steps[place[2]] = steps.get(place[2], 0) + int(place[1])
        for line_at in range(first, at): found[line_at] = steps
    return found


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


def filled_by_steps(lines, starts, steps):
    """places in the frame that are only ever written, and that a loop steps through or towards: they are elements of the list before them"""
    held, stepped, looked_at = {}, set(), set()
    begin = lambda offset: max((o for o in starts if o <= offset), default=None)
    for l in lines:
        up = re.fullmatch(r'addi (r\d+),\1,(\d+)', l)
        if up and up[1] in held: stepped.add(held[up[1]])
        along = re.fullmatch(r'(?:l|st)\w*u \w+,(\d+)\((r\d+)\)', l)
        if along and along[2] in held: stepped.add(held[along[2]] + (int(along[1]) if held[along[2]] in steps else 0))
        given = re.fullmatch(r'addi (r\d+),r1,(\d+)', l)
        if given and given[1] not in ('r1', 'r12'): held[given[1]] = int(given[2])
    for register, offset, line, callee, _ in Extents.uses(lines, {STACK: 0}):
        if callee is not None and register != STACK: looked_at.add(begin(offset))
        elif callee is None and line.startswith('l'): looked_at.add(begin(offset - 1))
    found, following = set(), False
    for o in sorted(starts):
        following = o not in looked_at and (following or any(begin(s) == o for s in stepped))
        if following and o != min(starts): found.add(o)
    return found


def stepped_into(lines):
    """addresses in the frame one element before an object, and how far: a loop that steps first and looks then starts there (lwzu r8,4(r10))"""
    held, found, others = {}, {}, set()
    for l in lines:
        op, _, rest = l.partition(' ')
        args = rest.split(',')
        along = re.fullmatch(r'(?:l|st)(?:b|h|w|d|fs|fd)[az]?u \w+,(\d+)\((r\d+)\)', l)
        if along and along[2] in held and 0 < int(along[1]) <= SIZES['d']:
            found[held.pop(along[2])] = int(along[1]); continue
        read = rest if op.startswith(('st', 'cmp')) else rest.partition(',')[2]
        others |= {o for r, o in held.items() if re.search(rf'\b{r}\b', read) and op != 'addi'}
        given, moved = re.fullmatch(r'addi (r\d+),r1,(\d+)', l), re.fullmatch(r'addi (r\d+),(r\d+),(-?\d+)', l)
        if moved and moved[2] in held: held[moved[1]] = held[moved[2]] + int(moved[3])
        elif given and given[1] not in ('r1', 'r12'): held[given[1]] = int(given[2])
        elif args[0] in held and not op.startswith(('st', 'cmp', 'mt', 'b')): held.pop(args[0])
        if op in ('bl', 'bctrl'):
            others |= {o for r, o in held.items() if FIRST <= int(r[1:]) <= LAST}
            held = {r: o for r, o in held.items() if int(r[1:]) >= KEPT or r == 'r3' and op == 'bl'}          # a constructor gives its object back
    return {o: step for o, step in found.items() if o not in others}


def separate_objects(addresses, machine, function):
    """the addresses in the frame of a function at which an object of its own begins"""
    if not addresses: return addresses
    lines = machine.lines.get(function, ())
    steps = stepped_into(lines)
    addresses = sorted({o + steps.get(o, 0) for o in addresses})
    back, lowest = walked_back(lines), min(addresses)
    starts = {o + back[o] if back.get(o) else o for o in addresses if o not in back or back[o] or o == lowest}
    if not hasattr(machine, 'extents'): machine.extents = Extents(machine)
    parts = set()
    for register, offset, _, callee, constants in Extents.uses(lines, {STACK: 0}):
        if callee is None or register == STACK or offset not in starts: continue
        size = machine.extents.given(callee, register, constants)
        parts |= {o for o in starts if offset < o < offset + size}
        if callee == HASH_BUCKETS and register == FIRST and offset - BUCKETS_AT in starts: parts |= {o for o in starts if offset - BUCKETS_AT < o <= offset}
    return sorted(starts - parts - filled_by_steps(lines, starts - parts, steps))
